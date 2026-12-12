"""
Conformance regressions for the pynetdicom handler contract and NEMA
PS3.2 §F.4.2.3.4 findings (plan §4.11 F1–F14, F5 deferred).

Run: python manage.py test dicom_server.tests.test_handler_conformance
"""

import os
import tempfile
import types
import uuid
from unittest import mock

from django.test import TestCase

from pydicom import dcmread
from pydicom.dataset import Dataset, FileDataset, FileMetaDataset
from pydicom.uid import ExplicitVRLittleEndian

from dicom_server.dicom_scp_service import DicomSCPService
from dicom_server.handlers import c_store_handler, c_get_handler, c_move_handler
from dicom_server.handlers.c_move_handler import handle_c_move
from dicom_server.handlers.c_get_handler import handle_c_get
from dicom_server.models import DicomServerConfig, DicomQuery, RemoteDicomNode
from dicom_server.query_retrieve_service import _is_fatal_final_status
from dicom_handler.models import SystemConfiguration, DICOMSeries, DICOMInstance, \
    DICOMStudy, Patient, ProcessingStatus

CT_STORAGE = '1.2.840.10008.5.1.4.1.1.2'


def _accepted_context(sop_class=CT_STORAGE):
    """Fake accepted presentation context (only the attrs the handler uses)."""
    return types.SimpleNamespace(
        abstract_syntax=sop_class,
        transfer_syntax=[ExplicitVRLittleEndian],
    )


def _fake_event(calling_ae='MODALITY', sop_class=CT_STORAGE, move_destination=None):
    """Minimal pynetdicom event stand-in for the handler contract tests."""
    return types.SimpleNamespace(
        assoc=types.SimpleNamespace(
            requestor=types.SimpleNamespace(
                ae_title=calling_ae,
                address='127.0.0.1',
                port=105,
                primitive=types.SimpleNamespace(calling_ae_title=calling_ae),
            ),
            accepted_contexts=[_accepted_context(sop_class)],
        ),
        identifier=types.SimpleNamespace(
            QueryRetrieveLevel='STUDY',
            StudyInstanceUID='1.2.3.4.5',
        ),
        move_destination=move_destination,
        # pynetdicom's C-MOVE event carries the `is_cancelled` property
        # (F5); the stand-in models the real contract.
        is_cancelled=False,
        context=types.SimpleNamespace(transfer_syntax=ExplicitVRLittleEndian),
    )


def _make_ct_file(tmpdir, sop_uid, study_uid='1.2.3.4.5', series_uid='1.2.3.4.5.6',
                  patient_id='PT001', modality='CT'):
    """Write a minimal but valid CT DICOM file; return its path."""
    file_meta = FileMetaDataset()
    file_meta.MediaStorageSOPClassUID = CT_STORAGE
    file_meta.MediaStorageSOPInstanceUID = sop_uid
    file_meta.TransferSyntaxUID = ExplicitVRLittleEndian
    file_meta.ImplementingEntityName = 'TEST'

    ds = FileDataset(None, {}, file_meta=file_meta, is_implicit_VR=False, is_little_endian=True)
    ds.SOPClassUID = CT_STORAGE
    ds.SOPInstanceUID = sop_uid
    ds.Modality = modality
    ds.PatientID = patient_id
    ds.PatientName = 'Test^Patient'
    ds.StudyInstanceUID = study_uid
    ds.SeriesInstanceUID = series_uid
    ds.InstanceNumber = 1
    path = os.path.join(tmpdir, f"{sop_uid}.dcm")
    ds.save_as(path,  enforce_file_format=True)
    return path


