"""
Tests for the job-history retention beat task (plan §4.13).
"""

import os
import uuid
from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone

from dicom_server.models import (
    DicomConnectionTest,
    DicomPushJob,
    DicomQuery,
    DicomQueryResult,
    DicomRetrieveJob,
    RemoteDicomNode,
)
from dicom_server.tasks import cleanup_expired_job_rows


def _node():
    return RemoteDicomNode.objects.create(
        name='Retention Node', host='10.0.0.1', port=104,
        allow_incoming=True, incoming_ae_title='RET_IN',
        outgoing_ae_title='RET_OUT', is_active=True,
    )


def _days_ago(n):
    return timezone.now() - timedelta(days=n)


class JobRetentionTaskTestCase(TestCase):
    def setUp(self):
        self.node = _node()

    def test_deletes_old_terminal_rows_only(self):
        # Old terminal query (cascades to results) + retrieve job.
        old_query = DicomQuery.objects.create(
            query_id=uuid.uuid4(), remote_node=self.node, query_level='STUDY',
            query_parameters={}, status='completed', results_count=1,
        )
        DicomQueryResult.objects.create(
            query=old_query, result_data={'x': 1},
            study_instance_uid='1.2.3',
        )
        old_retrieve = DicomRetrieveJob.objects.create(
            job_id=uuid.uuid4(), remote_node=self.node, retrieve_method='C-MOVE',
            retrieve_level='STUDY', study_instance_uid='1.2.3', status='completed',
        )
        old_push = DicomPushJob.objects.create(
            remote_node=self.node, series_uids=['1.2'], status='partial',
        )
        old_test = DicomConnectionTest.objects.create(node=self.node, status='success')

        # Age them past the retention window (30-day window).
        ts = _days_ago(40)
        DicomQuery.objects.filter(pk=old_query.pk).update(
            completed_at=ts, initiated_at=ts)
        DicomRetrieveJob.objects.filter(pk=old_retrieve.pk).update(
            completed_at=ts, initiated_at=ts)
        DicomPushJob.objects.filter(pk=old_push.pk).update(
            completed_at=ts, initiated_at=ts)
        DicomConnectionTest.objects.filter(pk=old_test.pk).update(
            checked_at=ts, created_at=ts)

        with patch.dict(os.environ, {'DICOM_JOB_RETENTION_DAYS': '30'}):
            cleanup_expired_job_rows()

        self.assertFalse(DicomQuery.objects.filter(pk=old_query.pk).exists())
        # Cascading delete removed the result row too.
        self.assertFalse(
            DicomQueryResult.objects.filter(query_id=old_query.pk).exists()
        )
        self.assertFalse(DicomRetrieveJob.objects.filter(pk=old_retrieve.pk).exists())
        self.assertFalse(DicomPushJob.objects.filter(pk=old_push.pk).exists())
        self.assertFalse(DicomConnectionTest.objects.filter(pk=old_test.pk).exists())

    def test_keeps_recent_terminal_rows(self):
        q = DicomQuery.objects.create(
            query_id=uuid.uuid4(), remote_node=self.node, query_level='STUDY',
            query_parameters={}, status='completed',
        )
        DicomQuery.objects.filter(pk=q.pk).update(
            completed_at=_days_ago(1), initiated_at=_days_ago(1))

        with patch.dict(os.environ, {'DICOM_JOB_RETENTION_DAYS': '30'}):
            cleanup_expired_job_rows()

        self.assertTrue(DicomQuery.objects.filter(pk=q.pk).exists())

    def test_never_touches_pending_or_in_progress(self):
        q = DicomQuery.objects.create(
            query_id=uuid.uuid4(), remote_node=self.node, query_level='STUDY',
            query_parameters={}, status='in_progress',
        )
        job = DicomRetrieveJob.objects.create(
            job_id=uuid.uuid4(), remote_node=self.node, retrieve_method='C-MOVE',
            retrieve_level='STUDY', study_instance_uid='1.2.3', status='pending',
        )
        # Even with ancient timestamps, non-terminal rows survive.
        ts = _days_ago(40)
        DicomQuery.objects.filter(pk=q.pk).update(completed_at=ts, initiated_at=ts)
        DicomRetrieveJob.objects.filter(pk=job.pk).update(
            completed_at=ts, initiated_at=ts)

        with patch.dict(os.environ, {'DICOM_JOB_RETENTION_DAYS': '30'}):
            cleanup_expired_job_rows()

        self.assertTrue(DicomQuery.objects.filter(pk=q.pk).exists())
        self.assertTrue(DicomRetrieveJob.objects.filter(pk=job.pk).exists())

    def test_invalid_retention_env_falls_back_to_90(self):
        q = DicomQuery.objects.create(
            query_id=uuid.uuid4(), remote_node=self.node, query_level='STUDY',
            query_parameters={}, status='completed',
        )
        DicomQuery.objects.filter(pk=q.pk).update(
            completed_at=_days_ago(100), initiated_at=_days_ago(100))

        with patch.dict(os.environ, {'DICOM_JOB_RETENTION_DAYS': 'not-a-number'}):
            cleanup_expired_job_rows()

        # 100-day-old row exceeds the default 90-day fallback -> deleted.
        self.assertFalse(DicomQuery.objects.filter(pk=q.pk).exists())
