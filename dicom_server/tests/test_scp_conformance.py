"""
Conformance regressions for the SCP AE configuration (P0/P1 audit items):

- F19 (as corrected): the "JPEG Lossless" flag must register the standard
  1.2.840.10008.1.2.4.70 (pydicom's JPEGLosslessSV1 — NOT the legacy 4.57),
  and also the legacy 4.57 for older modalities.
- F20: with C-GET enabled, storage contexts must be dual-role locked
  (scu_role=True, scp_role=True) so that both C-GET (we send the C-STOREs)
  and plain C-STORE from role-proposing senders work.
- F21: with C-MOVE enabled, the SCP AE must have requested storage contexts,
  otherwise pynetdicom's C-MOVE sub-operation association
  (ae.associate without request contexts) raises RuntimeError and every
  inbound C-MOVE fails with C515.
- F25: Implicit VR Little Endian is the mandatory transfer syntax fallback
  (PS3.5 §10.1) and must not be disable-able.
"""

import threading
import time

from django.core.exceptions import ValidationError
from django.test import SimpleTestCase, TestCase

from pynetdicom import AE, StoragePresentationContexts, evt
from pynetdicom.presentation import PresentationContext, negotiate_as_acceptor
from pynetdicom.sop_class import (
    CTImageStorage,
    MRImageStorage,
    RTDoseStorage,
    RTPlanStorage,
    RTStructureSetStorage,
    SecondaryCaptureImageStorage,
    StudyRootQueryRetrieveInformationModelFind,
    StudyRootQueryRetrieveInformationModelMove,
    Verification,
)
from pydicom.uid import (
    ExplicitVRLittleEndian,
    ImplicitVRLittleEndian,
    JPEGLossless as JPEG_LOSSLESS_LEGACY_457,   # 1.2.840.10008.1.2.4.57
    JPEGLosslessSV1 as JPEG_LOSSLESS_STANDARD_470,  # 1.2.840.10008.1.2.4.70
)

from dicom_server.dicom_scp_service import DicomSCPService
from dicom_server.models import DicomServerConfig

STORAGE_CLASSES = (
    CTImageStorage,
    MRImageStorage,
    RTStructureSetStorage,
    RTPlanStorage,
    RTDoseStorage,
    SecondaryCaptureImageStorage,
)
QR_CLASSES = (
    StudyRootQueryRetrieveInformationModelFind,
    Verification,
)


def _make_service(**overrides):
    """Build a DicomSCPService with an in-memory config (no DB access)."""
    svc = DicomSCPService()
    cfg = DicomServerConfig()
    cfg.ae_title = 'TEST_SCP'
    for key, value in overrides.items():
        setattr(cfg, key, value)
    svc.config = cfg
    svc.ae = AE(ae_title=cfg.ae_title)
    svc._configure_sop_classes()
    svc._configure_transfer_syntaxes()
    svc._configure_requested_contexts()
    return svc


def _context_for(service, abstract_syntax):
    for cx in service.ae.supported_contexts:
        if cx.abstract_syntax == abstract_syntax:
            return cx
    raise AssertionError(f"{abstract_syntax} not in supported contexts")


class LosslessJpegUidsTest(SimpleTestCase):
    """F19 (as corrected): lossless-JPEG UID registration."""

    def test_standard_470_registered_when_enabled(self):
        svc = _make_service(support_jpeg_lossless=True)
        ts = _context_for(svc, CTImageStorage).transfer_syntax
        self.assertIn(JPEG_LOSSLESS_STANDARD_470, ts,
                      "the standard 4.70 'lossless JPEG' must be accepted")

    def test_legacy_457_registered_when_enabled(self):
        svc = _make_service(support_jpeg_lossless=True)
        ts = _context_for(svc, CTImageStorage).transfer_syntax
        self.assertIn(JPEG_LOSSLESS_LEGACY_457, ts,
                      "the legacy 4.57 variant should be accepted too")

    def test_neither_registered_when_disabled(self):
        svc = _make_service(support_jpeg_lossless=False)
        ts = _context_for(svc, CTImageStorage).transfer_syntax
        self.assertNotIn(JPEG_LOSSLESS_STANDARD_470, ts)
        self.assertNotIn(JPEG_LOSSLESS_LEGACY_457, ts)

    def test_implicit_and_explicit_on_by_default(self):
        svc = _make_service()
        ts = _context_for(svc, CTImageStorage).transfer_syntax
        self.assertIn(ImplicitVRLittleEndian, ts)
        self.assertIn(ExplicitVRLittleEndian, ts)