class IPValidationRemovalTestCase(TestCase):
    """F7 — IP-address validation removed entirely."""

    def test_config_fields_removed(self):
        self.assertFalse(hasattr(DicomServerConfig, 'require_ip_validation'))
        self.assertFalse(hasattr(DicomServerConfig, 'allowed_ip_addresses'))

    def test_service_has_no_ip_validator(self):
        self.assertFalse(hasattr(DicomSCPService, '_validate_remote_ip'))

    def test_ae_reject_code_is_calling_ae_not_recognized(self):
        # (0x01, 0x01, 0x03) — NEMA Table F.4.2-29: calling-AE-title-not-recognized.
        # The removed IP path used (0x01, 0x01, 0x07), which is
        # called-AE-title-not-recognized; the string must no longer appear.
        import inspect
        src = inspect.getsource(DicomSCPService._handle_association_requested)
        self.assertNotIn('_validate_remote_ip', src)
        self.assertNotIn('0x07', src)
        self.assertIn('send_reject(0x01, 0x01, 0x03)', src)


class CMoveHandlerContractTestCase(TestCase):
    """F1/F2/F3/F11 — C-MOVE handler must follow the pynetdicom yield contract."""

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        SystemConfiguration.objects.create(folder_configuration=self.temp_dir)
        self.config = DicomServerConfig.objects.update_or_create(
            pk=1,
            defaults={'ae_title': 'TEST_SCP', 'host': '127.0.0.1',
                      'port': 11113}
        )[0]
        self.service = types.SimpleNamespace(
            config=self.config,
            _log_transaction=lambda *a, **k: None,
            service_status=types.SimpleNamespace(total_errors=0, save=lambda: None),
        )
        # Known destination
        from dicom_server.models import RemoteDicomNode
        self.node = RemoteDicomNode.objects.create(
            name='Test destination',
            host='10.0.0.2',
            port=104,
            incoming_ae_title='REMOTE_STORE',
            allow_incoming=True,
            is_active=True,
        )

    def test_unknown_destination_yields_none_none(self):
        """F2/F3 — unknown or missing move destination: first yield (None, None)
        so pynetdicom answers 0xA801 itself (a bare int first yield made it
        answer 0xC514)."""
        for destination in ('UNKNOWN_AE', ''):
            event = _fake_event(move_destination=destination)
            gen = handle_c_move(self.service, event)
            first = next(gen)
            self.assertEqual(first, (None, None),
                             f"destination={destination!r}: first yield must be (None, None)")
            with self.assertRaises(StopIteration):
                next(gen)

    def test_no_matches_yields_destination_then_zero(self):
        """F1 — no matching instances: first yield must be the destination
        tuple, second yield 0 (pynetdicom then answers 0x0000 with zero
        counters). Previously a bare `yield 0` first hit the destination
        check and produced 0xC514."""
        event = _fake_event(move_destination='REMOTE_STORE')
        with mock.patch.object(c_move_handler, '_search_dicom_storage', return_value=[]):
            gen = handle_c_move(self.service, event)
            first = next(gen)
            self.assertEqual(first[:2], ('10.0.0.2', 104))
            self.assertEqual(next(gen), 0)
            with self.assertRaises(StopIteration):
                next(gen)

    def test_unreadable_file_yields_failed_sub_op(self):
        """F11 — a file that cannot be read must still yield a failure pair so
        the framework's sub-operation counters stay honest (previously the
        file was silently skipped and the final response under-reported)."""
        file_a = _make_ct_file(self.temp_dir, '1.9.9.1')
        file_b = _make_ct_file(self.temp_dir, '1.9.9.2')
        bad_path = os.path.join(self.temp_dir, 'missing.dcm')  # does not exist
        # _search_dicom_storage checks os.path.exists, so include only real
        # files in the match list and make dcmread fail for one of them.
        matches = [file_a, bad_path]
        # Force the file-existence gate in _search_dicom_storage off by
        # patching it; handle_c_move then dcmreads each path.
        with mock.patch.object(c_move_handler, '_search_dicom_storage',
                               return_value=[file_a, bad_path]):
            event = _fake_event(move_destination='REMOTE_STORE')
            gen = handle_c_move(self.service, event)
            self.assertEqual(next(gen)[:2], ('10.0.0.2', 104))
            self.assertEqual(next(gen), 2)
            yields = list(gen)
        subops = yields  # exactly one (status, dataset) per declared sub-op
        self.assertEqual(len(subops), 2)
        statuses = {y[0] for y in subops}
        self.assertIn(0xC521, statuses, "unreadable file must yield a failure status")
        self.assertIn(0xFF00, statuses, "readable file must yield a pending status")


