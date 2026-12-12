"""
Tests for the DB-first study retention cleanup (tasks.cleanup_expired_studies)
and the purge_paths_from_storage helper.
"""

import os
import tempfile
from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from dicom_handler.models import (
    DICOMInstance,
    DICOMSeries,
    DICOMStudy,
    Patient,
    RTStructureFileImport,
    SystemConfiguration,
)
from dicom_server.models import DicomServerConfig
from dicom_server.storage_cleanup import purge_paths_from_storage
from dicom_server.tasks import cleanup_expired_studies
from rule_based_segmentation.models import SegmentationJob, SegmentationPipeline


def _days_ago(n):
    return timezone.now() - timedelta(days=n)


class PurgePathsTestCase(TestCase):
    """Unit tests for purge_paths_from_storage (disk-side half)."""

    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.sibling = tempfile.mkdtemp()

    def _file(self, relpath, content='x'):
        path = os.path.join(self.root, relpath)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'w') as f:
            f.write(content)
        return path

    def test_deletes_files_and_prunes_directories(self):
        f1 = self._file('a/b/1.dcm')
        f2 = self._file('a/c/2.dcm')
        kept = self._file('a/b/keep.dcm')

        stats = purge_paths_from_storage([f1, f2], self.root)

        self.assertEqual(stats['files_deleted'], 2)
        self.assertEqual(stats['errors'], 0)
        self.assertFalse(os.path.exists(f1))
        self.assertFalse(os.path.exists(f2))
        self.assertTrue(os.path.exists(kept))
        # The now-empty a/c dir is pruned; a/b (still has a file) survives.
        self.assertFalse(os.path.exists(os.path.join(self.root, 'a', 'c')))
        self.assertTrue(os.path.exists(os.path.dirname(kept)))

    def test_missing_files_tolerated(self):
        stats = purge_paths_from_storage([os.path.join(self.root, 'gone.dcm')], self.root)
        self.assertEqual(stats['missing'], 1)
        self.assertEqual(stats['errors'], 0)
        self.assertEqual(stats['files_deleted'], 0)

    def test_paths_outside_root_rejected(self):
        outside = os.path.join(self.sibling, 'victim.dcm')
        with open(outside, 'w') as f:
            f.write('x')
        # Also a tricky "inside-looking" path that escapes via ..
        sneaky = os.path.join(self.root, '..', os.path.basename(self.sibling), 'victim.dcm')

        stats = purge_paths_from_storage([outside, sneaky, self.root], self.root)

        self.assertEqual(stats['rejected'], 3)
        self.assertTrue(os.path.exists(outside))
        self.assertTrue(os.path.exists(self.root))


