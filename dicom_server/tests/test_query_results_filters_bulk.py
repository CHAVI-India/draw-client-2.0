"""
Query-results page: search/filter + bulk (multi-select) retrieve.

Covers the `query_results` filters (q / modality / date range, pagination
param preservation), the `retrieve_bulk` API (one job per selected result,
skips and validation), and the poller hook that marks a query result as
retrieved once its job completes.
"""

import uuid

from django.test import TestCase, Client
from django.contrib.auth import get_user_model
from django.urls import reverse
from unittest.mock import patch

from dicom_server.models import (
    DicomQuery,
    DicomQueryResult,
    DicomRetrieveJob,
    RemoteDicomNode,
)
from dicom_server import dicom_service

User = get_user_model()


def _make_node(name='Filter Node', **kwargs):
    defaults = dict(
        host='10.1.1.1',
        port=104,
        allow_incoming=True,
        incoming_ae_title='FILTER_IN',
        outgoing_ae_title='FILTER_OUT',
        supports_c_find=True,
        supports_c_move=True,
        supports_c_get=False,
        is_active=True,
    )
    defaults.update(kwargs)
    return RemoteDicomNode.objects.create(name=name, **defaults)


def _make_query(node, user, qid=None):
    return DicomQuery.objects.create(
        query_id=qid or uuid.uuid4(),
        remote_node=node,
        initiated_by=user,
        query_level='STUDY',
        status='completed',
        results_count=0,
    )


def _make_result(query, **fields):
    defaults = dict(
        patient_id='P1',
        patient_name='SMITH^JANE',
        study_instance_uid='1.2.3.study',
        series_instance_uid='1.2.3.series',
        modality='CT',
    )
    defaults.update(fields)
    return DicomQueryResult.objects.create(query=query, result_data={}, **defaults)


class QueryResultsFilterTestCase(TestCase):
    def setUp(self):
        self.client = Client()
        self.user = User.objects.create_user(username='filteruser', password='x')
        self.client.login(username='filteruser', password='x')
        self.node = _make_node()
        self.query = _make_query(self.node, self.user, qid='11111111-1111-1111-1111-111111111111')
        self.r_smith = _make_result(self.query, modality='CT', patient_id='P001')
        self.r_jones = _make_result(self.query, patient_id='P002',
                                    patient_name='JONES^BOB', modality='MR')
        self.r_ct2 = _make_result(self.query, patient_id='P003',
                                  patient_name='LEE^AMY', modality='CT')

    def url(self, **params):
        base = reverse('dicom_server:query_results',
                       kwargs={'query_id': self.query.query_id})
        if params:
            from urllib.parse import urlencode
            return f"{base}?{urlencode(params)}"
        return base

    def _names(self, response):
        return response.context['filters'] if 'filters' in response.context else {}, \
            [r.patient_name for r in response.context['results']]

    def test_no_filter_returns_all(self):
        resp = self.client.get(self.url())
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(list(resp.context['results'])), 3)

    def test_text_search_matches_patient_name(self):
        resp = self.client.get(self.url(q='JONES'))
        names = [r.patient_name for r in resp.context['results']]
        self.assertEqual(names, ['JONES^BOB'])

    def test_text_search_matches_modality(self):
        resp = self.client.get(self.url(q='MR'))
        names = [r.patient_name for r in resp.context['results']]
        self.assertEqual(names, ['JONES^BOB'])

    def test_modality_filter(self):
        resp = self.client.get(self.url(modality='CT'))
        names = [r.patient_name for r in resp.context['results']]
        self.assertEqual(sorted(names), ['LEE^AMY', 'SMITH^JANE'])

    def test_modality_choices_offered(self):
        resp = self.client.get(self.url())
        self.assertEqual(sorted(resp.context['modality_choices']), ['CT', 'MR'])

    def test_date_range_filter(self):
        from django.utils import timezone
        _make_result(self.query, patient_id='P004', patient_name='NEW^ONE',
                     study_date=None)
        DicomQueryResult.objects.filter(pk=self.r_smith.pk).update(
            study_date=timezone.now().date())
        resp = self.client.get(self.url(date_from=timezone.now().date().isoformat(),
                                       date_to=timezone.now().date().isoformat()))
        names = [r.patient_name for r in resp.context['results']]
        self.assertEqual(names, ['SMITH^JANE'])

    def test_pagination_links_preserve_filters(self):
        resp = self.client.get(self.url(q='JONES', modality='MR'))
        self.assertEqual(resp.context['preserve_query'], 'q=JONES&modality=MR')