class CGetHandlerContractTestCase(TestCase):
    """F4 — C-GET handler: no dead `status = yield` bookkeeping; every declared
    sub-operation receives exactly one (status, dataset) yield."""

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        SystemConfiguration.objects.create(folder_configuration=self.temp_dir)
        self.config = DicomServerConfig.objects.update_or_create(
            pk=1,
            defaults={'ae_title': 'TEST_SCP', 'host': '127.0.0.1',
                      'port': 11113}
        )[0]
        self.service = types.SimpleNamespace(
            config=self.config,
            _log_transaction=lambda *a, **k: None,
            service_status=types.SimpleNamespace(total_errors=0, save=lambda: None),
        )

    def test_no_matches_yields_zero(self):
        event = _fake_event()
        with mock.patch.object(c_get_handler, '_search_dicom_storage', return_value=[]):
            gen = handle_c_get(self.service, event)
            self.assertEqual(next(gen), 0)
            with self.assertRaises(StopIteration):
                next(gen)

    def test_each_file_gets_one_yield(self):
        file_a = _make_ct_file(self.temp_dir, '1.9.9.3')
        bad_path = os.path.join(self.temp_dir, 'missing2.dcm')
        with mock.patch.object(c_get_handler, '_search_dicom_storage',
                               return_value=[file_a, bad_path]):
            event = _fake_event()
            gen = handle_c_get(self.service, event)
            self.assertEqual(next(gen), 2)
            subops = list(gen)
        # 2 declared sub-operations + the final success yield that the
        # pynetdicom C-GET framework requires to send the final response.
        self.assertEqual(len(subops), 3, "declared sub-ops must each receive one yield")
        statuses = {y[0] for y in subops[:-1]}
        self.assertEqual(len(subops[:-1]), 2)
        self.assertIn(0xFF00, statuses)
        self.assertIn(0xC000, statuses)
        self.assertEqual(subops[-1], (0x0000, None), "final success yield")

    def test_source_has_no_dead_status_assignment(self):
        import inspect
        src = inspect.getsource(c_get_handler.handle_c_get)
        self.assertNotIn('status = yield', src)


class FinalStatusClassificationTestCase(TestCase):
    """F10 — SCU final-status check must not treat warnings (0xBxxx) or cancels
    (0xFE00) as rejection."""

    def _st(self, status):
        return types.SimpleNamespace(Status=status)

    def test_success_is_not_fatal(self):
        self.assertFalse(_is_fatal_final_status(self._st(0x0000)))
        self.assertFalse(_is_fatal_final_status(None))

    def test_warnings_and_cancel_are_not_fatal(self):
        for s in (0xB000, 0xB001, 0xB007, 0xFE00):
            self.assertFalse(_is_fatal_final_status(self._st(s)),
                             f"0x{s:04X} must not be treated as rejection")

    def test_true_failures_are_fatal(self):
        for s in (0x0100, 0x0110, 0xA801, 0xC000, 0xC511):
            self.assertTrue(_is_fatal_final_status(self._st(s)),
                            f"0x{s:04X} must be treated as rejection")


