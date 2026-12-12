"""
C-STORE diagnostics (F16) and series-trigger dedup (F18) tests.

- F16: failure C-STORE responses carry an Error Comment (0000,0902) — and an
  Offending Element for the SOP-class-mismatch case — so a peer's log explains
  *why* an instance was refused, not just the status code.
- F18: _trigger_task2_for_series claims the series atomically
  (series_files_fully_read False -> True) so a double finalization (series
  split across associations) cannot fire the Task2->Task3->Task4 chain twice.
"""

from unittest import mock

import tempfile

from django.test import SimpleTestCase, TestCase

from pynetdicom import AE
from pynetdicom.sop_class import CTImageStorage
from pydicom import Dataset, FileMetaDataset, dcmread
from pydicom.uid import ImplicitVRLittleEndian

from dicom_server.handlers import c_store_handler
from dicom_server.handlers.c_store_handler import (
    _status_with_error,
    _trigger_task2_for_series,
)
from dicom_server.models import DicomServerConfig
from dicom_server.tests.test_handler_conformance import _make_ct_file
from dicom_handler.models import (
    DICOMSeries,
    DICOMStudy,
    Patient,
    ProcessingStatus,
    SystemConfiguration,
)


class StatusWithErrorHelperTest(SimpleTestCase):
    """F16: the status-Dataset helper."""

    def test_basic(self):
        ds = _status_with_error(0xA701, "Storage failure (I/O)")
        self.assertEqual(int(ds.Status), 0xA701)
        self.assertEqual(ds.ErrorComment, "Storage failure (I/O)")
        self.assertNotIn("OffendingElement", ds)

    def test_offending_element(self):
        ds = _status_with_error(0xA900, "Data Set does not match SOP Class",
                                offending_element=(0x0008, 0x0016))
        self.assertEqual(int(ds.Status), 0xA900)
        self.assertEqual(int(ds.OffendingElement), 0x00080016)

    def test_comment_truncated_to_lo(self):
        ds = _status_with_error(0xC000, "x" * 500)
        self.assertEqual(len(ds.ErrorComment), 64)


class CStoreErrorCommentOnWireTest(TestCase):
    """F16 end-to-end: a peer C-STOREing to a handler that returns the error
    Dataset receives the Error Comment in the C-STORE response."""

    def test_peer_receives_error_comment(self):
        from pynetdicom import evt
        from dicom_server.handlers.c_store_handler import _status_with_error

        def _store(event):
            # Simulate the SOP-class-mismatch failure path.
            return _status_with_error(
                0xA900,
                "Data Set does not match SOP Class",
                offending_element=(0x0008, 0x0016),
            )

        server_ae = AE('ERR_SCP')
        server_ae.add_supported_context(CTImageStorage)
        server = server_ae.start_server(
            ('127.0.0.1', 0), block=False,
            evt_handlers=[(evt.EVT_C_STORE, _store)],
        )
        addr = server.server_address

        ds = Dataset()
        ds.SOPClassUID = CTImageStorage
        ds.SOPInstanceUID = '1.2.840.10008.5.1.4.1.1.7.1'
        fm = FileMetaDataset()
        fm.MediaStorageSOPClassUID = CTImageStorage
        fm.MediaStorageSOPInstanceUID = ds.SOPInstanceUID
        fm.TransferSyntaxUID = ImplicitVRLittleEndian
        ds.file_meta = fm

        try:
            client = AE('ERR_CLIENT')
            client.add_requested_context(CTImageStorage)
            assoc = client.associate(addr[0], addr[1], ae_title='ERR_SCP')
            self.assertTrue(assoc.is_established)
            rsp = assoc.send_c_store(ds)
            self.assertEqual(int(rsp.Status), 0xA900)
            self.assertEqual(rsp.ErrorComment, "Data Set does not match SOP Class")
            self.assertEqual(int(rsp.OffendingElement), 0x00080016)
            if assoc.is_established:
                assoc.release()
        finally:
            server.shutdown()


def _make_series(series_uid='1.2.3.4.5.6', fully_read=False,
                 status=ProcessingStatus.UNPROCESSED):
    patient = Patient.objects.create(patient_id=f'PAT-{series_uid[-2:]}')
    study = DICOMStudy.objects.create(patient=patient,
                                      study_instance_uid='1.2.3.4.5')
    return DICOMSeries.objects.create(
        study=study,
        series_instance_uid=series_uid,
        series_root_path='/tmp/series',
        instance_count=1,
        series_files_fully_read=fully_read,
        series_processsing_status=status,
    )


