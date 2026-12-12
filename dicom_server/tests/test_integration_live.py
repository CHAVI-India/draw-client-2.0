"""
Live DICOM integration suite — the real standalone service, real peers.

This suite is deliberately different from the in-process unit tests in
``test_scp_conformance.py`` / ``test_handler_conformance.py``:

* It boots the **actual production entry point**
  (``python -m dicom_server.dicom_service``) as a **subprocess** — the same
  process a Docker container or systemd unit would run — pointed at the
  Django *test* database (never the production one; the settings override
  in ``dicom_server/integration_settings.py`` makes that a hard error).
* Inbound DIMSE (C-ECHO, C-STORE, C-FIND, C-MOVE, C-GET) is driven by
  **external CLI tools**, exactly the way a modality or PACS would drive us.
  DCMTK is preferred: set ``DICOM_PEER_TOOLS_DIR`` to a directory of DCMTK
  binaries (or install ``dcmtk`` system-wide). When a tool is not available
  there, the project venv's pynetdicom CLI apps (``venv/bin/*scu``) are used
  as a fallback and the suite reports which backend ran each operation.
* Outbound DIMSE runs the **same job-row paths the UI uses** (the web views
  only create the job rows; the service poller claims and executes them):
  ``DicomConnectionTest`` (C-ECHO), ``DicomQuery`` (C-FIND),
  ``DicomRetrieveJob`` (C-GET and C-MOVE) and ``DicomPushJob`` (C-STORE
  push), executed by the service against an in-process remote
  Query/Retrieve fixture SCP.

Environment requirements (the class skips itself with a clear message when
one is missing):

* PostgreSQL — the poller uses ``SELECT ... FOR UPDATE SKIP LOCKED``.
* A reachable Celery broker (``RABBITMQ_URL``) — C-STORE reception queues
  status/processing tasks.

Run:

    manage.py test dicom_server.tests.test_integration_live

    # full DCMTK peer set (recommended):
    DICOM_PEER_TOOLS_DIR=/path/to/dcmtk/bin \
        manage.py test dicom_server.tests.test_integration_live
"""

import copy
import glob
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import uuid
from pathlib import Path

from django.db import connection
from django.test import TestCase
from django.utils import timezone

from pydicom import Dataset, FileMetaDataset
from pydicom.uid import ExplicitVRLittleEndian