class AbortedAssociationFinalizationTestCase(TestCase):
    """F9 — an aborted association must finalize the AE's in-progress series
    (previously only released associations did, so a network blip mid-push
    silently dropped the final series from the processing chain)."""

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        SystemConfiguration.objects.create(folder_configuration=self.temp_dir)
        DicomServerConfig.objects.update_or_create(
            pk=1,
            defaults={'ae_title': 'TEST_SCP', 'host': '127.0.0.1',
                      'port': 11113}
        )
        self.series = DICOMSeries.objects.create(
            study=DICOMStudy.objects.create(
                patient=Patient.objects.create(patient_id='PT001'),
                study_instance_uid='1.2.3.4.5',
            ),
            series_instance_uid='1.2.3.4.5.6',
            series_root_path=self.temp_dir,
            instance_count=3,
        )

    def test_abort_handler_finalizes_series(self):
        c_store_handler._series_reception_state['TEST_AE'] = {
            'current_series_uid': self.series.series_instance_uid,
            'instance_count': 3,
            'sop_uids': set(),
            'file_paths': [],
        }
        service = DicomSCPService()
        self.assertTrue(service.initialize())
        event = _fake_event(calling_ae='TEST_AE')
        service._handle_association_aborted(event)

        self.assertNotIn('TEST_AE', c_store_handler._series_reception_state)
        self.series.refresh_from_db()
        self.assertTrue(self.series.series_files_fully_read)


class CStoreStatusCodesTestCase(TestCase):
    """F13 — NEMA §F.4.2.3.4.1.4 Table F.4.2-31 status codes."""

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.system_config = SystemConfiguration.objects.create(
            folder_configuration=self.temp_dir
        )
        self.config = DicomServerConfig.objects.update_or_create(
            pk=1,
            defaults={'ae_title': 'TEST_SCP', 'host': '127.0.0.1',
                      'port': 11113}
        )[0]
        self.config.storage_structure = 'flat'
        self.config.file_naming_convention = 'timestamp'
        self.config.trigger_processing_chain = False
        self.config.copy_to_handler_folder = False
        self.config.save()

        file_path = _make_ct_file(self.temp_dir, '1.9.9.10')
        with open(file_path, 'rb') as f:
            self.file_bytes = f.read()

        self.service = types.SimpleNamespace(
            config=self.config,
            _validate_calling_ae=lambda ae: ae == 'MODALITY',
            _log_transaction=lambda *a, **k: None,
        )

    def _event(self, sop_uid='1.9.9.10'):
        file_meta = FileMetaDataset()
        file_meta.MediaStorageSOPClassUID = CT_STORAGE
        file_meta.MediaStorageSOPInstanceUID = sop_uid
        file_meta.TransferSyntaxUID = ExplicitVRLittleEndian
        return types.SimpleNamespace(
            assoc=types.SimpleNamespace(
                requestor=types.SimpleNamespace(ae_title='MODALITY', address='127.0.0.1'),
            ),
            context=types.SimpleNamespace(transfer_syntax=ExplicitVRLittleEndian),
            file_meta=file_meta,
            encoded_dataset=lambda: self.file_bytes,
        )

    def test_unauthorized_ae_returns_0xA710(self):
        from dicom_server.handlers.c_store_handler import handle_c_store
        event = self._event()
        event.assoc.requestor.ae_title = 'EVIL_AE'
        with mock.patch('dicom_server.tasks.update_service_status_async') as m:
            m.delay.return_value = None
            status = handle_c_store(self.service, event)
        self.assertEqual(int(status.Status), 0xA710)

    def test_storage_failure_returns_0xA701(self):
        from dicom_server.handlers.c_store_handler import handle_c_store
        event = self._event()
        with mock.patch('builtins.open', side_effect=OSError('disk full')), \
             mock.patch('dicom_server.tasks.update_service_status_async') as m:
            m.delay.return_value = None
            status = handle_c_store(self.service, event)
        self.assertEqual(int(status.Status), 0xA701)

    def test_invalid_dataset_returns_0xA900(self):
        from dicom_server.handlers.c_store_handler import handle_c_store
        self.config.validate_dicom_on_receive = True
        self.config.reject_invalid_dicom = True
        self.config.save()
        # A dataset missing StudyInstanceUID fails _validate_dicom_dataset.
        # Patch pydicom.dcmread (the handler re-imports it locally).
        bad = Dataset()
        bad.PatientID = 'PT'
        with mock.patch('pydicom.dcmread', return_value=bad), \
             mock.patch('dicom_server.tasks.update_service_status_async') as m:
            m.delay.return_value = None
            status = handle_c_store(self.service, self._event())
        self.assertEqual(int(status.Status), 0xA900)

    def test_celery_failure_after_write_still_returns_success(self):
        """F13(c) — a broker error in the post-write status update must not
        turn an already-stored instance into a failure (the modality would
        re-send and create a duplicate)."""
        from dicom_server.handlers.c_store_handler import handle_c_store
        event = self._event()
        with mock.patch('dicom_server.tasks.update_service_status_async') as m, \
             mock.patch('dicom_server.tasks.update_storage_cache_async') as m2:
            m.delay.side_effect = RuntimeError('broker down')
            m2.delay.side_effect = RuntimeError('broker down')
            status = handle_c_store(self.service, event)
        self.assertEqual(status, 0x0000)
        # The file must have been written despite the broker failures
        self.assertEqual(len(os.listdir(self.temp_dir)), 2)