class CGetRoleLockTest(SimpleTestCase):
    """F20: dual-role lock on storage contexts while C-GET is enabled."""

    def test_storage_contexts_dual_role_when_cget_enabled(self):
        svc = _make_service(enable_c_get=True)
        for cls in STORAGE_CLASSES:
            cx = _context_for(svc, cls)
            self.assertTrue(cx.scp_role, f"{cls.name}: scp_role must stay True")
            self.assertTrue(cx.scu_role, f"{cls.name}: scu_role must be True (F20)")

    def test_roles_not_set_when_cget_disabled(self):
        svc = _make_service(enable_c_get=False, enable_c_move=False)
        # No Q/R -> only the configured storage classes, no role locking.
        cx = _context_for(svc, CTImageStorage)
        self.assertIsNone(cx.scu_role)
        self.assertIsNone(cx.scp_role)

    def test_negotiation_accepts_plain_store_requestor(self):
        """A storage SCU proposing its default roles (1, 0) must be accepted
        (the old (False, True) lock rejected it with result 0x01)."""
        svc = _make_service(enable_c_get=True)
        ac = _context_for(svc, CTImageStorage)
        rq = PresentationContext()
        rq.context_id = 1
        rq.abstract_syntax = CTImageStorage
        rq.transfer_syntax = [ImplicitVRLittleEndian]
        result, _ = negotiate_as_acceptor([rq], [ac], {CTImageStorage: (True, False)})
        self.assertEqual(result[0].result, 0x00,
                         "plain C-STORE requestor must not be rejected")
        # as_scu/as_scp on the result context describe the *acceptor's* (our)
        # role: default roles keep us the storage SCP.
        self.assertTrue(result[0].as_scp and not result[0].as_scu,
                        "default roles: requestor SCU, acceptor (us) SCP")

    def test_negotiation_inverts_for_cget_requestor(self):
        """A C-GET-SCU proposing (0, 1) gets inverted roles: we act as
        storage SCU so we can send the C-STOREs back on the association."""
        svc = _make_service(enable_c_get=True)
        ac = _context_for(svc, CTImageStorage)
        rq = PresentationContext()
        rq.context_id = 1
        rq.abstract_syntax = CTImageStorage
        rq.transfer_syntax = [ImplicitVRLittleEndian]
        result, _ = negotiate_as_acceptor([rq], [ac], {CTImageStorage: (False, True)})
        self.assertEqual(result[0].result, 0x00, "C-GET requestor must be accepted")
        self.assertTrue(result[0].as_scu is True,
                        "we must act as storage SCU to send C-GET C-STOREs")


