"""
Tests for the job-row web contract (commit #4 of the service-separation
plan): the web views only create *pending* job rows and return ids; the
standalone DICOM service poller does the executing. Also covers the new
status-poll endpoints and the deprecated service_control endpoint.
"""

import json
import uuid

from django.test import TestCase, Client
from django.contrib.auth import get_user_model
from django.urls import reverse

from dicom_server.models import (
    DicomConnectionTest,
    DicomPushJob,
    DicomQuery,
    DicomQueryResult,
    DicomRetrieveJob,
    RemoteDicomNode,
)

User = get_user_model()


def _make_node(name='Queued Node', **kwargs):
    defaults = dict(
        host='10.0.0.1',
        port=104,
        allow_incoming=True,
        incoming_ae_title='QUEUED_IN',
        outgoing_ae_title='QUEUED_OUT',
        supports_c_find=True,
        supports_c_move=True,
        supports_c_get=False,
        is_active=True,
    )
    defaults.update(kwargs)
    return RemoteDicomNode.objects.create(name=name, **defaults)


class QueuedWebContractTestCase(TestCase):
    """Views must only enqueue rows, never execute the network path."""

    def setUp(self):
        self.client = Client()
        self.user = User.objects.create_user(username='testuser', password='testpass123')
        self.client.login(username='testuser', password='testpass123')
        self.node = _make_node()

    # -- connection test ---------------------------------------------------

    def test_remote_node_test_enqueues_row(self):
        url = reverse('dicom_server:remote_node_test', kwargs={'node_id': self.node.pk})
        response = self.client.post(url)
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data['success'])
        self.assertEqual(data['status'], 'pending')

        row = DicomConnectionTest.objects.get(pk=data['test_id'])
        self.assertEqual(row.node_id, self.node.pk)
        self.assertEqual(row.status, 'pending')

    def test_connection_test_status_endpoint(self):
        row = DicomConnectionTest.objects.create(node=self.node)
        url = reverse('dicom_server:connection_test_status', kwargs={'test_id': row.pk})
        data = self.client.get(url).json()
        self.assertEqual(data['status'], 'pending')
        self.assertIsNone(data['checked_at'])

    # -- query -------------------------------------------------------------

    def test_query_interface_enqueues_row(self):
        url = reverse('dicom_server:query_interface')
        response = self.client.post(url, {
            'query_level': 'STUDY',
            'remote_node': self.node.pk,
        })
        # Redirect to the results page for the new query id.
        self.assertEqual(response.status_code, 302)

        query = DicomQuery.objects.get()
        self.assertEqual(query.status, 'pending')
        self.assertEqual(query.remote_node_id, self.node.pk)
        self.assertEqual(query.query_level, 'STUDY')
        self.assertEqual(query.initiated_by_id, self.user.pk)
        self.assertIn(str(query.query_id), response.url)

    def test_query_status_endpoint(self):
        query = DicomQuery.objects.create(
            query_id=uuid.uuid4(),
            remote_node=self.node,
            query_level='STUDY',
            query_parameters={},
            initiated_by=self.user,
            status='pending',
        )
        url = reverse('dicom_server:query_status', kwargs={'query_id': query.query_id})
        data = self.client.get(url).json()
        self.assertEqual(data['status'], 'pending')
        self.assertEqual(data['results_count'], 0)

    # -- retrieve ----------------------------------------------------------

    def _make_query_result(self, study_uid='1.2.3', series_uid=None):
        query = DicomQuery.objects.create(
            query_id=uuid.uuid4(),
            remote_node=self.node,
            query_level='STUDY',
            query_parameters={},
            initiated_by=self.user,
            status='completed',
        )
        return DicomQueryResult.objects.create(
            query=query,
            result_data={'StudyInstanceUID': study_uid},
            study_instance_uid=study_uid,
            series_instance_uid=series_uid or '',
        )

    def test_retrieve_study_enqueues_row(self):
        result = self._make_query_result()
        url = reverse('dicom_server:retrieve_study', kwargs={'result_id': result.pk})
        response = self.client.post(url)
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data['success'])

        job = DicomRetrieveJob.objects.get()
        self.assertEqual(job.status, 'pending')
        self.assertEqual(job.retrieve_method, 'C-MOVE')
        self.assertEqual(job.retrieve_level, 'STUDY')
        self.assertEqual(job.study_instance_uid, '1.2.3')
        self.assertEqual(job.query_result_id, result.pk)
        self.assertEqual(job.initiated_by_id, self.user.pk)
        self.assertEqual(data['job_id'], str(job.job_id))

    def test_retrieve_series_enqueues_row(self):
        result = self._make_query_result(series_uid='1.2.3.4')
        url = reverse('dicom_server:retrieve_series', kwargs={'result_id': result.pk})
        response = self.client.post(url)
        data = response.json()
        self.assertTrue(data['success'])

        job = DicomRetrieveJob.objects.get()
        self.assertEqual(job.retrieve_level, 'SERIES')
        self.assertEqual(job.series_instance_uid, '1.2.3.4')

    def test_retrieve_series_requires_series_uid(self):
        result = self._make_query_result(series_uid=None)
        url = reverse('dicom_server:retrieve_series', kwargs={'result_id': result.pk})
        response = self.client.post(url)
        self.assertEqual(response.status_code, 400)
        self.assertFalse(DicomRetrieveJob.objects.exists())

    def test_retrieve_job_status_endpoint(self):
        job = DicomRetrieveJob.objects.create(
            job_id=uuid.uuid4(),
            remote_node=self.node,
            retrieve_method='C-MOVE',
            retrieve_level='STUDY',
            study_instance_uid='1.2.3',
            initiated_by=self.user,
            status='pending',
        )
        url = reverse('dicom_server:retrieve_job_status', kwargs={'job_id': job.job_id})
        data = self.client.get(url).json()
        self.assertEqual(data['status'], 'pending')
        self.assertEqual(data['total_instances'], 0)

    # -- c-store push ------------------------------------------------------

    def test_cstore_push_send_series_enqueues_row(self):
        url = reverse('dicom_server:cstore_push_send', kwargs={'node_id': self.node.pk})
        response = self.client.post(
            url,
            data=json.dumps({'series_uids': ['1.2.840.10008.5.1.4.1.1.4']}),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data['success'])

        job = DicomPushJob.objects.get()
        self.assertEqual(job.status, 'pending')
        self.assertEqual(job.remote_node_id, self.node.pk)
        self.assertEqual(job.series_uids, ['1.2.840.10008.5.1.4.1.1.4'])
        self.assertIsNone(job.selected_file_paths)
        self.assertEqual(data['job_id'], str(job.job_id))

    def test_cstore_push_send_selective_requires_files(self):
        url = reverse('dicom_server:cstore_push_send', kwargs={'node_id': self.node.pk})
        response = self.client.post(
            url,
            data=json.dumps({'selections': [{'series_uid': '9.9.9'}]}),
            content_type='application/json',
        )
        # No files exist for that (nonexistent) series -> 400, no job row.
        self.assertEqual(response.status_code, 400)
        self.assertFalse(DicomPushJob.objects.exists())

    def test_push_job_status_endpoint(self):
        job = DicomPushJob.objects.create(
            remote_node=self.node,
            series_uids=['1.2.840.10008.5.1.4.1.1.4'],
            initiated_by=self.user,
            status='pending',
        )
        url = reverse('dicom_server:push_job_status', kwargs={'job_id': job.job_id})
        data = self.client.get(url).json()
        self.assertEqual(data['status'], 'pending')
        self.assertEqual(data['total_files'], 0)
        self.assertEqual(data['progress_percent'], 0)

    # -- deprecated service control ---------------------------------------

    def test_service_control_is_read_only_deprecated(self):
        from dicom_server.models import DicomServiceStatus

        status = DicomServiceStatus.objects.get_or_create(pk=1)[0]
        status.is_running = False
        status.save()

        url = reverse('dicom_server:service_control')
        response = self.client.post(url, {'action': 'start'})
        self.assertEqual(response.status_code, 302)  # redirect to dashboard
        # The action must NOT have started anything in-process.
        status.refresh_from_db()
        self.assertFalse(status.is_running)


class FallbackContextSelectionTestCase(TestCase):
    """F12: the push service requests only the needed storage contexts."""

    def test_required_contexts_fallback_without_files(self):
        from pynetdicom import StoragePresentationContexts
        from dicom_server.cstore_push_service import _required_storage_contexts

        # No files (none exist) -> fall back to the full storage set so a
        # malformed selection still associates.
        contexts = _required_storage_contexts(['/nonexistent/a.dcm'])
        self.assertEqual(contexts, list(StoragePresentationContexts))
