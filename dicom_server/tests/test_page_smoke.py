"""
Page smoke test: GET every DICOM-server URL (and a few POST re-render
paths) and assert none 500s.

Catches the whole class of template bugs that compile-time parsing
misses — most notably the 2026-12-05 F15 incident where a parenthesized
{% if %} expression made remote_node_form.html raise TemplateSyntaxError
on every render. The Django test client has raise_server_exception=True
by default, so any server error fails the test with the full traceback.
"""

import uuid

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from dicom_server.models import RemoteDicomNode


class DicomPageSmokeTest(TestCase):
    """Every DICOM server page must render without a server error."""

    ALLOWED = {200, 302, 404, 405}

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.user = User.objects.create_user(
            username='smoke', password='smoke-pass')
        cls.node = RemoteDicomNode.objects.create(
            name='Smoke Node',
            host='pacs.example.com',
            port=104,
            incoming_ae_title='DRAW_SCP',
            allow_incoming=True,
            outgoing_ae_title='DRAW_SCP',
            supports_c_move=True,
            is_active=True,
        )

    def setUp(self):
        self.client.force_login(self.user)

    def get(self, name, **kwargs):
        return self.client.get(reverse(name, kwargs=kwargs))

    def assert_no_server_error(self, response, label):
        self.assertIn(
            response.status_code, self.ALLOWED,
            f'{label}: unexpected status {response.status_code}')

    # ------------------------------------------------------------------ #
    # Main SCP pages
    # ------------------------------------------------------------------ #

    def test_dashboard(self):
        self.assert_no_server_error(self.get('dicom_server:dashboard'), 'dashboard')

    def test_config(self):
        self.assert_no_server_error(self.get('dicom_server:config'), 'config')

    def test_transaction_log(self):
        self.assert_no_server_error(self.get('dicom_server:transaction_log'), 'transactions')

    def test_allowed_ae_titles_legacy_redirect(self):
        self.assert_no_server_error(
            self.get('dicom_server:allowed_ae_titles'), 'ae-titles (legacy)')

    def test_service_status_api(self):
        self.assert_no_server_error(
            self.get('dicom_server:service_status_api'), 'status api')

    # ------------------------------------------------------------------ #
    # Remote nodes
    # ------------------------------------------------------------------ #

    def test_remote_nodes_list(self):
        r = self.get('dicom_server:remote_nodes_list')
        self.assert_no_server_error(r, 'nodes list')
        self.assertContains(r, 'Smoke Node')

    def test_remote_node_add(self):
        self.assert_no_server_error(
            self.get('dicom_server:remote_node_add'), 'node add')

    def test_remote_node_edit(self):
        self.assert_no_server_error(
            self.get('dicom_server:remote_node_edit', node_id=self.node.pk),
            'node edit')

    def test_remote_node_delete_confirm(self):
        self.assert_no_server_error(
            self.get('dicom_server:remote_node_delete', node_id=self.node.pk),
            'node delete confirm')

    def test_remote_node_test(self):
        # Queues a DicomConnectionTest row (harmless in the test DB —
        # no service process polls it).
        self.assert_no_server_error(
            self.get('dicom_server:remote_node_test', node_id=self.node.pk),
            'node connection test')

    def test_node_add_post_invalid_rerenders_form(self):
        """Empty POST re-renders the form with errors — exercises the
        form template's error blocks and the F15 warning div."""
        r = self.client.post(reverse('dicom_server:remote_node_add'), {})
        self.assertEqual(r.status_code, 200)
        self.assertIn('id="cmoveReverseWarning"', r.content.decode())

    # ------------------------------------------------------------------ #
    # Query / retrieve
    # ------------------------------------------------------------------ #

    def test_query_interface(self):
        self.assert_no_server_error(
            self.get('dicom_server:query_interface'), 'query interface')

    def test_query_history(self):
        self.assert_no_server_error(
            self.get('dicom_server:query_history'), 'query history')

    def test_query_results_missing_query(self):
        self.assert_no_server_error(
            self.get('dicom_server:query_results',
                     query_id=uuid.uuid4()), 'query results (missing)')

    def test_query_status_missing_query(self):
        self.assert_no_server_error(
            self.get('dicom_server:query_status',
                     query_id=uuid.uuid4()), 'query status (missing)')

    def test_query_results_failed_state(self):
        """A failed query must render its error message, not a misleading
        'Found 0 results' header with a green badge."""
        from dicom_server.models import DicomQuery
        row = DicomQuery.objects.create(
            query_id=uuid.uuid4(),
            remote_node=self.node,
            query_level='STUDY',
            query_parameters={'PatientID': '*'},
            status='failed',
            error_message='C-FIND aborted: the peer closed the association '
                          'or sent an invalid response (0 result(s) '
                          'received before the abort)',
        )
        r = self.get('dicom_server:query_results', query_id=row.query_id)
        self.assertEqual(r.status_code, 200)
        content = r.content.decode()
        self.assertIn('Query to Smoke Node failed', content)
        self.assertIn('C-FIND aborted', content)
        self.assertIn('Query failed', content)
        # the failed badge must not be the green one
        self.assertIn('bg-red-100 text-red-800', content)
        self.assertNotIn('Found 0 results from', content)
        # regression (2026-12-05): the old `{{ query.query_id|json_script }}`
        # emitted a nested <script type="application/json"> element inside the
        # page's <script> block; its </script> terminated the outer script
        # early and the rest of the JS rendered as visible page text.
        self.assertNotIn('<script type="application/json"', content)
        self.assertIn('const queryId = "', content)
        self.assertEqual(content.count('<script'), content.count('</script>'))

    def test_retrieve_jobs(self):
        self.assert_no_server_error(
            self.get('dicom_server:retrieve_jobs'), 'retrieve jobs')

    def test_retrieve_job_status_missing(self):
        self.assert_no_server_error(
            self.get('dicom_server:retrieve_job_status',
                     job_id=uuid.uuid4()), 'retrieve job status (missing)')

    # ------------------------------------------------------------------ #
    # C-STORE push
    # ------------------------------------------------------------------ #

    def test_cstore_push_interface(self):
        self.assert_no_server_error(
            self.get('dicom_server:cstore_push_interface',
                     node_id=self.node.pk), 'push interface')

    def test_cstore_push_interface_post_invalid(self):
        """Empty POST re-renders the push interface (series list + form)."""
        r = self.client.post(
            reverse('dicom_server:cstore_push_interface',
                    kwargs={'node_id': self.node.pk}), {})
        self.assert_no_server_error(r, 'push interface (post)')

    def test_cstore_push_job_status_missing(self):
        self.assert_no_server_error(
            self.get('dicom_server:push_job_status',
                     job_id=uuid.uuid4()), 'push job status (missing)')

    def test_cstore_test_connection(self):
        self.assert_no_server_error(
            self.get('dicom_server:cstore_test_connection',
                     node_id=self.node.pk), 'cstore test connection')

    def test_connection_test_status_missing(self):
        self.assert_no_server_error(
            self.get('dicom_server:connection_test_status',
                     test_id=99999), 'connection test status (missing)')