from pynetdicom import AE, StoragePresentationContexts, evt
from pynetdicom.sop_class import (
    CTImageStorage,
    StudyRootQueryRetrieveInformationModelFind,
    StudyRootQueryRetrieveInformationModelGet,
    StudyRootQueryRetrieveInformationModelMove,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
VENV_BIN = REPO_ROOT / 'venv' / 'bin'

OUR_AET = 'DRAW_SCP'          # the service's configured AE title
CALLING_AET = 'TESTSCU'       # calling AE used by the external tools
DEST_AET = 'DEST_SCP'         # move-destination / C-MOVE target store
REMOTE_AET = 'REMOTE_SCP'     # in-process remote Q/R fixture

# UIDs — everything under a private test root, with a per-run *digits-only*
# suffix so re-runs against a preserved test DB (--keepdb) never collide
# with rows committed by an earlier run. Letters must stay out: both the
# peer CLIs and the storage layer sanitise non-digit/dot UID characters to
# '_' in file/directory names, which breaks path-based assertions.
import secrets
_UID_SUFFIX = str(secrets.randbelow(900000000) + 100000000)
UID_ROOT = f'1.2.840.10008.5.1.4.1.1.99.{_UID_SUFFIX}'
STUDY_A = f'{UID_ROOT}.1'      # inbound seed study (2 instances)
STUDY_B = f'{UID_ROOT}.2'      # second inbound store (push source)
REMOTE_FIND_1 = f'{UID_ROOT}.3'
REMOTE_FIND_2 = f'{UID_ROOT}.4'
REMOTE_GET_STUDY = f'{UID_ROOT}.5'
REMOTE_MOVE_STUDY = f'{UID_ROOT}.6'

PATIENT = 'LIVEPAT'
SERIES_A = f'{STUDY_A}.1'
SERIES_B = f'{STUDY_B}.1'


def _free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


def make_ct_file(path, patient_id, study_uid, series_uid, sop_uid,
                 study_date='20260101', instance_number=1):
    """A minimal but fully valid uncompressed CT instance (file format)."""
    ds = Dataset()
    fm = FileMetaDataset()
    fm.MediaStorageSOPClassUID = CTImageStorage
    fm.MediaStorageSOPInstanceUID = sop_uid
    fm.TransferSyntaxUID = ExplicitVRLittleEndian
    ds.file_meta = fm

    ds.SOPClassUID = CTImageStorage
    ds.SOPInstanceUID = sop_uid
    ds.StudyInstanceUID = study_uid
    ds.SeriesInstanceUID = series_uid
    ds.SeriesNumber = 1
    ds.InstanceNumber = instance_number
    ds.PatientID = patient_id
    ds.PatientName = 'TEST^PATIENT'
    ds.PatientBirthDate = '19800101'
    ds.PatientSex = 'F'
    ds.StudyID = 'TESTSTUDY'
    ds.StudyDate = study_date
    ds.SeriesDate = study_date
    ds.ContentDate = study_date
    ds.Modality = 'CT'
    ds.ImageType = ['ORIGINAL', 'PRIMARY', 'AXIAL']
    ds.SamplesPerPixel = 1
    ds.PhotometricInterpretation = 'MONOCHROME2'
    ds.Rows = 4
    ds.Columns = 4
    ds.BitsAllocated = 16
    ds.BitsStored = 16
    ds.HighBit = 15
    ds.PixelRepresentation = 0
    ds.PixelData = b'\x00\x01' * (4 * 4)
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    ds.save_as(path,  enforce_file_format=True)
    return str(path)


# ---------------------------------------------------------------------------
# Peer tool resolution (DCMTK preferred, pynetdicom-venv fallback)
# ---------------------------------------------------------------------------

class PeerTools:
    """Resolves the CLI peer tools and builds their command lines.

    Resolution order per tool:
      1. ``$DICOM_PEER_TOOLS_DIR/<tool>`` (explicit DCMTK install)
      2. ``shutil.which(<tool>)`` (system PATH, e.g. ``/usr/bin/storescu``)
      3. ``venv/bin/<tool>`` (pynetdicom CLI apps — fallback)

    The backend of each tool is detected from its ``--version`` output
    ('dcmtk' vs 'pynetdicom') and reported in ``summary()``.
    """

    def __init__(self):
        self.paths = {}
        self.backends = {}
        self._version_cache = {}
        for tool in ('echoscu', 'storescu', 'findscu', 'movescu',
                     'getscu', 'storescp'):
            path, backend = self._resolve(tool)
            self.paths[tool] = path
            self.backends[tool] = backend

    def _version(self, path):
        """`<tool> --version` output (DCMTK prints a '$dcmtk: ...' line)."""
        key = str(path)
        if key not in self._version_cache:
            out = ''
            try:
                res = subprocess.run(
                    [str(path), '--version'],
                    capture_output=True, text=True, timeout=15,
                )
                out = (res.stdout or '') + (res.stderr or '')
            except Exception:
                out = ''
            self._version_cache[key] = out
        return self._version_cache[key]

    def _resolve(self, tool):
        env_dir = os.environ.get('DICOM_PEER_TOOLS_DIR', '').strip()
        if env_dir:
            cand = Path(env_dir) / tool
            if cand.exists():
                return str(cand), self._detect(cand)
        found = shutil.which(tool)
        if found:
            return found, self._detect(Path(found))
        cand = VENV_BIN / tool
        if cand.exists():
            return str(cand), self._detect(cand)
        return None, None

    def _detect(self, path):
        out = self._version(path)
        if 'dcmtk' in out.lower():
            return 'dcmtk'
        # The pynetdicom CLI apps reject a bare --version (argparse requires
        # the positional addr/port), so an empty/usage output from a path
        # inside the project venv means pynetdicom.
        if str(path).startswith(str(VENV_BIN)):
            return 'pynetdicom'
        if 'pynetdicom' in out.lower():
            return 'pynetdicom'
        return 'unknown'

    def available(self):
        return {t: b for t, b in self.backends.items() if b}

    def summary(self):
        return ', '.join(f'{t}={self.backends.get(t)}'
                         for t in self.backends)

    # -- command builders ---------------------------------------------------
    # DCMTK 3.6.x syntax: positional `peer port` + -aec/-aet; pynetdicom app
    # syntax: positional `addr port` + -aec/-aet as well (both use the same
    # flag names — only the find/move/get key style differs).

    def echo(self, host, port):
        t = self.paths['echoscu']
        return [t, '-aec', OUR_AET, '-aet', CALLING_AET, host, str(port)]

    def store(self, host, port, files):
        t = self.paths['storescu']
        return [t, '-aec', OUR_AET, '-aet', CALLING_AET,
                host, str(port), *files]

    def find(self, host, port, model='STUDY', key=None, value=None):
        """Return (cmd, needs_rsp_dir).

        pynetdicom findscu writes its responses to the process cwd (rsp*.dcm)
        only when -w is given; DCMTK prints matches on stdout instead. The
        caller must run the pynetdicom command with cwd set to a fresh, empty
        directory.
        """
        t = self.paths['findscu']
        if self.backends['findscu'] == 'dcmtk':
            cmd = [t, '-c', f'{OUR_AET}@{host}:{port}', '-aet', CALLING_AET,
                   '-M', model]
            if model == 'STUDY':
                cmd += ['-s', value]
            elif model == 'PATIENT':
                cmd += ['-p', value]
            return cmd, False
        cmd = [t, '-aec', OUR_AET, '-aet', CALLING_AET, host, str(port),
               '-w']
        cmd.append('-S' if model == 'STUDY' else '-P')
        if key:
            cmd += ['-k', f'({key})={value}']
        return cmd, True

    def move(self, host, port, dest_aet, study_uid):
        t = self.paths['movescu']
        if self.backends['movescu'] == 'dcmtk':
            return [t, '-c', f'{OUR_AET}@{host}:{port}', '-aet', CALLING_AET,
                    '-d', dest_aet, '-M', 'STUDY', '-s', study_uid]
        return [t, '-aec', OUR_AET, '-aet', CALLING_AET,
                '-aem', dest_aet, '-S',
                host, str(port), '-k', f'(0020,000D)={study_uid}']

    def get(self, host, port, out_dir, study_uid):
        t = self.paths['getscu']
        if self.backends['getscu'] == 'dcmtk':
            return [t, '-c', f'{OUR_AET}@{host}:{port}', '-aet', CALLING_AET,
                    '-M', 'STUDY', '-s', '-od', out_dir, study_uid]
        return [t, '-aec', OUR_AET, '-aet', CALLING_AET,
                '-S', host, str(port), '-od', out_dir,
                '-k', f'(0020,000D)={study_uid}']

    def store_scp(self, port, aet, out_dir):
        t = self.paths['storescp']
        if self.backends['storescp'] == 'dcmtk':
            return [t, '-aet', aet, '-od', out_dir, str(port)]
        return [t, '-aet', aet, '-od', out_dir, str(port)]


def run_cmd(cmd, timeout=60, log=None, cwd=None):
    """Run a peer tool; returns (returncode, stdout, stderr)."""
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                         cwd=str(cwd) if cwd else None)
    if log is not None:
        log.write(f'$ {" ".join(str(c) for c in cmd)}\n')
        if res.stdout:
            log.write(f'  [exit {res.returncode}] {res.stdout.strip()}\n')
        if res.stderr:
            log.write(f'  [stderr] {res.stderr.strip()}\n')
    return res.returncode, res.stdout or '', res.stderr or ''