class CMoveRequestedContextsTest(SimpleTestCase):
    """F21: the SCP AE needs requested storage contexts for the C-MOVE
    sub-operation association (pynetdicom calls ae.associate without
    explicit request contexts; empty requested_contexts -> RuntimeError
    -> C515 final on every inbound C-MOVE)."""

    def test_requested_contexts_registered_when_cmove_enabled(self):
        svc = _make_service(enable_c_move=True)
        self.assertGreater(len(svc.ae.requested_contexts), 0)
        uids = {cx.abstract_syntax for cx in svc.ae.requested_contexts}
        self.assertIn(CTImageStorage, uids)
        # Within pynetdicom's 128-item requested-context limit.
        self.assertLessEqual(len(svc.ae.requested_contexts), 128)

    def test_requested_contexts_use_configured_transfer_syntaxes(self):
        svc = _make_service(enable_c_move=True, support_jpeg_baseline=False,
                            support_rle_lossless=False)
        ct = [cx for cx in svc.ae.requested_contexts
              if cx.abstract_syntax == CTImageStorage][0]
        self.assertIn(ImplicitVRLittleEndian, ct.transfer_syntax)
        self.assertIn(ExplicitVRLittleEndian, ct.transfer_syntax)

    def test_no_requested_contexts_when_cmove_disabled(self):
        svc = _make_service(enable_c_move=False)
        self.assertEqual(len(svc.ae.requested_contexts), 0)

    def test_sub_operation_association_smoke(self):
        """End-to-end regression: associate with a real in-process storage
        SCP using exactly the call pynetdicom makes for C-MOVE sub-operations
        (ae.associate(host, port, ae_title=...) with no request contexts).
        Before the fix this raised RuntimeError('At least one requested
        presentation context is required ...')."""
        from pynetdicom.sop_class import CTImageStorage as CT

        dest_ae = AE('DEST_SCP')
        for cx in StoragePresentationContexts:
            dest_ae.add_supported_context(cx.abstract_syntax)

        def _store(event):
            return 0x0000

        server = dest_ae.start_server(
            ('127.0.0.1', 0), block=False,
            evt_handlers=[(evt.EVT_C_STORE, _store)],
        )
        try:
            host, port = server.server_address
            svc = _make_service(enable_c_move=True)
            assoc = svc.ae.associate(host, port, ae_title='DEST_SCP')
            try:
                self.assertTrue(assoc.is_established,
                                "sub-operation association must be established")
                accepted = {cx.abstract_syntax for cx in assoc.accepted_contexts}
                self.assertIn(CT, accepted,
                              "CT storage context must be negotiated")
                ct_cx = [cx for cx in assoc.accepted_contexts
                         if cx.abstract_syntax == CT][0]
                self.assertIn(ImplicitVRLittleEndian, ct_cx.transfer_syntax)
            finally:
                if assoc.is_established:
                    assoc.release()
        finally:
            server.shutdown()

    def test_cmove_roundtrip_sub_operation_store(self):
        """Full C-MOVE as archive: a remote SCU C-MOVes a CT instance from us;
        the sub-operation C-STORE must reach the destination (DEST_SCP).
        Exercises the whole _move_scp path that F21 broke."""
        from pydicom import Dataset
        from pynetdicom.sop_class import CTImageStorage as CT

        received = []
        lock = threading.Lock()

        def _store(event):
            with lock:
                received.append(event.dataset.SOPInstanceUID)
            return 0x0000

        dest_ae = AE('DEST_SCP')
        for cx in StoragePresentationContexts:
            dest_ae.add_supported_context(cx.abstract_syntax)
        dest_server = dest_ae.start_server(
            ('127.0.0.1', 0), block=False,
            evt_handlers=[(evt.EVT_C_STORE, _store)],
        )
        dest_addr = dest_server.server_address

        # The archive AE: our configured SCP (C-MOVE enabled) with a handler
        # that yields the destination and one C-STORE payload.
        archive = _make_service(enable_c_move=True, enable_c_find=False,
                                enable_c_get=False)

        instance = Dataset()
        instance.SOPClassUID = CT
        instance.SOPInstanceUID = '1.2.840.10008.5.1.4.1.1.7.1'
        instance.StudyInstanceUID = '1.2.840.10008.5.1.4.1.1.7'
        instance.PatientID = 'TESTPAT'
        # pynetdicom's send_c_store needs file-meta to pick the presentation
        # context; real dcmread files carry it.
        from pydicom import FileMetaDataset
        fm = FileMetaDataset()
        fm.MediaStorageSOPClassUID = CT
        fm.MediaStorageSOPInstanceUID = instance.SOPInstanceUID
        fm.TransferSyntaxUID = ImplicitVRLittleEndian
        instance.file_meta = fm

        def _move(event):
            # First yield: move destination (host, port)
            yield (dest_addr[0], dest_addr[1])
            # Second yield: number of sub-operations
            yield 1
            # Pending (0xFF00) + the dataset triggers the C-STORE
            # sub-operation on the destination association.
            yield (0xFF00, instance)

        archive_server = archive.ae.start_server(
            ('127.0.0.1', 0), block=False,
            evt_handlers=[(evt.EVT_C_MOVE, _move)],
        )
        archive_addr = archive_server.server_address
        try:
            client = AE('MOVE_CLIENT')
            client.add_requested_context(
                StudyRootQueryRetrieveInformationModelMove
            )
            assoc = client.associate(archive_addr[0], archive_addr[1],
                                     ae_title='TEST_SCP')
            self.assertTrue(assoc.is_established)
            identifier = Dataset()
            identifier.QueryRetrieveLevel = 'STUDY'
            identifier.StudyInstanceUID = '1.2.840.10008.5.1.4.1.1.7'
            pairs = list(assoc.send_c_move(
                identifier, 'DEST_SCP',
                StudyRootQueryRetrieveInformationModelMove,
            ))
            self.assertTrue(pairs, "expected a final C-MOVE response")
            # pynetdicom yields (status Dataset, identifier); the final
            # pair carries the Status in the first element.
            final_status = pairs[-1][0].Status
            # The sub-operation C-STORE must have been stored at DEST_SCP.
            deadline = time.time() + 5
            while not received and time.time() < deadline:
                time.sleep(0.05)
            self.assertEqual(received, ['1.2.840.10008.5.1.4.1.1.7.1'],
                             f"C-MOVE sub-operation C-STORE must reach the "
                             f"destination (final status {final_status:#06x})")
        finally:
            archive_server.shutdown()
            dest_server.shutdown()


