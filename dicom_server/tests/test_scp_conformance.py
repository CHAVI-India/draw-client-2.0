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

import os
import shutil
import tempfile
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
    StudyRootQueryRetrieveInformationModelGet,
    Verification,
)
from pydicom import Dataset, FileMetaDataset
from pydicom.uid import (
    ExplicitVRLittleEndian,
    ExplicitVRBigEndian,
    ImplicitVRLittleEndian,
    JPEGBaseline8Bit as JPEGBASELINE,
    JPEGLossless as JPEG_LOSSLESS_LEGACY_457,   # 1.2.840.10008.1.2.4.57
    JPEGLosslessSV1 as JPEG_LOSSLESS_STANDARD_470,  # 1.2.840.10008.1.2.4.70
    JPEG2000Lossless as JPEG2000_LOSSLESS,
    RLELossless as RLE_LOSSLESS,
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


    def test_cmove_cancel_mid_transfer(self):
        """F5: a C-CANCEL arriving mid-transfer must be honored.

        The handler checks ``event.is_cancelled(event.request.MessageID)``
        before each sub-operation (exactly as the production
        ``c_move_handler`` does) and yields ``(0xFE00, None)`` once the cancel
        is seen; the framework must then answer the requesting SCU with a
        final C-MOVE-RSP of 0xFE00 and honest counters, and the remaining
        instances must never reach the destination.
        """
        import threading as _threading

        from pydicom import Dataset, FileMetaDataset
        from pynetdicom.sop_class import CTImageStorage as CT

        received = []
        lock = _threading.Lock()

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

        archive = _make_service(enable_c_move=True, enable_c_find=False,
                                enable_c_get=False)

        instances = []
        for i in range(4):
            ds = Dataset()
            ds.SOPClassUID = CT
            ds.SOPInstanceUID = f'1.2.840.10008.5.1.4.1.1.7.{i}'
            ds.StudyInstanceUID = '1.2.840.10008.5.1.4.1.1.7'
            fm = FileMetaDataset()
            fm.MediaStorageSOPClassUID = CT
            fm.MediaStorageSOPInstanceUID = ds.SOPInstanceUID
            fm.TransferSyntaxUID = ImplicitVRLittleEndian
            ds.file_meta = fm
            instances.append(ds)

        def _move(event):
            yield (dest_addr[0], dest_addr[1])
            yield len(instances)
            for ds in instances:
                # The production F5 check (c_move_handler.handle_c_move):
                # event.is_cancelled is a property that matches the cancel's
                # Message ID Being Responded To against this C-MOVE's ID.
                if event.is_cancelled:
                    yield (0xFE00, None)
                    return
                time.sleep(0.25)  # give the C-CANCEL time to arrive
                yield (0xFF00, ds)

        archive_server = archive.ae.start_server(
            ('127.0.0.1', 0), block=False,
            evt_handlers=[(evt.EVT_C_MOVE, _move)],
        )
        archive_addr = archive_server.server_address
        try:
            client = AE('CANCEL_CLIENT')
            client.add_requested_context(
                StudyRootQueryRetrieveInformationModelMove
            )
            assoc = client.associate(archive_addr[0], archive_addr[1],
                                     ae_title='TEST_SCP')
            self.assertTrue(assoc.is_established)

            def cancel_after_a_beat():
                time.sleep(0.6)
                assoc.send_c_cancel(
                    1,
                    query_model=StudyRootQueryRetrieveInformationModelMove,
                )

            t = _threading.Thread(target=cancel_after_a_beat)
            t.start()
            identifier = Dataset()
            identifier.QueryRetrieveLevel = 'STUDY'
            identifier.StudyInstanceUID = '1.2.840.10008.5.1.4.1.1.7'
            pairs = list(assoc.send_c_move(
                identifier, 'DEST_SCP',
                StudyRootQueryRetrieveInformationModelMove,
                msg_id=1,
            ))
            t.join()
            self.assertTrue(pairs, 'expected a final C-MOVE response')
            final = pairs[-1][0]
            self.assertEqual(int(final.Status), 0xFE00,
                             'a cancelled C-MOVE must end 0xFE00')
            self.assertGreaterEqual(len(received), 1,
                                    'some sub-operations should be delivered '
                                    'before the cancel takes effect')
            self.assertLess(len(received), len(instances),
                            'instances after the cancel must not be sent')
            completed = int(final.get('NumberOfCompletedSuboperations', 0))
            # (0008,0054) is NumberOfRemainingSuboperations
            remaining = int(final.get('NumberOfRemainingSuboperations', 0))
            self.assertEqual(completed, len(received),
                             'completed counter must match what the '
                             'destination actually received')
            self.assertEqual(remaining, len(instances) - completed,
                             'remaining counter must account for the tail')
        finally:
            archive_server.shutdown()
            dest_server.shutdown()


class ImplicitVrRequiredTest(TestCase):
    """F25: Implicit VR Little Endian must not be disable-able."""

    def setUp(self):
        # A preserved test DB (--keepdb) may carry a pk=1 config committed
        # by the live integration suite (it writes rows outside the test
        # transaction so the service subprocess can see them).
        DicomServerConfig.objects.filter(pk=1).delete()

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


class QRRequestedContextsTest(TestCase):
    """F27: outbound C-GET requires storage contexts in the *requested*
    set of the QR SCU's AE.

    pynetdicom only puts requested contexts on the wire of an outbound
    association; supported contexts are inert there. The remote C-GET-SCP
    needs the SCU role on a storage context we requested (with role
    inversion via ext_neg) before it can send C-STORE sub-operations —
    otherwise the first sub-operation fails and the C-GET ends A702.

    The fix must also respect the 128-presentation-context DICOM limit
    (1 echo + 3 find + 2 move/get for the node model + 120 storage).
    """

    def _service(self, model='study'):
        from dicom_server.models import RemoteDicomNode
        from dicom_server.query_retrieve_service import (
            DicomQueryRetrieveService,
        )
        node = RemoteDicomNode(
            name=f'qr-ctx-{model}',
            host='127.0.0.1',
            port=11112,
            query_retrieve_model=model,
        )
        svc = DicomQueryRetrieveService(remote_node=node)
        return svc.ae  # triggers lazy construction

    def test_requested_count_within_dicom_limit(self):
        ae = self._service()
        self.assertLessEqual(
            len(ae.requested_contexts), 128,
            'DICOM allows at most 128 presentation contexts per '
            'association (PS3.8 §9.2.2)')

    def test_storage_contexts_are_requested(self):
        ae = self._service()
        requested = [cx.abstract_syntax for cx in ae.requested_contexts]
        supported = set(cx.abstract_syntax for cx in ae.supported_contexts)
        self.assertIn(CTImageStorage, requested,
                      'C-GET sub-operation C-STOREs need requested '
                      'storage contexts on the outbound association (F27)')
        self.assertIn(MRImageStorage, requested)
        # They must not merely be *supported* (inert on outbound associates)
        self.assertNotIn(CTImageStorage, supported,
                         'F27: storage contexts must be REQUESTED on the '
                         'QR SCU\'s AE, not merely supported')
        self.assertEqual(len(requested), len(set(requested)),
                         'duplicate requested contexts')

    def test_move_get_follow_node_model(self):
        from pynetdicom.sop_class import (
            PatientRootQueryRetrieveInformationModelGet,
            PatientRootQueryRetrieveInformationModelMove,
        )
        ae = self._service('study')
        requested = set(cx.abstract_syntax for cx in ae.requested_contexts)
        self.assertIn(StudyRootQueryRetrieveInformationModelGet, requested)
        self.assertIn(StudyRootQueryRetrieveInformationModelMove, requested)
        self.assertNotIn(PatientRootQueryRetrieveInformationModelGet,
                         requested,
                         'node model is Study Root: Patient Root Get/Move '
                         'must stay out of the requested set')

        ae_p = self._service('patient')
        requested_p = set(cx.abstract_syntax for cx in ae_p.requested_contexts)
        self.assertIn(PatientRootQueryRetrieveInformationModelGet,
                      requested_p)
        self.assertIn(PatientRootQueryRetrieveInformationModelMove,
                      requested_p)

    def test_find_contexts_cover_all_models(self):
        from pynetdicom.sop_class import (
            PatientRootQueryRetrieveInformationModelFind,
            PatientStudyOnlyQueryRetrieveInformationModelFind,
        )
        ae = self._service()
        requested = set(cx.abstract_syntax for cx in ae.requested_contexts)
        # Query level is chosen per job, so all three Find models stay in.
        for cls in (
            PatientRootQueryRetrieveInformationModelFind,
            StudyRootQueryRetrieveInformationModelFind,
            PatientStudyOnlyQueryRetrieveInformationModelFind,
        ):
            self.assertIn(cls, requested)


class StorageTransferSyntaxSourceTest(TestCase):
    """DicomServerConfig.storage_transfer_syntaxes is the single source of
    truth for the configured accept set (listener, QR service, push)."""

    def _config(self, **overrides):
        DicomServerConfig.objects.filter(pk=1).delete()
        cfg = DicomServerConfig(pk=1, ae_title='TS_SCP')
        for key, value in overrides.items():
            setattr(cfg, key, value)
        cfg.save()
        return cfg

    def test_default_flags(self):
        cfg = self._config()
        ts = cfg.storage_transfer_syntaxes()
        self.assertEqual(ts[:2], [ImplicitVRLittleEndian, ExplicitVRLittleEndian],
                         'implicit + explicit little-endian are on by default')
        # lossless JPEG flag on by default: standard 4.70 before legacy 4.57
        self.assertIn(JPEG_LOSSLESS_STANDARD_470, ts)
        self.assertIn(JPEG_LOSSLESS_LEGACY_457, ts)
        self.assertLess(ts.index(JPEG_LOSSLESS_STANDARD_470),
                        ts.index(JPEG_LOSSLESS_LEGACY_457))
        self.assertNotIn(ExplicitVRBigEndian, ts)
        self.assertNotIn(JPEG2000_LOSSLESS, ts)

    def test_optional_flags(self):
        cfg = self._config(
            support_explicit_vr_big_endian=True,
            support_jpeg2000_lossless=True,
            support_rle_lossless=True,
            support_jpeg_baseline=False,
            support_jpeg_lossless=False,
        )
        ts = cfg.storage_transfer_syntaxes()
        self.assertIn(ExplicitVRBigEndian, ts)
        self.assertIn(JPEG2000_LOSSLESS, ts)
        self.assertIn(RLE_LOSSLESS, ts)
        self.assertNotIn(JPEGBASELINE, ts)
        self.assertNotIn(JPEG_LOSSLESS_STANDARD_470, ts)
        self.assertNotIn(JPEG_LOSSLESS_LEGACY_457, ts)

    def test_used_by_listener_ae(self):
        cfg = self._config()
        svc = _make_service()
        svc.config = cfg
        svc.ae = AE(ae_title='TEST_SCP')
        svc._configure_sop_classes()
        svc._configure_transfer_syntaxes()
        ts = _context_for(svc, CTImageStorage).transfer_syntax
        self.assertEqual(ts, cfg.storage_transfer_syntaxes(),
                         'the listener must accept exactly the configured set')


class PushContextNarrowingTest(TestCase):
    """Outbound C-STORE push offers only the configured transfer syntaxes
    (outbound-TS narrowing) on top of the SOP-class narrowing (F12)."""

    def setUp(self):
        DicomServerConfig.objects.filter(pk=1).delete()
        self.temp_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.temp_dir, ignore_errors=True)
        # cstore_push_service validates paths against the configured
        # storage root (validate_stored_path) — point it at the temp dir.
        from dicom_handler.models import SystemConfiguration
        SystemConfiguration.objects.create(folder_configuration=self.temp_dir)

    def _write_ct(self, sop_uid='1.2.3.9'):
        ds = Dataset()
        ds.SOPClassUID = CTImageStorage
        ds.SOPInstanceUID = sop_uid
        ds.StudyInstanceUID = '1.2.3'
        ds.SeriesInstanceUID = '1.2.3.1'
        fm = FileMetaDataset()
        fm.MediaStorageSOPClassUID = CTImageStorage
        fm.MediaStorageSOPInstanceUID = sop_uid
        fm.TransferSyntaxUID = ExplicitVRLittleEndian
        ds.file_meta = fm
        path = os.path.join(self.temp_dir, f'{sop_uid}.dcm')
        ds.save_as(path, write_like_original=False)
        return path

    def test_push_contexts_use_configured_ts(self):
        from dicom_server.cstore_push_service import _required_storage_contexts
        DicomServerConfig.objects.create(pk=1, ae_title='TS_SCP')
        path = self._write_ct()
        contexts = _required_storage_contexts([path])
        self.assertEqual(len(contexts), 1, 'only the CT class of the selection')
        cx = contexts[0]
        self.assertEqual(str(cx.abstract_syntax), str(CTImageStorage))
        ts = [str(t) for t in cx.transfer_syntax]
        # configured defaults: implicit + explicit + lossless JPEGs — but
        # NOT pynetdicom's default deflated / big-endian offer
        self.assertIn('1.2.840.10008.1.2', ts)
        self.assertIn('1.2.840.10008.1.2.1', ts)
        self.assertNotIn('1.2.840.10008.1.2.1.99', ts, 'deflated never accepted')
        self.assertNotIn('1.2.840.10008.1.2.2', ts, 'big-endian off by default')

    def test_push_contexts_fallback_without_config(self):
        from dicom_server.cstore_push_service import _required_storage_contexts
        # No DicomServerConfig row: keep pynetdicom's per-context defaults.
        path = self._write_ct()
        contexts = _required_storage_contexts([path])
        self.assertEqual(len(contexts), 1)
        ts = [str(t) for t in contexts[0].transfer_syntax]
        self.assertIn('1.2.840.10008.1.2.2', ts,
                      'fallback must keep the full default list')

    def test_push_contexts_malformed_selection_unchanged(self):
        from dicom_server.cstore_push_service import _required_storage_contexts
        DicomServerConfig.objects.create(pk=1, ae_title='TS_SCP')
        contexts = _required_storage_contexts(['/nonexistent/file.dcm'])
        self.assertEqual(len(contexts), len(StoragePresentationContexts),
                         'no readable files -> full default list (pre-F12 behaviour)')


