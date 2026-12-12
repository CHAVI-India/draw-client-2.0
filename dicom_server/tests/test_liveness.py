"""
Integration test for the on-demand DICOM liveness self-test.

Spins up an in-memory pynetdicom SCP and verifies that
``liveness.run_cstore_self_test`` can associate to it and C-STORE the
synthetic object, and that the object carries the reserved liveness study UID
(so the export pipeline can skip it).

These tests are model-free — they exercise the pure DICOM path in
``dicom_server/liveness.py``.
"""
import socket
import threading
import time

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from types import SimpleNamespace

from pynetdicom import AE, evt
from pynetdicom.sop_class import CTImageStorage
from pydicom.uid import ExplicitVRLittleEndian

from dicom_server import liveness
from dicom_server.dicom_scp_service import DicomSCPService
from dicom_server.models import DicomServerConfig


def _free_port():
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class LivenessSelfTestTC(TestCase):
    def setUp(self):
        self.stored = []
        self.lock = threading.Lock()

        def store_handler(event):
            with self.lock:
                self.stored.append(event.dataset)
            return 0x0000  # success

        self.scp_ae = AE(ae_title="TEST_SCP")
        self.scp_ae.add_supported_context(CTImageStorage, ExplicitVRLittleEndian)
        self.port = _free_port()
        self.scp = self.scp_ae.start_server(
            ("127.0.0.1", self.port),
            block=False,
            evt_handlers=[(evt.EVT_C_STORE, store_handler)],
        )
        # Wait until the port accepts connections.
        deadline = time.time() + 5
        while time.time() < deadline:
            try:
                with socket.create_connection(("127.0.0.1", self.port), timeout=1):
                    break
            except OSError:
                time.sleep(0.05)

    def tearDown(self):
        if self.scp is not None:
            self.scp.shutdown()

    def test_object_has_reserved_study_uid(self):
        ds = liveness.build_liveness_test_object()
        self.assertEqual(ds.StudyInstanceUID, liveness.LIVENESS_TEST_STUDY_UID)
        self.assertEqual(ds.SOPClassUID, CTImageStorage)
        self.assertEqual(file_meta_ts(ds), ExplicitVRLittleEndian)

    def test_cstore_self_test_succeeds(self):
        result = liveness.run_cstore_self_test(
            "127.0.0.1", self.port, "TEST_SCP", timeout=5
        )
        self.assertEqual(result["status"], "ok", result)
        self.assertIsNotNone(result["latency_ms"])
        self.assertIn("C-STORE accepted", result["detail"])

        with self.lock:
            self.assertEqual(len(self.stored), 1)
            self.assertEqual(
                self.stored[0].StudyInstanceUID, liveness.LIVENESS_TEST_STUDY_UID
            )
            self.assertEqual(self.stored[0].SOPInstanceUID, result["sop_instance_uid"])

    def test_cstore_self_test_fails_when_port_closed(self):
        # Point at a closed port (nothing listening).
        dead_port = _free_port()
        result = liveness.run_cstore_self_test("127.0.0.1", dead_port, "TEST_SCP", timeout=2)
        self.assertEqual(result["status"], "fail")
        self.assertTrue(result["error"])


def file_meta_ts(ds):
    return str(ds.file_meta.TransferSyntaxUID)


class LivenessPollerRunnerTC(LivenessSelfTestTC):
    """Drives the real in-container poller runner ``_run_self_test`` against
    the in-memory SCP (no claim threading — the claim machinery is covered
    elsewhere; this proves the runner stores + fills the job row)."""

    def test_run_self_test_success(self):
        from dicom_server.dicom_service import _run_self_test
        from dicom_server.models import DicomServerConfig, DicomSelfTest

        cfg = DicomServerConfig.objects.update_or_create(
            pk=1,
            defaults={"ae_title": "TEST_SCP", "port": self.port,
                      "dimse_timeout": 5},
        )[0]
        row = DicomSelfTest.objects.create()
        self.assertEqual(row.status, "pending")

        _run_self_test(row, "w1")
        row.refresh_from_db()

        self.assertEqual(row.status, "success", row.error)
        self.assertIsNotNone(row.checked_at)
        self.assertIsNotNone(row.latency_ms)
        self.assertTrue(row.sop_instance_uid)
        with self.lock:
            self.assertEqual(len(self.stored), 1)

    def test_run_self_test_fails_when_listener_down(self):
        from dicom_server.dicom_service import _run_self_test
        from dicom_server.models import DicomServerConfig, DicomSelfTest

        DicomServerConfig.objects.update_or_create(
            pk=1,
            defaults={"ae_title": "TEST_SCP", "port": _free_port()},
        )
        row = DicomSelfTest.objects.create()
        _run_self_test(row, "w1")
        row.refresh_from_db()
        self.assertEqual(row.status, "failed")
        self.assertTrue(row.error)


