"""
Tests for the standalone DICOM service entry point (dicom_service.py):
the job-claim protocol (atomic claim, no double-claim), stale-claim
recovery, and the DicomPushJob / DicomConnectionTest row contracts.
"""

import uuid
from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from dicom_server.dicom_service import claim_next_pending, recover_stale_claims
from dicom_server.models import (
    DicomConnectionTest,
    DicomPushJob,
    DicomQuery,
    DicomRetrieveJob,
    RemoteDicomNode,
)


def _make_node(name='Claim Test Node', **kwargs):
    defaults = dict(
        host='10.0.0.1',
        port=104,
        allow_incoming=True,
        incoming_ae_title='CLAIM_IN',
        outgoing_ae_title='CLAIM_OUT',
        is_active=True,
    )
    defaults.update(kwargs)
    return RemoteDicomNode.objects.create(name=name, **defaults)


def _make_query(node, **kwargs):
    defaults = dict(
        query_id=uuid.uuid4(),
        remote_node=node,
        query_level='STUDY',
        query_parameters={'StudyInstanceUID': '1.2.3.4'},
        status='pending',
    )
    defaults.update(kwargs)
    return DicomQuery.objects.create(**defaults)


def _make_retrieve_job(node, **kwargs):
    defaults = dict(
        job_id=uuid.uuid4(),
        remote_node=node,
        retrieve_method='C-MOVE',
        retrieve_level='STUDY',
        study_instance_uid='1.2.3.4',
        status='pending',
    )
    defaults.update(kwargs)
    return DicomRetrieveJob.objects.create(**defaults)


def _make_push_job(node, **kwargs):
    defaults = dict(
        remote_node=node,
        series_uids=['1.2.840.10008.5.1.4.1.1.4'],
        status='pending',
    )
    defaults.update(kwargs)
    return DicomPushJob.objects.create(**defaults)


class ClaimProtocolTestCase(TestCase):
    """The poller claims pending rows atomically and exactly once."""

    def test_claim_sets_status_and_claim_fields(self):
        q = _make_query(_make_node())
        claimed = claim_next_pending(DicomQuery, 'worker-a')
        self.assertEqual(claimed.pk, q.pk)
        self.assertEqual(claimed.status, 'in_progress')
        self.assertEqual(claimed.worker_id, 'worker-a')
        self.assertIsNotNone(claimed.claimed_at)

    def test_claim_returns_none_when_nothing_pending(self):
        self.assertIsNone(claim_next_pending(DicomQuery, 'worker-a'))

    def test_claim_picks_oldest_pending_first(self):
        node = _make_node()
        first = _make_query(node)
        second = _make_query(node)
        # Ensure a strict ordering between the two rows.
        DicomQuery.objects.filter(pk=first.pk).update(
            initiated_at=timezone.now() - timedelta(minutes=5)
        )
        claimed = claim_next_pending(DicomQuery, 'worker-a')
        self.assertEqual(claimed.pk, first.pk)

    def test_claimed_row_is_not_claimed_again(self):
        node = _make_node()
        first = _make_query(node)
        self.assertEqual(claim_next_pending(DicomQuery, 'worker-a').pk, first.pk)
        # Once claimed it is no longer pending: the next claim must not
        # return the same row (this is the single-worker invariant that
        # SELECT ... FOR UPDATE SKIP LOCKED guarantees across workers).
        self.assertIsNone(claim_next_pending(DicomQuery, 'worker-b'))

    def test_claim_per_job_model_is_independent(self):
        node = _make_node()
        _make_query(node)
        job = _make_retrieve_job(node)
        push = _make_push_job(node)
        test = DicomConnectionTest.objects.create(node=node)

        self.assertEqual(claim_next_pending(DicomRetrieveJob, 'w').pk, job.pk)
        self.assertEqual(claim_next_pending(DicomPushJob, 'w').pk, push.pk)
        self.assertEqual(
            claim_next_pending(DicomConnectionTest, 'w').pk, test.pk
        )
        # The query was untouched by the other claims.
        self.assertEqual(claim_next_pending(DicomQuery, 'w').status, 'in_progress')