class FastPathRegistrationTestCase(TestCase):
    """F8 — with a flat + timestamp + no-validation config the C-STORE fast
    path does not decode the dataset, but DB registration / series tracking
    must still happen (previously it was silently skipped, leaving C-FIND/
    C-GET/C-MOVE and series completion without data)."""

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        SystemConfiguration.objects.create(folder_configuration=self.temp_dir)
        self.config = DicomServerConfig.objects.update_or_create(
            pk=1,
            defaults={
                'ae_title': 'TEST_SCP', 'host': '127.0.0.1', 'port': 11113,
                'storage_structure': 'flat',
                'file_naming_convention': 'timestamp',
                'validate_dicom_on_receive': False,
                'trigger_processing_chain': True,
                'copy_to_handler_folder': False,
            }
        )[0]
        file_path = _make_ct_file(self.temp_dir, '1.9.9.30')
        with open(file_path, 'rb') as f:
            self.file_bytes = f.read()
        self.service = types.SimpleNamespace(
            config=self.config,
            _validate_calling_ae=lambda ae: True,
            _log_transaction=lambda *a, **k: None,
        )

    def _event(self):
        file_meta = FileMetaDataset()
        file_meta.MediaStorageSOPClassUID = CT_STORAGE
        file_meta.MediaStorageSOPInstanceUID = '1.9.9.30'
        file_meta.TransferSyntaxUID = ExplicitVRLittleEndian
        return types.SimpleNamespace(
            assoc=types.SimpleNamespace(
                requestor=types.SimpleNamespace(ae_title='MODALITY', address='127.0.0.1'),
            ),
            context=types.SimpleNamespace(transfer_syntax=ExplicitVRLittleEndian),
            file_meta=file_meta,
            encoded_dataset=lambda: self.file_bytes,
        )

    def test_fast_path_still_registers_instance(self):
        from dicom_server.handlers.c_store_handler import handle_c_store
        with mock.patch('dicom_server.tasks.update_service_status_async') as m, \
             mock.patch('dicom_server.tasks.update_storage_cache_async') as m2, \
             mock.patch.object(
                 c_store_handler, '_trigger_task2_for_series',
                 return_value={'status': 'triggered', 'series_uid': '1.2.3.4.5.6'}
             ):
            m.delay.return_value = None
            m2.delay.return_value = None
            status = handle_c_store(self.service, self._event())
        self.assertEqual(status, 0x0000)
        self.assertEqual(
            DICOMInstance.objects.filter(sop_instance_uid='1.9.9.30').count(),
            1,
            "fast-path C-STORE must still register the instance in the DB (F8)"
        )


