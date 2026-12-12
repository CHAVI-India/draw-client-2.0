"""
Association-observability tests (P2 audit items):

- F22: `_log_association_contexts` emits an INFO summary of the negotiated
  presentation contexts (pynetdicom itself never logs per-context results).
- F23: `_describe_acse_rejection` / `_handle_association_rejected` capture the
  A-ASSOCIATE-RJ result/source/reason and put it on the ASSOCIATION transaction
  row's error_message.
- F24: `DicomServerConfig.logging_level` is wired to the pynetdicom logger
  hierarchy in initialize()/refresh_config().
"""

import logging
from types import SimpleNamespace

from django.test import SimpleTestCase, TestCase

from pynetdicom.sop_class import CTImageStorage
from pydicom.uid import (
    ExplicitVRLittleEndian,
    ImplicitVRLittleEndian,
    JPEGLosslessSV1,
)

from dicom_handler.models import SystemConfiguration

from dicom_server.dicom_scp_service import DicomSCPService
from dicom_server.models import DicomServerConfig


def _fake_assoc(accepted=None, rejected=None, calling_ae='TEST_AE',
                address='10.0.0.9'):
    """Minimal stand-in for a pynetdicom Association (acceptor side)."""
    assoc = SimpleNamespace()
    assoc.requestor = SimpleNamespace(ae_title=calling_ae, address=address)
    assoc.accepted_contexts = accepted or []
    assoc.rejected_contexts = rejected or []
    assoc.acceptor = SimpleNamespace(primitive=None)
    return assoc


def _fake_cx(abstract, transfer_syntaxes, result=0x00):
    cx = SimpleNamespace()
    cx.abstract_syntax = abstract
    cx.transfer_syntax = list(transfer_syntaxes)
    cx.result = result
    return cx


class AssociationContextSummaryTest(SimpleTestCase):
    """F22: per-context negotiation results at INFO."""

    def test_logs_accepted_and_rejected_contexts(self):
        svc = DicomSCPService()
        accepted = [_fake_cx(CTImageStorage,
                             [ImplicitVRLittleEndian, JPEGLosslessSV1], 0x00)]
        rejected = [
            _fake_cx(CTImageStorage, [JPEGLosslessSV1], 0x04),
            _fake_cx('1.2.840.10008.5.1.4.1.1.999', [ImplicitVRLittleEndian], 0x03),
        ]
        assoc = _fake_assoc(accepted=accepted, rejected=rejected)
        with self.assertLogs('dicom_server.dicom_scp_service', level='INFO') as cm:
            svc._log_association_contexts(assoc)
        out = '\n'.join(cm.output)
        self.assertIn('presentation contexts negotiated with TEST_AE', out)
        self.assertIn('[accepted] 1.2.840.10008.5.1.4.1.1.2', out)
        self.assertIn('-> 1.2.840.10008.1.2', out)  # chosen (first) transfer syntax
        self.assertIn('[rejected: transfer-syntaxes-not-supported]', out)
        self.assertIn('[rejected: abstract-syntax-not-supported]', out)

    def test_no_contexts_no_log(self):
        svc = DicomSCPService()
        records = []

        class _Capture(logging.Handler):
            def emit(self, record):
                records.append(record)

        log = logging.getLogger('dicom_server.dicom_scp_service')
        handler = _Capture(level=logging.INFO)
        log.addHandler(handler)
        try:
            svc._log_association_contexts(_fake_assoc())
        finally:
            log.removeHandler(handler)
        self.assertEqual(records, [])

    def test_malformed_association_is_swallowed(self):
        svc = DicomSCPService()
        broken = SimpleNamespace(requestor=None)
        # Must not raise (pure observability code).
        svc._log_association_contexts(broken)