class RequireCalledAetTest(TestCase):
    """Decision item (Appendix A P4): strict PS3.8 §9.1 called-AE checking
    is a DicomServerConfig flag, default off (lenient — senders with a
    stale/blank called AE keep working; the C-STORE-level calling-AE
    validation still gates the data plane)."""

    def setUp(self):
        DicomServerConfig.objects.filter(pk=1).delete()
        from dicom_handler.models import SystemConfiguration
        SystemConfiguration.objects.get_or_create(
            pk=1, defaults={'folder_configuration': tempfile.mkdtemp()})

    def _initialize_ae(self, **overrides):
        DicomServerConfig.objects.create(pk=1, ae_title='DRAW_SCP', **overrides)
        svc = DicomSCPService()
        self.assertTrue(svc.initialize())
        return svc.ae

    def test_default_off(self):
        ae = self._initialize_ae()
        self.assertFalse(ae.require_called_aet,
                         'default must keep the documented lenient behavior')

    def test_flag_wired_to_ae(self):
        ae = self._initialize_ae(require_called_aet=True)
        self.assertTrue(ae.require_called_aet)

    def test_strict_rejects_wrong_called_ae(self):
        """With the flag on, a peer associating with a different called AE
        title is rejected at ACSE level (pynetdicom reason 0x07); with the
        right called AE the association is established."""
        self._initialize_ae(require_called_aet=True)
        # Build a bare server on a second port with the same behavior,
        # driving pynetdicom directly (the service's own listener binds the
        # configured port).
        ae = AE('DRAW_SCP')
        ae.require_called_aet = True
        for cx in StoragePresentationContexts:
            ae.add_supported_context(cx.abstract_syntax)
        server = ae.start_server(('127.0.0.1', 0), block=False,
                                 evt_handlers=[(evt.EVT_C_ECHO, lambda e: 0x0000)])
        port = server.server_address[1]
        try:
            client = AE('SCANNER')
            client.add_requested_context(CTImageStorage)
            wrong = client.associate('127.0.0.1', port, ae_title='WRONG_AE')
            self.assertFalse(wrong.is_established,
                             'wrong called AE must be rejected when strict')
            right = client.associate('127.0.0.1', port, ae_title='DRAW_SCP')
            self.assertTrue(right.is_established,
                            'matching called AE must still associate')
            right.release()
        finally:
            server.shutdown()