class DuplicateInstanceReplaceTestCase(TestCase):
    """F14 — re-sent SOP Instance UIDs are replaced (upsert), not skipped:
    the documented behavior for SCUs that re-send whole studies/series after
    a failure (VMS Dicom Filter pattern)."""

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        SystemConfiguration.objects.create(folder_configuration=self.temp_dir)
        self.config = DicomServerConfig.objects.update_or_create(
            pk=1,
            defaults={'ae_title': 'TEST_SCP', 'host': '127.0.0.1',
                      'port': 11113}
        )[0]

    def _register(self, sop_uid, file_path):
        ds = dcmread(file_path)
        return c_store_handler._process_cstore_file_to_database(
            file_path, ds, ae_title='TEST_AE'
        )

    def test_resend_replaces_db_row(self):
        f1 = _make_ct_file(self.temp_dir, '1.9.9.20')
        r1 = self._register('1.9.9.20', f1)
        self.assertEqual(r1['status'], 'success')
        self.assertEqual(DICOMInstance.objects.count(), 1)

        # Re-send the same instance to a (possibly new) file path
        f2 = self.temp_dir + '_resend'
        os.makedirs(f2)
        f2_path = _make_ct_file(f2, '1.9.9.20')
        r2 = self._register('1.9.9.20', f2_path)

        self.assertNotEqual(r2['status'], 'skipped',
                            "re-sent instances must not be skipped (F14)")
        instances = list(DICOMInstance.objects.filter(sop_instance_uid='1.9.9.20'))
        self.assertEqual(len(instances), 1, "exactly one row for the SOP instance")
        self.assertEqual(instances[0].instance_path, f2_path,
                         "DB row must point at the re-sent file")

    def test_identical_resend_is_idempotent(self):
        f1 = _make_ct_file(self.temp_dir, '1.9.9.21')
        self._register('1.9.9.21', f1)
        r2 = self._register('1.9.9.21', f1)
        self.assertEqual(DICOMInstance.objects.count(), 1)


class CFindAbortStatusTest(TestCase):
    """pynetdicom yields an *empty* Dataset as the C-FIND status when the
    peer times out, aborts the association, or sends an invalid response
    (documented contract of Association.send_c_find). The 2026-12-05
    production crash: the response loop's else-branch accessed
    ``status.Status`` on that empty Dataset ->
    AttributeError "'Dataset' object has no attribute 'Status'", which
    masked the real cause (the remote-side abort) in the job's
    error_message. An empty pydicom Dataset is falsy (it defines
    __len__), so the ``status and`` guards in the pending/success
    branches short-circuit WITHOUT touching .Status — only the else
    branch crashed."""

    def setUp(self):
        DicomServerConfig.objects.filter(pk=1).delete()
        DicomServerConfig.objects.update_or_create(
            pk=1, defaults={'ae_title': 'DRAW_SCP'})
        self.node = RemoteDicomNode.objects.create(
            name='Abort Node', host='10.9.8.7', port=104,
            outgoing_ae_title='REMOTE', supports_c_find=True,
            is_active=True,
        )

    def _service_with_responses(self, responses):
        from dicom_server.query_retrieve_service import (
            DicomQueryRetrieveService)

        class FakeAssoc:
            is_established = True

            def send_c_find(self, ds, sop_class):
                return iter(responses)

            def release(self):
                return True

        svc = DicomQueryRetrieveService()
        svc._ae = types.SimpleNamespace(
            associate=lambda *a, **k: FakeAssoc())
        return svc

    def _new_query(self):
        return DicomQuery.objects.create(
            query_id=uuid.uuid4(),
            remote_node=self.node,
            query_level='PATIENT',
            query_parameters={'PatientID': 'X'},
            status='pending',
        )

    def test_abort_yields_empty_dataset_marks_query_failed(self):
        """The abort contract: one pending response, then an empty status
        Dataset. Must surface as a clear failure, not an AttributeError."""
        pending = Dataset()
        pending.Status = 0xFF00
        svc = self._service_with_responses(
            [(pending, None), (Dataset(), None)])  # then: association aborted
        row = self._new_query()
        with self.assertRaises(Exception) as ctx:
            svc.query(self.node, 'PATIENT', {'PatientID': 'X'}, query_obj=row)
        msg = str(ctx.exception)
        self.assertIn('C-FIND aborted', msg,
                      'failure must name the real cause (abort), not a '
                      'Python AttributeError')
        self.assertNotIn("has no attribute 'Status'", msg)
        row.refresh_from_db()
        self.assertEqual(row.status, 'failed')
        self.assertIn('C-FIND aborted', row.error_message or '')

    def test_partial_results_before_abort_are_counted(self):
        pending = Dataset()
        pending.Status = 0xFF00
        identifier = Dataset()
        identifier.PatientID = 'X'
        svc = self._service_with_responses(
            [(pending, identifier), (Dataset(), None)])
        row = self._new_query()
        with self.assertRaises(Exception) as ctx:
            svc.query(self.node, 'PATIENT', {'PatientID': 'X'}, query_obj=row)
        self.assertIn('1 result(s) received before the abort',
                      str(ctx.exception))

    def test_normal_pending_then_success_still_works(self):
        pending = Dataset()
        pending.Status = 0xFF00
        identifier = Dataset()
        identifier.PatientID = 'X'
        final = Dataset()
        final.Status = 0x0000
        svc = self._service_with_responses(
            [(pending, identifier), (final, None)])
        row = self._new_query()
        out = svc.query(self.node, 'PATIENT', {'PatientID': 'X'},
                        query_obj=row)
        row.refresh_from_db()
        self.assertEqual(row.status, 'completed')