class AcseRejectionReasonTest(SimpleTestCase):
    """F23: A-ASSOCIATE-RJ result/source/reason capture."""

    def _svc(self):
        return DicomSCPService()

    def test_max_associations_rejection(self):
        # pynetdicom's max-associations reject: (0x02, 0x03, 0x02)
        assoc = _fake_assoc()
        assoc.acceptor.primitive = SimpleNamespace(
            result=0x02, result_source=0x03, diagnostic=0x02)
        desc = self._svc()._describe_acse_rejection(assoc)
        self.assertEqual(
            desc,
            'A-ASSOCIATE-RJ result=0x2 '
            'source=service-provider-presentation reason=local-limit-exceeded')

    def test_calling_ae_rejection(self):
        assoc = _fake_assoc()
        assoc.acceptor.primitive = SimpleNamespace(
            result=0x01, result_source=0x01, diagnostic=0x03)
        desc = self._svc()._describe_acse_rejection(assoc)
        self.assertEqual(
            desc,
            'A-ASSOCIATE-RJ result=0x1 source=service-user '
            'reason=calling-ae-title-not-recognised')

    def test_no_primitive_returns_none(self):
        self.assertIsNone(self._svc()._describe_acse_rejection(_fake_assoc()))

    def test_handle_rejected_passes_reason_to_transaction(self):
        svc = self._svc()
        captured = {}

        def fake_log_transaction(transaction_type, status, event, **kwargs):
            captured.update(transaction_type=transaction_type, status=status,
                            **kwargs)

        svc._log_transaction = fake_log_transaction
        assoc = _fake_assoc()
        assoc.acceptor.primitive = SimpleNamespace(
            result=0x02, result_source=0x03, diagnostic=0x02)
        event = SimpleNamespace(assoc=assoc)
        svc._handle_association_rejected(event)
        self.assertEqual(captured['transaction_type'], 'ASSOCIATION')
        self.assertEqual(captured['status'], 'REJECTED')
        self.assertIn('local-limit-exceeded', captured['error_message'])

    def test_handle_rejected_without_reason(self):
        svc = self._svc()
        captured = {}

        def fake_log_transaction(transaction_type, status, event, **kwargs):
            captured.update(transaction_type=transaction_type, status=status,
                            **kwargs)

        svc._log_transaction = fake_log_transaction
        svc._handle_association_rejected(SimpleNamespace(assoc=_fake_assoc()))
        self.assertEqual(captured['status'], 'REJECTED')
        self.assertNotIn('error_message', captured)


class PynetdicomLogLevelWiringTest(TestCase):
    """F24: the DB logging_level reaches the pynetdicom loggers."""

    def setUp(self):
        # initialize() reads the storage path from the SystemConfiguration
        # singleton (dicom_handler app); ensure it exists in the test DB.
        SystemConfiguration.objects.get_or_create(pk=1)
        # Keep a handle so we can restore whatever was there before.
        self._original_pynetdicom_level = logging.getLogger('pynetdicom').level
        self._original_ours = logging.getLogger(
            'dicom_server.dicom_scp_service').level

    def tearDown(self):
        logging.getLogger('pynetdicom').setLevel(self._original_pynetdicom_level)
        logging.getLogger('dicom_server.dicom_scp_service').setLevel(
            self._original_ours)

    def test_initialize_applies_level_to_pynetdicom(self):
        DicomServerConfig.objects.update_or_create(
            pk=1, defaults={'ae_title': 'TEST_SCP',
                            'logging_level': 'DEBUG'})
        svc = DicomSCPService()
        self.assertTrue(svc.initialize())
        self.assertEqual(logging.getLogger('pynetdicom').level, logging.DEBUG)
        self.assertEqual(logging.getLogger(
            'dicom_server.dicom_scp_service').level, logging.DEBUG)

    def test_refresh_config_applies_new_level(self):
        cfg = DicomServerConfig.objects.update_or_create(
            pk=1, defaults={'ae_title': 'TEST_SCP',
                            'logging_level': 'INFO'})[0]
        svc = DicomSCPService()
        self.assertTrue(svc.initialize())
        self.assertEqual(logging.getLogger('pynetdicom').level, logging.INFO)

        # Simulate an operator switching the level in the UI.
        DicomServerConfig.objects.filter(pk=1).update(logging_level='WARNING')
        self.assertTrue(svc.refresh_config(force=True))
        self.assertEqual(logging.getLogger('pynetdicom').level, logging.WARNING)
