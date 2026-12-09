"""
Verify the export pipeline (Chain A task1) skips the synthetic liveness-test
study so the on-demand self-test artifact never enters the export pipeline.
"""
import os
import time
from datetime import datetime, timedelta

from django.test import TestCase
from django.utils import timezone

import pydicom

from dicom_server.liveness import LIVENESS_TEST_STUDY_UID, build_liveness_test_object
from dicom_handler.export_services.task1_read_dicom_from_storage import process_single_file


class LivenessSkipTestCase(TestCase):
    def _write_file(self, directory, study_uid):
        ds = build_liveness_test_object()
        ds.StudyInstanceUID = study_uid
        path = os.path.join(directory, ds.SOPInstanceUID)
        ds.save_as(path)
        # Backdate the mtime past the "recently modified" 10-minute window so
        # the liveness skip (not the recently-modified skip) is what fires.
        old = time.time() - 11 * 60
        os.utime(path, (old, old))
        return path

    def _call(self, path, root):
        now = timezone.now()
        ten_min_ago = now - timedelta(minutes=10)
        file_info = (
            path, root, None, now, ten_min_ago,
            False,  # study_date_filtering_enabled
            False,  # exclude_localizer_series
            False,  # exclude_secondary_capture
        )
        return process_single_file(file_info)

    def test_liveness_study_is_skipped(self):
        import tempfile
        root = tempfile.mkdtemp()
        path = self._write_file(root, LIVENESS_TEST_STUDY_UID)
        result = self._call(path, root)
        self.assertEqual(result["status"], "skipped")
        self.assertEqual(result.get("reason"), "liveness_test")

    def test_normal_study_is_not_skipped_by_liveness_rule(self):
        import tempfile
        root = tempfile.mkdtemp()
        path = self._write_file(root, "1.2.840.113619.2.55.3.999")
        result = self._call(path, root)
        # Not the liveness skip; it should proceed (or be skipped for another
        # reason) — but never with reason == 'liveness_test'.
        self.assertNotEqual(result.get("reason"), "liveness_test")