class BulkRetrieveApiTestCase(TestCase):
    def setUp(self):
        self.client = Client()
        self.user = User.objects.create_user(username='bulkuser', password='x')
        self.client.login(username='bulkuser', password='x')
        self.node = _make_node()
        self.query = _make_query(self.node, self.user,
                                 qid='22222222-2222-2222-2222-222222222222')
        self.r1 = _make_result(self.query, study_instance_uid='1.1.1')
        self.r2 = _make_result(self.query, study_instance_uid='2.2.2')

    def url(self):
        return reverse('dicom_server:retrieve_bulk')

    def post(self, payload):
        import json
        return self.client.post(self.url(), data=json.dumps(payload),
                                content_type='application/json')

    def test_queues_one_job_per_result(self):
        resp = self.post({'query_id': str(self.query.query_id), 'level': 'study',
                          'result_ids': [self.r1.pk, self.r2.pk]})
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data['success'])
        self.assertEqual(data['queued'], 2)
        self.assertEqual(len(data['job_ids']), 2)
        self.assertEqual(DicomRetrieveJob.objects.count(), 2)
        for job in DicomRetrieveJob.objects.all():
            self.assertEqual(job.status, 'pending')
            self.assertEqual(job.retrieve_method, 'C-MOVE')
            self.assertEqual(job.retrieve_level, 'STUDY')
            self.assertIsNotNone(job.query_result_id)

    def test_series_level_uses_series_uid(self):
        resp = self.post({'query_id': str(self.query.query_id), 'level': 'series',
                          'result_ids': [self.r1.pk]})
        job = DicomRetrieveJob.objects.get()
        self.assertEqual(job.retrieve_level, 'SERIES')
        self.assertEqual(job.series_instance_uid, self.r1.series_instance_uid)

    def test_series_level_skips_results_without_series_uid(self):
        _make_result(self.query, study_instance_uid='3.3.3',
                     series_instance_uid='')
        no_series = DicomQueryResult.objects.get(study_instance_uid='3.3.3')
        resp = self.post({'query_id': str(self.query.query_id), 'level': 'series',
                          'result_ids': [self.r1.pk, no_series.pk]})
        data = resp.json()
        self.assertEqual(data['queued'], 1)
        self.assertEqual(data['skipped'], 1)

    def test_skips_results_with_an_open_job(self):
        DicomRetrieveJob.objects.create(
            job_id=uuid.uuid4(), remote_node=self.node, retrieve_method='C-MOVE',
            retrieve_level='STUDY', study_instance_uid='1.1.1',
            query_result=self.r1, initiated_by=self.user, status='pending')
        resp = self.post({'query_id': str(self.query.query_id), 'level': 'study',
                          'result_ids': [self.r1.pk, self.r2.pk]})
        data = resp.json()
        self.assertEqual(data['queued'], 1)
        self.assertEqual(data['skipped'], 1)

    def test_rejects_invalid_level(self):
        resp = self.post({'query_id': str(self.query.query_id), 'level': 'patient',
                          'result_ids': [self.r1.pk]})
        self.assertEqual(resp.status_code, 400)

    def test_rejects_empty_selection(self):
        resp = self.post({'query_id': str(self.query.query_id), 'level': 'study',
                          'result_ids': []})
        self.assertEqual(resp.status_code, 400)

    def test_ignores_ids_from_other_queries(self):
        other_node = _make_node(name='Other', incoming_ae_title='OTHER_IN',
                                outgoing_ae_title='OTHER_OUT')
        other_query = _make_query(other_node, self.user,
                                  qid='33333333-3333-3333-3333-333333333333')
        other_result = _make_result(other_query)
        resp = self.post({'query_id': str(self.query.query_id), 'level': 'study',
                          'result_ids': [other_result.pk]})
        data = resp.json()
        self.assertTrue(data['success'])
        self.assertEqual(data['queued'], 0)  # foreign id matches nothing in this query
        self.assertEqual(DicomRetrieveJob.objects.count(), 0)


class RetrieveMarksResultTestCase(TestCase):
    """The poller must flip query_result.retrieved on terminal success —
    the results-page badge and the bulk dedup rely on it (it was never
    set before)."""

    def setUp(self):
        self.user = User.objects.create_user(username='hookuser', password='x')
        self.node = _make_node()
        self.query = _make_query(self.node, self.user,
                                 qid='44444444-4444-4444-4444-444444444444')
        self.result = _make_result(self.query)

    def _make_job(self):
        return DicomRetrieveJob.objects.create(
            job_id=uuid.uuid4(), remote_node=self.node, retrieve_method='C-MOVE',
            retrieve_level='STUDY', study_instance_uid='1.2.3.study',
            query_result=self.result, initiated_by=self.user, status='pending')

    @patch('dicom_server.dicom_service.DicomQueryRetrieveService')
    def test_completed_job_marks_result_retrieved(self, MockService):
        def fake_move(**kwargs):
            job = kwargs['job']
            job.completed_instances = 3
            job.total_instances = 3  # mark_completed() derives status from these
            job.mark_completed()
        MockService.return_value.retrieve_move.side_effect = fake_move
        job = self._make_job()
        dicom_service._run_retrieve(job, 'test-worker')
        self.result.refresh_from_db()
        self.assertTrue(self.result.retrieved)
        self.assertIsNotNone(self.result.retrieved_at)

    @patch('dicom_server.dicom_service.DicomQueryRetrieveService')
    def test_failed_job_does_not_mark_result_retrieved(self, MockService):
        def fake_move(**kwargs):
            kwargs['job'].mark_failed('test failure')
        MockService.return_value.retrieve_move.side_effect = fake_move
        job = self._make_job()
        dicom_service._run_retrieve(job, 'test-worker')
        self.result.refresh_from_db()
        self.assertFalse(self.result.retrieved)