class SeriesTriggerDedupTest(TestCase):
    """F18: the processing chain fires at most once per series."""

    def _patch_chain(self):
        """Patch celery.chain so no real broker task is queued."""
        patcher = mock.patch('celery.chain')
        chain_mock = patcher.start()
        apply_result = mock.Mock(id='fake-chain-id')
        chain_mock.return_value.apply_async.return_value = apply_result
        return patcher, chain_mock

    def test_first_trigger_fires_chain(self):
        series = _make_series()
        patcher, chain_mock = self._patch_chain()
        try:
            result = _trigger_task2_for_series('AE1', series.series_instance_uid)
        finally:
            patcher.stop()
        self.assertEqual(result['status'], 'triggered')
        self.assertEqual(chain_mock.call_count, 1)
        series.refresh_from_db()
        self.assertTrue(series.series_files_fully_read)
        self.assertEqual(series.series_processsing_status,
                         ProcessingStatus.RULE_MATCHED)

    def test_second_trigger_is_skipped(self):
        series = _make_series()
        patcher, chain_mock = self._patch_chain()
        try:
            first = _trigger_task2_for_series('AE1', series.series_instance_uid)
            second = _trigger_task2_for_series('AE1', series.series_instance_uid)
        finally:
            patcher.stop()
        self.assertEqual(first['status'], 'triggered')
        self.assertEqual(second['status'], 'skipped_duplicate')
        self.assertEqual(second['reason'], 'already_triggered')
        self.assertEqual(chain_mock.call_count, 1,
                         "the chain must fire exactly once")

    def test_already_fully_read_series_never_fires(self):
        series = _make_series(fully_read=True,
                              status=ProcessingStatus.RULE_MATCHED)
        patcher, chain_mock = self._patch_chain()
        try:
            result = _trigger_task2_for_series('AE1', series.series_instance_uid)
        finally:
            patcher.stop()
        self.assertEqual(result['status'], 'skipped_duplicate')
        self.assertEqual(chain_mock.call_count, 0)

    def test_unknown_series_reports_error(self):
        result = _trigger_task2_for_series('AE1', '9.9.9.9')
        self.assertEqual(result['status'], 'error')
        self.assertEqual(result['reason'], 'series_not_found')


class TriggerResultShapeLoggingTest(TestCase):
    """F28 class (second site, found in the 2026-12-05 Orthanc C-MOVE log):
    _process_cstore_file_to_database logged triggered['series_uid'] on the
    series-change path, but _trigger_task2_for_series only carries
    'series_uid' in the *triggered* result — the F18 dedup guard's
    skipped_duplicate (and the error shapes) have no such key, so every
    duplicate-finalized series logged 'ERROR ... KeyError: series_uid'
    (harmless — swallowed by the try/except — but pure log noise per file)."""

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        SystemConfiguration.objects.create(folder_configuration=self.temp_dir)
        DicomServerConfig.objects.update_or_create(
            pk=1,
            defaults={'ae_title': 'TEST_SCP', 'host': '127.0.0.1',
                      'port': 11113})

    def _register(self, sop_uid, series_uid, ae='TEST_AE'):
        path = _make_ct_file(self.temp_dir, sop_uid, series_uid=series_uid)
        ds = dcmread(path)
        return c_store_handler._process_cstore_file_to_database(
            path, ds, ae_title=ae)

    def test_duplicate_trigger_result_no_keyerror(self):
        """Series change where the previous series was already triggered:
        the skip result must be logged without crashing the registration."""
        self.assertEqual(self._register('1.9.9.40', '1.2.3.9.1')['status'], 'success')

        with mock.patch.object(
            c_store_handler, '_trigger_task2_for_series',
            return_value={'status': 'skipped_duplicate', 'reason': 'already_triggered'}
        ) as m:
            r = self._register('1.9.9.41', '1.2.3.9.2')
        self.assertEqual(r['status'], 'success',
                         'a duplicate trigger must not turn into a C-STORE error')
        self.assertEqual(m.call_count, 1, 'series change must still call the trigger')

    def test_error_trigger_result_no_keyerror(self):
        with mock.patch.object(
            c_store_handler, '_trigger_task2_for_series',
            return_value={'status': 'error', 'message': 'boom'}
        ):
            r = self._register('1.9.9.42', '1.2.3.9.3')
        self.assertEqual(r['status'], 'success')