class ImplicitVrRequiredTest(TestCase):
    """F25: Implicit VR Little Endian must not be disable-able."""

    def test_clean_rejects_implicit_off(self):
        cfg = DicomServerConfig(pk=1, ae_title='TEST_SCP',
                                support_implicit_vr_little_endian=False)
        with self.assertRaises(ValidationError) as ctx:
            cfg.clean()
        self.assertIn('support_implicit_vr_little_endian',
                      ctx.exception.message_dict)

    def test_save_rejects_implicit_off(self):
        cfg = DicomServerConfig.objects.create(
            pk=1, ae_title='TEST_SCP',
        )
        cfg.support_implicit_vr_little_endian = False
        with self.assertRaises(ValidationError):
            cfg.save()

    def test_explicit_still_can_be_toggled(self):
        cfg = DicomServerConfig.objects.create(
            pk=1, ae_title='TEST_SCP',
            support_explicit_vr_little_endian=False,
        )
        # Explicit VR off is allowed (implicit stays on).
        self.assertFalse(cfg.support_explicit_vr_little_endian)
        cfg.support_explicit_vr_little_endian = True
        cfg.save()  # must not raise
        self.assertTrue(cfg.support_explicit_vr_little_endian)


class ImplementationIdentityTest(SimpleTestCase):
    """F26: the SCP AE presents a stable, self-defined implementation
    identity (PS3.5 Annex U), not pynetdicom's upgrade-volatile defaults."""

    def test_stable_identity_set_on_ae(self):
        svc = _make_service()
        svc.ae = AE('DRAW_SCP')
        svc._set_implementation_identity()
        self.assertEqual(svc.ae.implementation_class_uid,
                         '1.2.826.0.1.3680043.9.9999.1.1')
        self.assertEqual(svc.ae.implementation_version_name, 'DRAWS')

    def test_identity_differs_from_pynetdicom_defaults(self):
        svc = _make_service()
        svc.ae = AE('DRAW_SCP')
        self.assertNotEqual(svc.IMPLEMENTATION_CLASS_UID,
                            svc.ae.implementation_class_uid,
                            'must not rely on the pynetdicom default')
        svc._set_implementation_identity()
        self.assertNotEqual(svc.ae.implementation_class_uid,
                            '1.2.826.0.1.3680043.9.3811.3.0.4')