class LivenessRunViewTC(TestCase):
    def test_run_view_creates_selftest_and_node_tests(self):
        from django.contrib.auth.models import AnonymousUser
        from dicom_server.models import (RemoteDicomNode, DicomSelfTest,
                                        DicomConnectionTest, DicomServerConfig)

        DicomServerConfig.objects.update_or_create(
            pk=1, defaults={"ae_title": "TEST_SCP", "port": 11112})
        node = RemoteDicomNode.objects.create(
            name="remote1", host="10.0.0.5", port=104,
            outgoing_ae_title="REMOTE_AE", allow_incoming=False,
        )
        # A node without an outgoing AE should be skipped.
        RemoteDicomNode.objects.create(name="incoming_only", host="10.0.0.9", port=104)

        user = get_user_model().objects.create_user(username="op", password="x")
        client = self.client
        client.force_login(user)
        resp = client.post(reverse("dicom_server:liveness_test_run"))
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data["success"])
        self.assertEqual(len(DicomSelfTest.objects.all()), 1)
        self.assertEqual(len(DicomConnectionTest.objects.all()), 1)
        self.assertEqual(
            DicomConnectionTest.objects.first().node_id, node.id
        )

        # Status endpoint reflects the pending self-test.
        st_id = data["selftest_id"]
        resp2 = client.get(reverse("dicom_server:selftest_status", args=[st_id]))
        self.assertEqual(resp2.status_code, 200)
        self.assertEqual(resp2.json()["status"], "pending")


# ---------------------------------------------------------------------------
# Self-test AE vs. calling-AE validation (regression: "Association to
# DRAW_SCP@127.0.0.1:11112 was rejected" when require_calling_ae_validation
# is on — the self-test's own DRAW_LIVENESS association was rejected at ACSE
# level because no RemoteDicomNode row exists for it).
# ---------------------------------------------------------------------------

def _requested_event(calling_ae, address):
    """Fake EVT_REQUESTED event whose acse.send_reject records rejections."""
    rejects = []
    assoc = SimpleNamespace()
    assoc.requestor = SimpleNamespace(
        primitive=SimpleNamespace(calling_ae_title=calling_ae),
        address=address,
    )
    assoc.acse = SimpleNamespace(send_reject=lambda *a: rejects.append(a))
    return SimpleNamespace(assoc=assoc), rejects


class LivenessLoopbackExemptionTC(TestCase):
    """The reserved self-test AE passes ACSE validation from loopback only."""

    def setUp(self):
        self.svc = DicomSCPService()
        self.svc.config = DicomServerConfig.objects.update_or_create(
            pk=1,
            defaults={"ae_title": "DRAW_SCP",
                      "require_calling_ae_validation": True},
        )[0]
        # No RemoteDicomNode rows at all: every AE would be rejected
        # without the loopback exemption.

    def _run_handler(self, calling_ae, address):
        event, rejects = _requested_event(calling_ae, address)
        self.svc._log_transaction = lambda *a, **kw: None
        self.svc._handle_association_requested(event)
        return rejects

    def test_is_local_liveness_peer(self):
        ae = liveness.DEFAULT_SELFTEST_CALLING_AE
        self.assertTrue(self.svc._is_local_liveness_peer(ae, "127.0.0.1"))
        self.assertTrue(self.svc._is_local_liveness_peer(ae, "::1"))
        # Same title from a remote address is NOT exempt.
        self.assertFalse(self.svc._is_local_liveness_peer(ae, "10.0.0.5"))
        # Another AE from loopback is NOT exempt.
        self.assertFalse(self.svc._is_local_liveness_peer("CT_SCANNER", "127.0.0.1"))
        self.assertFalse(self.svc._is_local_liveness_peer("", "127.0.0.1"))
        self.assertFalse(self.svc._is_local_liveness_peer(ae, None))
        self.assertFalse(self.svc._is_local_liveness_peer(ae, "not-an-ip"))

    def test_selftest_ae_from_loopback_is_not_rejected(self):
        rejects = self._run_handler(
            liveness.DEFAULT_SELFTEST_CALLING_AE, "127.0.0.1")
        self.assertEqual(rejects, [])

    def test_selftest_ae_from_remote_is_rejected(self):
        rejects = self._run_handler(
            liveness.DEFAULT_SELFTEST_CALLING_AE, "10.0.0.5")
        self.assertEqual(len(rejects), 1)

    def test_unknown_ae_from_loopback_is_rejected(self):
        rejects = self._run_handler("CT_SCANNER", "127.0.0.1")
        self.assertEqual(len(rejects), 1)


class LivenessValidatingScpTC(TestCase):
    """End-to-end: ``run_cstore_self_test`` against an SCP whose EVT_REQUESTED
    is the real ``_handle_association_requested`` with calling-AE validation
    enabled and no allow-list rows. This is the exact scenario from the
    production failure (DRAW_LIVENESS rejected at ACSE level)."""

    def test_selftest_associates_and_stores_despite_validation(self):
        stored = []

        def store_handler(event):
            stored.append(event.dataset)
            return 0x0000

        svc = DicomSCPService()
        svc.config = DicomServerConfig.objects.update_or_create(
            pk=1,
            defaults={"ae_title": "DRAW_SCP",
                      "require_calling_ae_validation": True},
        )[0]
        svc._log_transaction = lambda *a, **kw: None  # no Celery in tests

        ae = AE(ae_title="DRAW_SCP")
        ae.add_supported_context(CTImageStorage, ExplicitVRLittleEndian)
        port = _free_port()
        server = ae.start_server(
            ("127.0.0.1", port), block=False,
            evt_handlers=[
                (evt.EVT_REQUESTED, svc._handle_association_requested),
                (evt.EVT_C_STORE, store_handler),
            ])
        try:
            deadline = time.time() + 5
            while time.time() < deadline:
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=1):
                        break
                except OSError:
                    time.sleep(0.05)

            result = liveness.run_cstore_self_test(
                "127.0.0.1", port, "DRAW_SCP", timeout=5)
            self.assertEqual(result["status"], "ok", result)
            self.assertEqual(len(stored), 1)
            self.assertEqual(
                stored[0].StudyInstanceUID, liveness.LIVENESS_TEST_STUDY_UID)
        finally:
            server.shutdown()