class CFindQueryBuilderTest(TestCase):
    """A C-FIND request contains the user's keys (with values) plus the
    level's standard attributes as empty-valued universal matches.

    The empty-valued attributes are NOT dropped: DCMTK-based Q/R SCPs
    (dcmqrscp / dcm4chee, "OFFIS_DCMTK_xxx") return only the attributes
    present in the request identifier, so without them match responses
    arrive stripped of PatientID/PatientName/UIDs ("Unknown" in the UI).
    PS3.4 C.4.2.2: an attribute with no value is a universal match and
    must not restrict matching; peers like Orthanc ignore it.
    (2026-12-06: F30's "clean query datasets" removed these and broke
    the DCMTK peer; restored with this rationale.)
    """

    def setUp(self):
        DicomServerConfig.objects.filter(pk=1).delete()
        DicomServerConfig.objects.update_or_create(
            pk=1, defaults={'ae_title': 'DRAW_SCP'})
        from dicom_server.query_retrieve_service import (
            DicomQueryRetrieveService)
        self.svc = DicomQueryRetrieveService()

    def test_study_level_includes_return_attributes(self):
        ds = self.svc._build_query_dataset('STUDY', {})
        tags = {int(t) for t in (e.tag for e in ds)}
        self.assertIn(0x00080052, tags)  # QueryRetrieveLevel
        # user-unset attributes are requested as empty universal matches
        self.assertEqual(ds.PatientID, '')
        self.assertEqual(ds.PatientName, '')
        self.assertEqual(ds.StudyInstanceUID, '')
        self.assertEqual(ds.StudyDate, '')
        self.assertEqual(ds.AccessionNumber, '')
        self.assertEqual(ds.NumberOfStudyRelatedSeries, '')
        self.assertEqual(ds.NumberOfStudyRelatedInstances, '')

    def test_user_values_override_return_attributes(self):
        ds = self.svc._build_query_dataset('STUDY', {'PatientID': '*'})
        self.assertEqual(ds.PatientID, '*')
        # the other standard attributes are still requested
        self.assertEqual(ds.PatientName, '')
        self.assertEqual(ds.StudyInstanceUID, '')

    def test_empty_user_values_become_return_requests(self):
        ds = self.svc._build_query_dataset(
            'PATIENT', {'PatientName': '', 'PatientID': '123'})
        self.assertEqual(ds.PatientID, '123')
        self.assertEqual(ds.PatientName, '')
        self.assertEqual(ds.PatientSex, '')  # level standard attribute