class StaleClaimRecoveryTestCase(TestCase):
    """Jobs whose worker went silent past the threshold are recovered."""

    def _stale_rows(self):
        import dicom_server.dicom_service as ds
        ds.STALE_SECONDS = 30  # seconds; rows below are 10 minutes old
        node = _make_node()
        query = _make_query(node, status='in_progress', claimed_at=timezone.now() - timedelta(minutes=10))
        retrieve = _make_retrieve_job(node, status='in_progress', claimed_at=timezone.now() - timedelta(minutes=10))
        push = _make_push_job(node, status='in_progress', claimed_at=timezone.now() - timedelta(minutes=10))
        # Connection tests are keyed by created_at (auto_now_add), so
        # back-date it after creation.
        test = DicomConnectionTest.objects.create(node=node, status='in_progress')
        DicomConnectionTest.objects.filter(pk=test.pk).update(
            created_at=timezone.now() - timedelta(minutes=10)
        )
        return query, retrieve, push, test

    def test_stale_reads_and_retrieves_are_requeued(self):
        query, retrieve, _, _ = self._stale_rows()
        recover_stale_claims()
        query.refresh_from_db()
        retrieve.refresh_from_db()
        self.assertEqual(query.status, 'pending')
        self.assertIsNone(query.claimed_at)
        self.assertEqual(retrieve.status, 'pending')
        self.assertIsNone(retrieve.claimed_at)

    def test_stale_push_is_failed_not_requeued(self):
        _, _, push, _ = self._stale_rows()
        recover_stale_claims()
        push.refresh_from_db()
        self.assertEqual(push.status, 'failed')
        self.assertIn('worker lost', push.error_message)

    def test_stale_connection_test_is_failed(self):
        _, _, _, test = self._stale_rows()
        recover_stale_claims()
        test.refresh_from_db()
        self.assertEqual(test.status, 'failed')
        self.assertIsNotNone(test.checked_at)

    def test_fresh_claims_are_untouched(self):
        node = _make_node()
        query = _make_query(node, status='in_progress', claimed_at=timezone.now())
        recover_stale_claims()
        query.refresh_from_db()
        self.assertEqual(query.status, 'in_progress')


class DicomPushJobContractTestCase(TestCase):
    """DicomPushJob progress/status semantics used by the push service."""

    def test_progress_and_partial_completion(self):
        node = _make_node()
        job = _make_push_job(node)
        job.mark_started(total_files=3, worker_id='worker-x')
        self.assertEqual(job.status, 'in_progress')
        self.assertEqual(job.total_files, 3)

        job.update_progress(sent=2)
        job.update_progress(failed=1)
        job.mark_completed()

        job.refresh_from_db()
        self.assertEqual(job.status, 'partial')  # one failure
        self.assertEqual(job.sent_files, 2)
        self.assertEqual(job.failed_files, 1)
        self.assertEqual(job.progress_percent, 100.0)

    def test_full_success_completes(self):
        job = _make_push_job(_make_node())
        job.mark_started(total_files=2)
        job.update_progress(sent=2)
        job.mark_completed()
        self.assertEqual(job.status, 'completed')

    def test_nothing_sent_fails(self):
        job = _make_push_job(_make_node())
        job.mark_started(total_files=1)
        job.update_progress(failed=1)
        job.mark_completed()
        self.assertEqual(job.status, 'failed')

    def test_mark_failed_records_message(self):
        job = _make_push_job(_make_node())
        job.mark_failed('no association')
        self.assertEqual(job.status, 'failed')
        self.assertEqual(job.error_message, 'no association')
        self.assertIsNotNone(job.completed_at)


class DicomConnectionTestContractTestCase(TestCase):
    """test_connection() fills a pre-created connection-test row."""

    def test_success_updates_row(self):
        from unittest.mock import patch
        from dicom_server.query_retrieve_service import get_qr_service_instance

        node = _make_node()
        row = DicomConnectionTest.objects.create(node=node)
        with patch(
            'dicom_server.query_retrieve_service.DicomQueryRetrieveService'
            '._perform_echo',
            return_value=(True, 'Connection successful'),
        ):
            success, message = get_qr_service_instance().test_connection(node, node_test=row)

        self.assertTrue(success)
        row.refresh_from_db()
        self.assertEqual(row.status, 'success')
        self.assertEqual(row.message, 'Connection successful')
        self.assertIsNotNone(row.checked_at)

    def test_failure_updates_row(self):
        from unittest.mock import patch
        from dicom_server.query_retrieve_service import get_qr_service_instance

        node = _make_node()
        row = DicomConnectionTest.objects.create(node=node)
        with patch(
            'dicom_server.query_retrieve_service.DicomQueryRetrieveService'
            '._perform_echo',
            return_value=(False, 'C-ECHO failed'),
        ):
            success, _ = get_qr_service_instance().test_connection(node, node_test=row)

        self.assertFalse(success)
        row.refresh_from_db()
        self.assertEqual(row.status, 'failed')

    def test_no_row_is_backward_compatible(self):
        from unittest.mock import patch
        from dicom_server.query_retrieve_service import get_qr_service_instance

        node = _make_node()
        with patch(
            'dicom_server.query_retrieve_service.DicomQueryRetrieveService'
            '._perform_echo',
            return_value=(True, 'Connection successful'),
        ):
            success, _ = get_qr_service_instance().test_connection(node)
        self.assertTrue(success)