def wait_for(predicate, timeout=60, interval=0.5, what='condition'):
    """Poll until predicate() is truthy; return its value or raise."""
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        last = predicate()
        if last:
            return last
        time.sleep(interval)
    raise AssertionError(
        f'timed out after {timeout:.0f}s waiting for: {what} '
        f'(last observed: {last!r})'
    )


def broker_reachable(timeout=3):
    url = os.environ.get('RABBITMQ_URL', 'amqp://guest:guest@localhost:5672/')
    host = 'localhost'
    port = 5672
    if '://' in url:
        rest = url.split('://', 1)[1]
        netloc = rest.split('/', 1)[0]
        if '@' in netloc:
            netloc = netloc.rsplit('@', 1)[1]
        if ':' in netloc:
            host, port = netloc.rsplit(':', 1)
            port = int(port)
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def committed(fn):
    """Run an ORM write on a helper thread so it is committed immediately.

    ``TestCase`` holds one transaction on the *test thread's* connection for
    the whole class; the service subprocess uses its own process and its own
    connection, so it only ever sees committed rows. Django connections are
    thread-local, so a helper thread gets a fresh autocommit connection to
    the same test database — writes made there are visible both to the
    service and (READ COMMITTED, per-statement) to the test thread.
    """
    box = {}

    def runner():
        try:
            box['result'] = fn()
        except BaseException as exc:  # noqa: BLE001 - re-raised below
            box['error'] = exc

    t = threading.Thread(target=runner, name='itest-writer')
    t.start()
    t.join()
    if 'error' in box:
        raise box['error']
    return box.get('result')


# ---------------------------------------------------------------------------
# The suite
# ---------------------------------------------------------------------------