class CleanupExpiredStudiesTestCase(TestCase):
    """Behavioural tests for the retention task."""

    RETENTION_DAYS = 30

    def setUp(self):
        self.storage_root = tempfile.mkdtemp()
        SystemConfiguration.objects.create(
            folder_configuration=self.storage_root,
        )
        DicomServerConfig.objects.update_or_create(
            pk=1,
            defaults={
                'enable_storage_cleanup': True,
                'storage_retention_days': self.RETENTION_DAYS,
            },
        )

    def _make_study(
        self,
        days_ago,
        series_status='SENT_TO_DRAW_SERVER',
        patient=None,
        instance_count=2,
        create_files=True,
        rtstruct_files=False,
    ):
        """Create a study with one series, N instances (with files) and,
        optionally, an RTStructureFileImport with received/reidentified files."""
        if patient is None:
            patient = Patient.objects.create(
                patient_id=f'P{Patient.objects.count() + 1:04d}',
                patient_name=f'Patient {Patient.objects.count() + 1}',
            )
        suffix = int(timezone.now().timestamp() * 1000)
        study = DICOMStudy.objects.create(
            patient=patient,
            study_instance_uid=f'1.2.{suffix}.{DICOMStudy.objects.count()}',
            study_date=timezone.now().date(),
        )
        DICOMStudy.objects.filter(pk=study.pk).update(created_at=_days_ago(days_ago))

        series_dir = os.path.join(
            self.storage_root, patient.patient_id, study.study_instance_uid, 'series'
        )
        series = DICOMSeries.objects.create(
            study=study,
            series_instance_uid=f'{study.study_instance_uid}.1',
            series_root_path=series_dir,
            series_processsing_status=series_status,
        )

        paths = []
        for i in range(instance_count):
            path = None
            if create_files:
                os.makedirs(series_dir, exist_ok=True)
                path = os.path.join(series_dir, f'inst_{i}.dcm')
                with open(path, 'w') as f:
                    f.write(f'inst {i}')
            DICOMInstance.objects.create(
                series_instance_uid=series,
                sop_instance_uid=f'{study.study_instance_uid}.1.{i}',
                instance_path=path,
            )
            if path:
                paths.append(path)

        if rtstruct_files:
            os.makedirs(series_dir, exist_ok=True)
            received = os.path.join(series_dir, 'rtstruct_received.dcm')
            reidentified = os.path.join(series_dir, 'rtstruct_reidentified.dcm')
            for p in (received, reidentified):
                with open(p, 'w') as f:
                    f.write('rt')
            RTStructureFileImport.objects.create(
                deidentified_series_instance_uid=series,
                deidentified_rt_structure_file_path=received,
                reidentified_rt_structure_file_path=reidentified,
            )
            paths += [received, reidentified]

        return study, patient, series, paths

    # ------------------------------------------------------------------
    # Configuration gates
    # ------------------------------------------------------------------

    def test_cleanup_disabled_does_nothing(self):
        study, *_ = self._make_study(days_ago=60)
        DicomServerConfig.objects.filter(pk=1).update(enable_storage_cleanup=False)

        result = cleanup_expired_studies()

        self.assertIsNone(result)
        self.assertTrue(DICOMStudy.objects.filter(pk=study.pk).exists())

    def test_within_retention_window_kept(self):
        study, *_ = self._make_study(days_ago=10)

        cleanup_expired_studies()

        self.assertTrue(DICOMStudy.objects.filter(pk=study.pk).exists())
        self.assertEqual(DICOMInstance.objects.count(), 2)

    # ------------------------------------------------------------------
    # Core behaviour: DB first, then disk
    # ------------------------------------------------------------------

    def test_expired_study_removed_from_db_and_disk(self):
        study, patient, series, paths = self._make_study(days_ago=60)

        stats = cleanup_expired_studies()

        self.assertEqual(stats['studies_deleted'], 1)
        self.assertEqual(stats['files_deleted'], 2)
        self.assertEqual(stats['errors'], 0)
        self.assertFalse(DICOMStudy.objects.filter(pk=study.pk).exists())
        self.assertFalse(DICOMSeries.objects.filter(pk=series.pk).exists())
        self.assertEqual(DICOMInstance.objects.count(), 0)
        # Orphaned Patient is removed.
        self.assertFalse(Patient.objects.filter(pk=patient.pk).exists())
        # Files are gone.
        for p in paths:
            self.assertFalse(os.path.exists(p))

    def test_patient_with_other_study_survives(self):
        patient = Patient.objects.create(patient_id='PShared', patient_name='Shared')
        old_study, _, old_series, old_paths = self._make_study(
            days_ago=60, patient=patient
        )
        new_study, _, _, new_paths = self._make_study(
            days_ago=1, patient=patient
        )

        stats = cleanup_expired_studies()

        self.assertEqual(stats['studies_deleted'], 1)
        self.assertFalse(DICOMStudy.objects.filter(pk=old_study.pk).exists())
        self.assertTrue(DICOMStudy.objects.filter(pk=new_study.pk).exists())
        # Patient still referenced by the new study.
        self.assertTrue(Patient.objects.filter(pk=patient.pk).exists())
        for p in new_paths:
            self.assertTrue(os.path.exists(p))

    def test_rtstruct_rows_and_files_removed(self):
        study, *_ = self._make_study(days_ago=60, rtstruct_files=True)
        rt = RTStructureFileImport.objects.get()

        stats = cleanup_expired_studies()

        self.assertEqual(stats['studies_deleted'], 1)
        self.assertFalse(RTStructureFileImport.objects.filter(pk=rt.pk).exists())
        self.assertFalse(os.path.exists(rt.deidentified_rt_structure_file_path))
        self.assertFalse(os.path.exists(rt.reidentified_rt_structure_file_path))
        self.assertEqual(stats['errors'], 0)

    def test_missing_files_tolerated_db_still_cleaned(self):
        study, *_ = self._make_study(days_ago=60)
        for p in DICOMInstance.objects.filter(series_instance_uid__study=study).values_list('instance_path', flat=True):
            os.remove(p)

        stats = cleanup_expired_studies()

        self.assertEqual(stats['studies_deleted'], 1)
        self.assertEqual(stats['errors'], 0)
        self.assertFalse(DICOMStudy.objects.exists())

    # ------------------------------------------------------------------
    # Safety guards: active pipeline / open jobs are skipped
    # ------------------------------------------------------------------

    def test_active_series_status_skipped(self):
        study, *_ = self._make_study(
            days_ago=60, series_status='UNPROCESSED'
        )

        stats = cleanup_expired_studies()

        self.assertEqual(stats['studies_deleted'], 0)
        self.assertEqual(stats['studies_skipped'], 1)
        self.assertTrue(DICOMStudy.objects.filter(pk=study.pk).exists())
        self.assertEqual(DICOMInstance.objects.count(), 2)

    def test_open_segmentation_job_skipped(self):
        study, patient, series, _ = self._make_study(days_ago=60)
        pipeline = SegmentationPipeline.objects.create(name='P')
        SegmentationJob.objects.create(
            pipeline=pipeline, input_type='IMPORT', status='STARTED',
            dicom_series=series,
        )

        stats = cleanup_expired_studies()

        self.assertEqual(stats['studies_skipped'], 1)
        self.assertTrue(DICOMStudy.objects.filter(pk=study.pk).exists())

    def test_completed_segmentation_job_cleansed_and_kept(self):
        study, patient, series, paths = self._make_study(days_ago=60)
        pipeline = SegmentationPipeline.objects.create(name='P')
        job = SegmentationJob.objects.create(
            pipeline=pipeline, input_type='IMPORT', status='SUCCESS',
            dicom_series=series,
        )

        stats = cleanup_expired_studies()

        self.assertEqual(stats['studies_deleted'], 1)
        # The job row survives with its study/series refs nulled (SET_NULL).
        job.refresh_from_db()
        self.assertIsNone(job.dicom_series)
        for p in paths:
            self.assertFalse(os.path.exists(p))