class CStoreFailureLoggingTest(TestCase):
    """Failure logging hardening (2026-12-05): failure lines must identify
    the peer (AE title + source IP), name the cause, and unexpected
    exceptions must carry their traceback into the LOG FILE (exc_info),
    not just stderr (the old code used traceback.print_exc() in
    _process_cstore_file_to_database, which never reached the log file)."""

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        SystemConfiguration.objects.create(folder_configuration=self.temp_dir)
        self.config = DicomServerConfig.objects.update_or_create(
            pk=1,
            defaults={
                'ae_title': 'TEST_SCP', 'host': '127.0.0.1', 'port': 11113,
                'validate_dicom_on_receive': True,
                'reject_invalid_dicom': True,
                'trigger_processing_chain': False,
            }
        )[0]
        path = _make_ct_file(self.temp_dir, '1.9.9.50')
        with open(path, 'rb') as f:
            self.file_bytes = f.read()
        self.service = types.SimpleNamespace(
            config=self.config,
            _validate_calling_ae=lambda ae: True,
            _log_transaction=lambda *a, **k: None,
        )

    def _event(self):
        file_meta = FileMetaDataset()
        file_meta.MediaStorageSOPClassUID = CT_STORAGE
        file_meta.MediaStorageSOPInstanceUID = '1.9.9.50'
        file_meta.TransferSyntaxUID = ExplicitVRLittleEndian
        return types.SimpleNamespace(
            assoc=types.SimpleNamespace(
                requestor=types.SimpleNamespace(
                    ae_title='MODALITY', address='10.1.2.3')),
            context=types.SimpleNamespace(transfer_syntax=ExplicitVRLittleEndian),
            file_meta=file_meta,
            encoded_dataset=lambda: self.file_bytes,
        )

    def test_validate_returns_missing_tag_list(self):
        from dicom_server.handlers import c_store_handler
        bad = Dataset()
        bad.PatientID = 'PT'
        self.assertEqual(
            set(c_store_handler._validate_dicom_dataset(bad)),
            {'StudyInstanceUID', 'SeriesInstanceUID', 'SOPInstanceUID'})
        good = dcmread(_make_ct_file(self.temp_dir, '1.9.9.51'))
        self.assertEqual(c_store_handler._validate_dicom_dataset(good), [])

    def test_invalid_dataset_log_names_peer_and_missing_tags(self):
        from dicom_server.handlers.c_store_handler import handle_c_store
        bad = Dataset()
        bad.PatientID = 'PT'
        with mock.patch('pydicom.dcmread', return_value=bad), \
             mock.patch('dicom_server.tasks.update_service_status_async') as m, \
             self.assertLogs('dicom_server', level='ERROR') as cm:
            m.delay.return_value = None
            handle_c_store(self.service, self._event())
        joined = '\n'.join(cm.output)
        self.assertIn('MODALITY', joined)
        self.assertIn('10.1.2.3', joined)
        self.assertIn('StudyInstanceUID', joined)

    def test_unexpected_failure_log_has_traceback_and_peer(self):
        """Top-level catch: peer identity + exc_info (traceback in the
        log file, not just stderr)."""
        from dicom_server.handlers.c_store_handler import handle_c_store
        with mock.patch('dicom_server.tasks.update_service_status_async') as m, \
             mock.patch.object(self.service, '_log_transaction',
                               side_effect=RuntimeError('db down')), \
             self.assertLogs('dicom_server', level='ERROR') as cm:
            m.delay.return_value = None
            handle_c_store(self.service, self._event())
        joined = '\n'.join(cm.output)
        self.assertIn('C-STORE failed', joined)
        self.assertIn('MODALITY', joined)
        self.assertIn('10.1.2.3', joined)
        self.assertTrue(any(r.exc_info for r in cm.records),
                        'unexpected failures must log the traceback (exc_info)')