class LiveDicomServiceTest(TestCase):
    """Real service process + real peers, end to end."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()

        # -- environment gates --------------------------------------------
        engine = connection.settings_dict.get('ENGINE', '')
        if 'postgres' not in engine:
            raise unittest.SkipTest(
                'live suite requires PostgreSQL (the poller uses '
                'SELECT ... FOR UPDATE SKIP LOCKED)'
            )
        if not broker_reachable():
            raise unittest.SkipTest(
                'live suite requires a reachable Celery broker '
                '(RABBITMQ_URL) — C-STORE reception queues tasks'
            )

        cls.tools = PeerTools()
        for needed in ('echoscu', 'storescu', 'findscu', 'movescu',
                       'getscu', 'storescp'):
            if cls.tools.paths.get(needed) is None:
                raise unittest.SkipTest(
                    f'peer tool `{needed}` not found (tried '
                    f'DICOM_PEER_TOOLS_DIR, PATH, {VENV_BIN})'
                )
        if all(b == 'pynetdicom' for b in cls.tools.available().values()):
            print(f'[live-suite] no DCMTK available — all peers use the '
                  f'project venv pynetdicom CLIs ({cls.tools.summary()})')
        else:
            print(f'[live-suite] peer tools: {cls.tools.summary()}')

        # -- scratch space -------------------------------------------------
        cls.scratch = Path(tempfile.mkdtemp(prefix='dicom_itest_'))
        cls.storage_dir = str(cls.scratch / 'storage')
        cls.fixtures_dir = str(cls.scratch / 'fixtures')
        cls.get_out_dir = str(cls.scratch / 'get_out')
        cls.dest_out_dir = str(cls.scratch / 'dest_out')
        cls.peer_log_path = cls.scratch / 'peer_commands.log'
        cls.service_log_path = cls.scratch / 'service.log'
        for d in (cls.storage_dir, cls.fixtures_dir, cls.get_out_dir,
                  cls.dest_out_dir):
            Path(d).mkdir(parents=True)
        Path(cls.service_log_path).touch()
        cls.peer_log = open(cls.peer_log_path, 'a')

        # -- pick a free port for the live listener ------------------------
        cls.port = _free_port()
        cls.remote_port = _free_port()
        cls.dest_port = _free_port()

        # -- database fixture (committed: the service process must see it) --
        from dicom_server.models import (
            DicomServerConfig, RemoteDicomNode,
        )
        from dicom_handler.models import SystemConfiguration

        def _db_fixture():
            DicomServerConfig.objects.update_or_create(
                pk=1,
                defaults=dict(
                    host='127.0.0.1',
                    port=cls.port,
                    ae_title=OUR_AET,
                    require_calling_ae_validation=True,
                    enable_c_echo=True,
                    enable_c_store=True,
                    enable_c_find=True,
                    enable_c_move=True,
                    enable_c_get=True,
                    storage_structure='series',
                    file_naming_convention='sop_uid',
                    logging_level='DEBUG',
                ),
            )
            syscfg = SystemConfiguration.load()
            syscfg.folder_configuration = cls.storage_dir
            syscfg.save()

            # Incoming nodes the external tools connect with (AE validation is
            # on, so every calling AE must be registered — same as the UI).
            RemoteDicomNode.objects.update_or_create(
                name='Inbound test SCU',
                defaults=dict(
                    allow_incoming=True,
                    incoming_ae_title=CALLING_AET,
                    is_active=True,
                ),
            )
            RemoteDicomNode.objects.update_or_create(
                name='Move destination store',
                defaults=dict(
                    allow_incoming=True,
                    incoming_ae_title=DEST_AET,
                    is_active=True,
                ),
            )
            # The remote Q/R fixture (outbound jobs + push destination).
            return RemoteDicomNode.objects.update_or_create(
                name='Live test remote',
                defaults=dict(
                    host='127.0.0.1',
                    port=cls.remote_port,
                    allow_incoming=True,
                    incoming_ae_title=REMOTE_AET,
                    outgoing_ae_title=REMOTE_AET,
                    supports_c_find=True,
                    supports_c_move=True,
                    supports_c_get=True,
                    query_retrieve_model='study',
                    is_active=True,
                ),
            )[0]

        cls.remote_node = committed(_db_fixture)

        # -- fixture DICOM files --------------------------------------------
        cls.file_a1 = make_ct_file(
            f'{cls.fixtures_dir}/a1.dcm', PATIENT, STUDY_A, SERIES_A,
            f'{SERIES_A}.1', instance_number=1)
        cls.file_a2 = make_ct_file(
            f'{cls.fixtures_dir}/a2.dcm', PATIENT, STUDY_A, SERIES_A,
            f'{SERIES_A}.2', instance_number=2)
        cls.file_b1 = make_ct_file(
            f'{cls.fixtures_dir}/b1.dcm', PATIENT, STUDY_B, SERIES_B,
            f'{SERIES_B}.1', instance_number=1)

        # -- in-process remote Q/R fixture SCP ------------------------------
        cls.push_received = []
        cls.push_lock = threading.Lock()
        cls.remote_ae, cls.remote_server = cls._start_remote_fixture()

        # -- boot the real service as a subprocess --------------------------
        cls._start_service()

        # -- seed study A through the live listener (external C-STORE) -----
        rc, out, err = run_cmd(
            cls.tools.store('127.0.0.1', cls.port,
                            [cls.file_a1, cls.file_a2]),
            timeout=90, log=cls.peer_log,
        )
        if rc != 0:
            cls._dump_service_log()
            raise AssertionError(
                f'seeds storescu failed (rc={rc}): {err or out}\n'
                f'peer log: {cls.peer_log_path}\n'
                f'service log: {cls.service_log_path}'
            )

    @classmethod
    def _start_remote_fixture(cls):
        """In-process remote archive: C-ECHO, C-FIND, C-GET, C-MOVE, C-STORE."""
        ae = AE(REMOTE_AET)
        from pynetdicom.sop_class import Verification
        ae.add_supported_context(Verification)  # outbound C-ECHO job
        for cx in (
            StudyRootQueryRetrieveInformationModelFind,
            StudyRootQueryRetrieveInformationModelMove,
            StudyRootQueryRetrieveInformationModelGet,
        ):
            ae.add_supported_context(cx)
        # Accept C-STOREs (push test + any sub-operation addressed here).
        # The fixture is a C-GET-SCP: it must be able to act as the
        # C-STORE-SCU for the sub-operations, so the supported storage
        # contexts need the SCU role enabled (pynetdicom's default supported
        # context is SCP-role-only, which makes outbound C-GET sub-ops fail
        # with "no presentation context ... for the SCU role").
        for cx in StoragePresentationContexts:
            ae.add_supported_context(
                cx.abstract_syntax, scu_role=True, scp_role=True)
        # Request storage contexts: the C-MOVE sub-operation association the
        # fixture opens to the live listener uses these (without them every
        # sub-operation C-STORE fails at context selection — the same trap as
        # F21, on the peer side).
        for cx in StoragePresentationContexts:
            ae.add_requested_context(cx.abstract_syntax)

        find_results = []
        for uid, date in ((REMOTE_FIND_1, '20260102'), (REMOTE_FIND_2, '20260103')):
            ident = Dataset()
            ident.QueryRetrieveLevel = 'STUDY'
            ident.StudyInstanceUID = uid
            ident.PatientID = PATIENT
            ident.StudyDate = date
            ident.Modality = 'CT'
            find_results.append(ident)

        def _find(event):
            for ident in find_results:
                yield (0xFF00, Dataset(ident))
            yield (0x0000, None)

        get_ds = Dataset()
        get_ds.SOPClassUID = CTImageStorage
        get_ds.SOPInstanceUID = f'{REMOTE_GET_STUDY}.1'
        get_ds.StudyInstanceUID = REMOTE_GET_STUDY
        get_ds.SeriesInstanceUID = f'{REMOTE_GET_STUDY}.1'
        get_ds.InstanceNumber = 1
        # pynetdicom's send_c_store selects the presentation context from the
        # file meta (0002,0010) — real dcmread files always carry it.
        get_fm = FileMetaDataset()
        get_fm.MediaStorageSOPClassUID = CTImageStorage
        get_fm.MediaStorageSOPInstanceUID = get_ds.SOPInstanceUID
        get_fm.TransferSyntaxUID = ExplicitVRLittleEndian
        get_ds.file_meta = get_fm
        get_ds.PatientID = PATIENT
        get_ds.PatientName = 'TEST^PATIENT'
        get_ds.Modality = 'CT'
        get_ds.StudyDate = '20260105'
        get_ds.SeriesDate = '20260105'
        get_ds.ContentDate = '20260105'
        get_ds.Rows = 4
        get_ds.Columns = 4
        get_ds.SamplesPerPixel = 1
        get_ds.PhotometricInterpretation = 'MONOCHROME2'
        get_ds.BitsAllocated = 16
        get_ds.BitsStored = 16
        get_ds.HighBit = 15
        get_ds.PixelRepresentation = 0
        get_ds.PixelData = b'\x00\x01' * 16

        def _get(event):
            # C-GET SCP contract: first yield the number of sub-operations,
            # then (0xFF00, dataset) per instance — pynetdicom sends the
            # C-STOREs back to the requestor on the same association.
            yield 1
            yield (0xFF00, get_ds)

        # NOTE: pydicom's Dataset(other) / copy() share the internal element
        # dict — only deepcopy() is safe for an independent instance.
        move_ds = copy.deepcopy(get_ds)
        move_ds.SOPClassUID = CTImageStorage
        move_ds.SOPInstanceUID = f'{REMOTE_MOVE_STUDY}.1'
        move_ds.StudyInstanceUID = REMOTE_MOVE_STUDY
        move_ds.SeriesInstanceUID = f'{REMOTE_MOVE_STUDY}.1'
        move_ds.StudyDate = '20260106'
        move_ds.SeriesDate = '20260106'
        move_ds.ContentDate = '20260106'
        move_ds.file_meta.MediaStorageSOPInstanceUID = move_ds.SOPInstanceUID

        def _move(event):
            # C-MOVE SCP contract: destination, then count, then payloads.
            yield ('127.0.0.1', cls.port, {'ae_title': OUR_AET})
            yield 1
            yield (0xFF00, move_ds)

        def _store(event):
            with cls.push_lock:
                cls.push_received.append(
                    event.dataset.SOPInstanceUID)
            return 0x0000

        server = ae.start_server(
            ('127.0.0.1', cls.remote_port), block=False,
            evt_handlers=[
                (evt.EVT_C_FIND, _find),
                (evt.EVT_C_GET, _get),
                (evt.EVT_C_MOVE, _move),
                (evt.EVT_C_STORE, _store),
            ],
        )
        return ae, server

    @classmethod
    def _start_service(cls):
        """Boot `python -m dicom_server.dicom_service` against the test DB."""
        test_db = connection.settings_dict['NAME']
        env = dict(os.environ)
        env.update({
            'DJANGO_SETTINGS_MODULE': 'dicom_server.integration_settings',
            'ITEST_DB_NAME': test_db,
            'ITEST_LOG_DIR': str(cls.scratch),
            'DICOM_QR_POLL_INTERVAL': '0.5',
            'DICOM_QR_WORKERS': '2',
        })
        cls.service_log = open(cls.service_log_path, 'w')
        cls.service_proc = subprocess.Popen(
            [sys.executable, '-m', 'dicom_server.dicom_service'],
            cwd=str(REPO_ROOT),
            env=env,
            stdout=cls.service_log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )

        def _port_open():
            try:
                with socket.create_connection(
                        ('127.0.0.1', cls.port), timeout=1):
                    return True
            except OSError:
                return False

        try:
            wait_for(_port_open, timeout=60, interval=0.5,
                      what='live DICOM listener port to accept connections')
        except AssertionError:
            cls._dump_service_log()
            raise
        # The poller also needs the status row; give it one beat.
        time.sleep(1.5)

    @classmethod
    def _dump_service_log(cls, tail=80):
        try:
            with open(cls.service_log_path) as fh:
                lines = fh.readlines()[-tail:]
            cls.peer_log.write('\n===== service log (tail) =====\n')
            cls.peer_log.writelines(lines)
            cls.peer_log.flush()
        except Exception:
            pass

    @classmethod
    def tearDownClass(cls):
        # Stop the service (SIGTERM -> clean shutdown path) and the fixture.
        try:
            if cls.service_proc and cls.service_proc.poll() is None:
                cls.service_proc.terminate()
                try:
                    cls.service_proc.wait(timeout=20)
                except subprocess.TimeoutExpired:
                    cls.service_proc.kill()
                    cls.service_proc.wait(timeout=10)
        except Exception:
            pass
        try:
            cls.remote_server.shutdown()
        except Exception:
            pass
        # Remove the committed rows the service subprocess wrote to the
        # preserved test DB (committed() bypasses the test transaction) so
        # later test classes see a clean DB: the singleton configs
        # (DicomServerConfig pk=1, SystemConfiguration id=1), all job rows
        # (other suites use objects.get() and assume none exist) and the
        # C-STORE-registered DICOM objects (run-prefixed UIDs).
        try:
            from dicom_handler.models import DICOMInstance, DICOMSeries, DICOMStudy, SystemConfiguration
            from dicom_server.models import (
                DicomConnectionTest, DicomPushJob, DicomQuery, DicomQueryResult,
                DicomRetrieveJob, DicomServerConfig, DicomServiceStatus,
                DicomTransaction, RemoteDicomNode,
            )
            prefix = UID_ROOT
            committed(lambda: (
                DicomQueryResult.objects.all().delete(),
                DicomQuery.objects.all().delete(),
                DicomRetrieveJob.objects.all().delete(),
                DicomPushJob.objects.all().delete(),
                DicomConnectionTest.objects.all().delete(),
                RemoteDicomNode.objects.all().delete(),
                DicomTransaction.objects.all().delete(),
                DICOMInstance.objects.filter(
                    sop_instance_uid__startswith=prefix).delete(),
                DICOMSeries.objects.filter(
                    series_instance_uid__startswith=prefix).delete(),
                DICOMStudy.objects.filter(
                    study_instance_uid__startswith=prefix).delete(),
                DicomServerConfig.objects.filter(pk=1).delete(),
                DicomServiceStatus.objects.filter(pk=1).delete(),
                SystemConfiguration.objects.filter(pk=1).delete(),
            ))
        except Exception:
            pass
        try:
            cls.peer_log.close()
        except Exception:
            pass
        try:
            if Path(cls.service_log_path).exists():
                print(f'[live-suite] service log: {cls.service_log_path}')
                print(f'[live-suite] peer commands: {cls.peer_log_path}')
        except Exception:
            pass
        super().tearDownClass()

    # -- helpers ------------------------------------------------------------

    def study_dir(self, study_uid, series_uid=None):
        base = Path(self.storage_dir)
        if series_uid:
            return base / PATIENT / study_uid / series_uid
        return base / PATIENT / study_uid

    def study_files(self, study_uid):
        return sorted(glob.glob(str(self.study_dir(study_uid) / '**' / '*.dcm'),
                                recursive=True))

    @staticmethod
    def dir_files(directory):
        """Regular files in `directory` (peer CLIs do not all use .dcm)."""
        return sorted(p for p in glob.glob(os.path.join(directory, '*'))
                      if os.path.isfile(p))

    def stored_instance(self, sop_uid):
        from dicom_handler.models import DICOMInstance
        return DICOMInstance.objects.filter(sop_instance_uid=sop_uid).first()

    # -- inbound: driven by external CLI tools ------------------------------

    def test_c_echo_inbound(self):
        """C-ECHO via external tool (UI: connection test, inbound direction)."""
        rc, out, err = run_cmd(self.tools.echo('127.0.0.1', self.port),
                               timeout=30, log=self.peer_log)
        self.assertEqual(
            rc, 0,
            f'inbound C-ECHO failed (rc={rc}): {err or out}')

    def test_c_store_inbound(self):
        """C-STORE via external tool: files on disk + DB registration."""
        # Seed A is already stored by setUpClass; store B now.
        rc, out, err = run_cmd(
            self.tools.store('127.0.0.1', self.port, [self.file_b1]),
            timeout=60, log=self.peer_log)
        self.assertEqual(rc, 0, f'storescu failed (rc={rc}): {err or out}')

        self.assertEqual(len(self.study_files(STUDY_A)), 2,
                         'seed study A must have 2 stored instances')
        self.assertEqual(len(self.study_files(STUDY_B)), 1,
                         'study B must have 1 stored instance')

        inst = self.stored_instance(f'{SERIES_A}.1')
        self.assertIsNotNone(inst, 'study A instance 1 not registered')
        self.assertTrue(inst.instance_path and
                        os.path.exists(inst.instance_path),
                        'registered instance path must exist on disk')

    def _find_results(self, model, key, value):
        """Run the peer C-FIND tool; return (rc, combined_result_text).

        pynetdicom findscu prints nothing unless -w is used, so the
        responses are written as DICOM files and parsed back; DCMTK prints
        the matches on stdout.
        """
        cmd, needs_rsp_dir = self.tools.find('127.0.0.1', self.port,
                                             model=model, key=key, value=value)
        cwd = None
        if needs_rsp_dir:
            cwd = str(self.scratch / f'find_{model}_{int(time.time() * 1000)}')
            Path(cwd).mkdir(parents=True)
        rc, out, err = run_cmd(cmd, timeout=60, log=self.peer_log, cwd=cwd)
        text = out
        if cwd is not None:
            from pydicom import dcmread
            for f in sorted(Path(cwd).glob('rsp*.dcm')):
                try:
                    text += str(dcmread(f)) + '\n'
                except Exception as exc:  # noqa: BLE001
                    text += f'(unreadable response file {f.name}: {exc})\n'
        return rc, text, err

    def test_c_find_inbound(self):
        """C-FIND via external tool against the live listener."""
        rc, text, err = self._find_results(
            'STUDY', '0020,000D', STUDY_A)
        self.assertIn(
            STUDY_A, text,
            f'study-level C-FIND must return {STUDY_A} (rc={rc})\n'
            f'text:\n{text}\nstderr:\n{err}')
        self.assertIn(PATIENT, text, 'C-FIND study result must carry PatientID')

        rc, text, err = self._find_results(
            'PATIENT', '0010,0020', PATIENT)
        self.assertIn(
            STUDY_A, text,
            f'patient-level C-FIND must return study {STUDY_A} (rc={rc})\n'
            f'text:\n{text}\nstderr:\n{err}')

    def test_c_get_inbound(self):
        """C-GET via external tool: the listener must deliver study A."""
        rc, out, err = run_cmd(
            self.tools.get('127.0.0.1', self.port, self.get_out_dir, STUDY_A),
            timeout=90, log=self.peer_log)
        got = self.dir_files(self.get_out_dir)
        self.assertEqual(
            len(got), 2,
            f'C-GET must deliver 2 instances of study A to {self.get_out_dir} '
            f'(rc={rc}, got {len(got)}); stdout:\n{out}\nstderr:\n{err}')
        # pynetdicom getscu names received objects <MODE>.<SOPInstanceUID>
        # (no .dcm extension); DCMTK uses its own naming — check the names
        # only for the pynetdicom backend.
        if self.tools.backends.get('getscu') != 'dcmtk':
            names = ' '.join(os.path.basename(p) for p in got)
            self.assertIn(SERIES_A + '.1', names,
                          f'delivered files must reference the study A SOP UIDs '
                          f'(got: {names})')
            self.assertIn(SERIES_A + '.2', names,
                          f'delivered files must reference the study A SOP UIDs '
                          f'(got: {names})')

    def test_c_move_inbound(self):
        """C-MOVE via external tool: listener pushes study A to DEST_SCP."""
        dest_proc = subprocess.Popen(
            self.tools.store_scp(self.dest_port, DEST_AET, self.dest_out_dir),
            stdout=open(self.scratch / 'dest_store.log', 'w'),
            stderr=subprocess.STDOUT,
        )
        try:
            # The destination store must be up before the move.
            def _dest_up():
                try:
                    with socket.create_connection(
                            ('127.0.0.1', self.dest_port), timeout=1):
                        return True
                except OSError:
                    return False
            wait_for(_dest_up, timeout=30, interval=0.5,
                     what='destination store (storescp) port')

            # Register the destination for incoming connections: the live
            # C-MOVE handler resolves destinations from RemoteDicomNode
            # (incoming_ae_title + host/port) exactly like the UI does.
            from dicom_server.models import RemoteDicomNode

            def _set_dest():
                node = RemoteDicomNode.objects.get(
                    name='Move destination store')
                node.host = '127.0.0.1'
                node.port = self.dest_port
                node.save()
                return node
            committed(_set_dest)

            rc, out, err = run_cmd(
                self.tools.move('127.0.0.1', self.port, DEST_AET, STUDY_A),
                timeout=90, log=self.peer_log)

            def _files_arrived():
                return len(self.dir_files(self.dest_out_dir)) >= 2
            wait_for(_files_arrived, timeout=30, interval=0.5,
                     what='both study A instances at the C-MOVE destination')
            self.assertTrue(
                _files_arrived(),
                f'C-MOVE must deliver study A to the destination '
                f'(rc={rc}); stdout:\n{out}\nstderr:\n{err}')
        finally:
            dest_proc.terminate()
            try:
                dest_proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                dest_proc.kill()

    # -- outbound: the UI job-row paths executed by the service poller ------

    def _wait_job_status(self, row, *statuses, timeout=60):
        def _done():
            row.refresh_from_db()
            return row.status in statuses
        wait_for(_done, timeout=timeout, interval=0.5,
                 what=f'{type(row).__name__} to reach '
                      f'{"/".join(statuses)}')
        row.refresh_from_db()
        detail = (getattr(row, 'error_message', None)
                  or getattr(row, 'message', None))
        self.assertNotIn(row.status, ('pending', 'in_progress'),
                         f'job stuck in {row.status}: {detail}')
        return row

    def test_outbound_cecho_job(self):
        """UI 'test connection' — DicomConnectionTest row, poller C-ECHO."""
        from dicom_server.models import DicomConnectionTest
        row = committed(lambda: DicomConnectionTest.objects.create(
            node=self.remote_node))
        row = self._wait_job_status(row, 'success', 'failed')
        self.assertEqual(
            row.status, 'success',
            f'outbound C-ECHO job failed: {row.message}')

    def test_outbound_cfind_job(self):
        """UI query banner — DicomQuery row, poller C-FIND, results rows."""
        from dicom_server.models import DicomQuery, DicomQueryResult
        row = committed(lambda: DicomQuery.objects.create(
            query_id=uuid.uuid4(),
            remote_node=self.remote_node,
            query_level='STUDY',
            query_parameters={'StudyInstanceUID': ''},
            initiated_by=None,
            status='pending',
        ))
        row = self._wait_job_status(row, 'completed', 'failed')
        self.assertEqual(row.status, 'completed',
                         f'C-FIND job failed: {row.error_message}')
        self.assertEqual(row.results_count, 2,
                         'the remote fixture returns exactly 2 studies')
        results = DicomQueryResult.objects.filter(query=row)
        self.assertEqual(results.count(), 2)
        uids = {r.study_instance_uid for r in results}
        self.assertEqual(uids, {REMOTE_FIND_1, REMOTE_FIND_2})

    def test_outbound_cget_job(self):
        """UI retrieve (C-GET) — job row, poller C-GET, files land in storage."""
        from dicom_server.models import DicomRetrieveJob
        row = committed(lambda: DicomRetrieveJob.objects.create(
            job_id=uuid.uuid4(),
            remote_node=self.remote_node,
            retrieve_method='C-GET',
            retrieve_level='STUDY',
            study_instance_uid=REMOTE_GET_STUDY,
            series_instance_uid='',
            initiated_by=None,
            status='pending',
        ))
        row = self._wait_job_status(row, 'completed', 'failed')
        self.assertEqual(
            row.status, 'completed',
            f'C-GET job failed: {row.error_message}')
        inst = self.stored_instance(f'{REMOTE_GET_STUDY}.1')
        self.assertIsNotNone(inst,
                             'C-GET instance must be registered in the DB')
        self.assertEqual(len(self.study_files(REMOTE_GET_STUDY)), 1,
                         'C-GET instance must be in storage')

    def test_outbound_cmove_job(self):
        """UI retrieve (C-MOVE) — the remote moves study to our live listener."""
        from dicom_server.models import DicomRetrieveJob
        row = committed(lambda: DicomRetrieveJob.objects.create(
            job_id=uuid.uuid4(),
            remote_node=self.remote_node,
            retrieve_method='C-MOVE',
            retrieve_level='STUDY',
            study_instance_uid=REMOTE_MOVE_STUDY,
            series_instance_uid='',
            initiated_by=None,
            status='pending',
        ))
        row = self._wait_job_status(row, 'completed', 'failed')
        self.assertEqual(
            row.status, 'completed',
            f'C-MOVE job failed: {row.error_message}')
        inst = self.stored_instance(f'{REMOTE_MOVE_STUDY}.1')
        self.assertIsNotNone(inst,
                             'C-MOVE instance must be registered in the DB')
        self.assertEqual(len(self.study_files(REMOTE_MOVE_STUDY)), 1,
                         'C-MOVE instance must be in storage')

    def test_outbound_push_job(self):
        """UI push — DicomPushJob row, poller C-STOREs a stored file out."""
        from dicom_server.models import DicomPushJob
        inst = self.stored_instance(f'{SERIES_A}.1')
        self.assertIsNotNone(inst, 'push source must exist')
        row = committed(lambda: DicomPushJob.objects.create(
            remote_node=self.remote_node,
            selected_file_paths=[inst.instance_path],
            initiated_by=None,
            status='pending',
        ))
        row = self._wait_job_status(row, 'completed', 'failed')
        self.assertEqual(
            row.status, 'completed',
            f'push job failed: {row.error_message}')
        with self.push_lock:
            received = list(self.push_received)
        self.assertIn(f'{SERIES_A}.1', received,
                      'the remote fixture must have received the pushed '
                      f'instance (got {received})')
        self.assertEqual(row.sent_files, 1)
        self.assertEqual(row.failed_files, 0)
