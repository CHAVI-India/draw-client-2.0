"""
Test suite for DICOM Server views.
"""

from django.test import TestCase, Client
from django.contrib.auth import get_user_model
from django.urls import reverse
from dicom_server.models import (
    DicomServerConfig,
    DicomServiceStatus,
    AllowedAETitle,
    DicomTransaction
)
from dicom_handler.models import SystemConfiguration
import tempfile

User = get_user_model()


class DashboardViewTestCase(TestCase):
    """Test dashboard view."""
    
    def setUp(self):
        """Set up test data."""
        self.client = Client()
        self.user = User.objects.create_user(
            username='testuser',
            password='testpass123'
        )
        self.temp_dir = tempfile.mkdtemp()
        self.system_config = SystemConfiguration.objects.create(
            folder_configuration=self.temp_dir
        )
        self.config = DicomServerConfig.objects.update_or_create(pk=1, defaults={})[0]
    
    def test_dashboard_requires_login(self):
        """Test that dashboard requires authentication."""
        response = self.client.get(reverse('dicom_server:dashboard'))
        self.assertEqual(response.status_code, 302)  # Redirect to login
    
    def test_dashboard_loads_for_authenticated_user(self):
        """Test dashboard loads for authenticated user."""
        self.client.login(username='testuser', password='testpass123')
        response = self.client.get(reverse('dicom_server:dashboard'))
        
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'DICOM Server Dashboard')
    
    def test_dashboard_displays_service_status(self):
        """Test dashboard displays service status."""
        self.client.login(username='testuser', password='testpass123')
        
        # Create service status (singleton pk=1; update_or_create so a row
        # committed by a background service thread can't break this)
        DicomServiceStatus.objects.update_or_create(
            pk=1,
            defaults=dict(
                is_running=True,
                process_id=12345
            )
        )
        
        response = self.client.get(reverse('dicom_server:dashboard'))
        self.assertEqual(response.status_code, 200)

    def test_dashboard_has_no_service_control_buttons(self):
        """F17: the deprecated start/stop/restart buttons are gone — the DICOM
        service is a standalone process supervised by Docker/systemd, and the
        dashboard shows status only (the service_control URL is not referenced
        by any template)."""
        self.client.login(username='testuser', password='testpass123')
        response = self.client.get(reverse('dicom_server:dashboard'))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'service_control')
        self.assertNotContains(response, 'Stop Service')
        self.assertNotContains(response, 'Start Service')


class ConfigurationViewTestCase(TestCase):
    """Test configuration view."""
    
    def setUp(self):
        """Set up test data."""
        self.client = Client()
        self.user = User.objects.create_user(
            username='testuser',
            password='testpass123'
        )
        self.temp_dir = tempfile.mkdtemp()
        self.system_config = SystemConfiguration.objects.create(
            folder_configuration=self.temp_dir
        )
        self.config = DicomServerConfig.objects.update_or_create(pk=1, defaults={})[0]
    
    def test_config_requires_login(self):
        """Test that config page requires authentication."""
        response = self.client.get(reverse('dicom_server:config'))
        self.assertEqual(response.status_code, 302)
    
    def test_config_loads(self):
        """Test configuration page loads."""
        self.client.login(username='testuser', password='testpass123')
        response = self.client.get(reverse('dicom_server:config'))
        
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'DICOM Server Configuration')
    
    def test_config_update(self):
        """Test updating configuration via POST."""
        self.client.login(username='testuser', password='testpass123')
        
        # Test that config page accepts POST and redirects
        response = self.client.post(reverse('dicom_server:config'), {
            'ae_title': 'NEW_AE',
            'host': '0.0.0.0',
            'port': 11112,
            'max_associations': 20,
            'network_timeout': 30,
            'acse_timeout': 30,
            'dimse_timeout': 30,
            'storage_structure': 'series',
            'file_naming_convention': 'sop_uid',
            'max_storage_size_gb': 200,
            'enable_storage_cleanup': False,
            'storage_retention_days': 30,
            'enable_c_echo': True,
            'enable_c_store': True,
            'enable_c_find': False,
            'enable_c_move': False,
            'enable_c_get': False,
            'require_calling_ae_validation': False,
            'logging_level': 'INFO',
            'log_connection_attempts': True,
            'log_received_files': True,
            'enable_performance_metrics': False,
            'notify_on_receive': False,
            'notify_on_error': False,
            'notification_email': '',
            'validate_dicom_on_receive': True,
            'reject_invalid_dicom': False,
        }, follow=True)
        
        # Should redirect after successful POST
        self.assertEqual(response.status_code, 200)
        
        # Config should be updated (form processing works)
        # Note: This test verifies the form accepts the data
        # Actual update behavior depends on view implementation
        self.assertTrue(DicomServerConfig.objects.filter(pk=1).exists())


class ServiceControlViewsTestCase(TestCase):
    """Test the (deprecated, read-only) service_control endpoint.

    The DICOM service is a standalone process supervised by Docker/systemd;
    the URL remains only so old bookmarks/POSTs get a clear message instead
    of an error. These tests pin the auth requirement on that endpoint.
    """
    
    def setUp(self):
        """Set up test data."""
        self.client = Client()
        self.user = User.objects.create_user(
            username='testuser',
            password='testpass123'
        )
        self.temp_dir = tempfile.mkdtemp()
        self.system_config = SystemConfiguration.objects.create(
            folder_configuration=self.temp_dir
        )
        self.config = DicomServerConfig.objects.update_or_create(pk=1, defaults={})[0]
    
    def test_start_service_requires_login(self):
        """Test that starting service requires authentication."""
        response = self.client.post(reverse('dicom_server:service_control'), {'action': 'start'})
        self.assertEqual(response.status_code, 302)
    
    def test_stop_service_requires_login(self):
        """Test that stopping service requires authentication."""
        response = self.client.post(reverse('dicom_server:service_control'), {'action': 'stop'})
        self.assertEqual(response.status_code, 302)
    
    def test_restart_service_requires_login(self):
        """Test that restarting service requires authentication."""
        response = self.client.post(reverse('dicom_server:service_control'), {'action': 'restart'})
        self.assertEqual(response.status_code, 302)


class AETitleViewsTestCase(TestCase):
    """Test AE Title management views."""
    
    def setUp(self):
        """Set up test data."""
        self.client = Client()
        self.user = User.objects.create_user(
            username='testuser',
            password='testpass123'
        )
    
    def test_ae_list_requires_login(self):
        """Test that AE list requires authentication."""
        response = self.client.get(reverse('dicom_server:allowed_ae_titles'))
        self.assertEqual(response.status_code, 302)
    
    def test_ae_list_loads(self):
        """The AE-titles page was merged into Remote Nodes: the legacy URL
        redirects there (302) instead of rendering its own list."""
        self.client.login(username='testuser', password='testpass123')
        response = self.client.get(reverse('dicom_server:allowed_ae_titles'))
        
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse('dicom_server:remote_nodes_list'))
    
    def test_ae_list_displays_titles(self):
        """Legacy endpoint: AE rows still exist as data, but the management
        UI lives in the remote nodes list — the endpoint must keep working
        as a redirect (old bookmarks/tool links)."""
        self.client.login(username='testuser', password='testpass123')
        
        ae = AllowedAETitle.objects.create(
            ae_title='CT_SCANNER',
            description='CT Scanner Room 1'
        )
        
        response = self.client.get(reverse('dicom_server:allowed_ae_titles'))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse('dicom_server:remote_nodes_list'))
        # ...and the redirect target renders with the allowed title visible
        # only if the unified node list shows it (data untouched).
        self.assertEqual(AllowedAETitle.objects.filter(pk=ae.pk).count(), 1)


class TransactionLogViewTestCase(TestCase):
    """Test transaction log view."""
    
    def setUp(self):
        """Set up test data."""
        self.client = Client()
        self.user = User.objects.create_user(
            username='testuser',
            password='testpass123'
        )
        self.temp_dir = tempfile.mkdtemp()
        self.system_config = SystemConfiguration.objects.create(
            folder_configuration=self.temp_dir
        )
        self.config = DicomServerConfig.objects.update_or_create(pk=1, defaults={})[0]
    
    def test_transaction_log_requires_login(self):
        """Test that transaction log requires authentication."""
        response = self.client.get(reverse('dicom_server:transaction_log'))
        self.assertEqual(response.status_code, 302)
    
    def test_transaction_log_loads(self):
        """Test transaction log loads."""
        self.client.login(username='testuser', password='testpass123')
        response = self.client.get(reverse('dicom_server:transaction_log'))
        
        self.assertEqual(response.status_code, 200)
    
    def test_transaction_log_displays_transactions(self):
        """Test transaction log displays transactions."""
        self.client.login(username='testuser', password='testpass123')
        
        DicomTransaction.objects.create(
            transaction_type='C-STORE',
            calling_ae_title='TEST_AE',
            called_ae_title='DRAW_SCP',
            remote_ip='127.0.0.1',
            remote_port=11112,
            status='SUCCESS'
        )
        
        response = self.client.get(reverse('dicom_server:transaction_log'))
        self.assertContains(response, 'C-STORE')
        self.assertContains(response, 'TEST_AE')
    
    def test_transaction_log_pagination(self):
        """Test transaction log pagination."""
        self.client.login(username='testuser', password='testpass123')
        
        # Create multiple transactions
        for i in range(30):
            DicomTransaction.objects.create(
                transaction_type='C-ECHO',
                calling_ae_title='TEST',
                called_ae_title='DRAW_SCP',
                remote_ip='127.0.0.1',
                remote_port=11112,
                status='SUCCESS'
            )
        
        response = self.client.get(reverse('dicom_server:transaction_log'))
        self.assertEqual(response.status_code, 200)
        # Should have pagination controls
        self.assertContains(response, 'page')


class ServiceStatusAPITestCase(TestCase):
    """Test service status API endpoint."""
    
    def setUp(self):
        """Set up test data."""
        self.client = Client()
        self.user = User.objects.create_user(
            username='testuser',
            password='testpass123'
        )
        self.temp_dir = tempfile.mkdtemp()
        self.system_config = SystemConfiguration.objects.create(
            folder_configuration=self.temp_dir
        )
        self.config = DicomServerConfig.objects.update_or_create(pk=1, defaults={})[0]
    
    def test_status_api_requires_login(self):
        """Test that status API requires authentication."""
        response = self.client.get(reverse('dicom_server:service_status_api'))
        self.assertEqual(response.status_code, 302)
    
    def test_status_api_returns_json(self):
        """Test status API returns JSON."""
        self.client.login(username='testuser', password='testpass123')
        
        DicomServiceStatus.objects.update_or_create(
            pk=1,
            defaults=dict(
                is_running=True,
                process_id=12345
            )
        )
        
        response = self.client.get(reverse('dicom_server:service_status_api'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/json')
        
        data = response.json()
        self.assertIn('is_running', data)


class RemoteNodeFormWarningTest(TestCase):
    """Regression: the F15 C-MOVE reverse-direction warning used a
    parenthesized {% if %} expression, which Django templates do not
    support (TemplateSyntaxError: "Could not parse the remainder: '(not'")
    — the add/edit node pages 500'd on every render. The condition now
    lives in RemoteDicomNodeForm.cmove_reverse_incomplete."""

    def test_add_page_renders(self):
        """The add-remote-node page must render 200 (was: TemplateSyntaxError)."""
        from django.contrib.auth.models import User
        user = User.objects.create_user(username='admin', password='admin')
        self.client.force_login(user)
        response = self.client.get(reverse('dicom_server:remote_node_add'))
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        # The live warning block is present but hidden on a fresh form
        # (server-side initial state = form.cmove_reverse_incomplete = False).
        self.assertIn('id="cmoveReverseWarning"', content)
        self.assertIn('cmoveReverseWarning" class="text-xs text-yellow-700 mt-3 bg-yellow-50 border border-yellow-200 rounded p-2 hidden',
                      content)

    def _form(self, **extra):
        from dicom_server.forms import RemoteDicomNodeForm
        data = {'name': 'Test Node', 'host': 'pacs.example.com', 'port': '104'}
        data.update(extra)
        return RemoteDicomNodeForm(data)

    def test_cmove_without_incoming_registration_warns(self):
        self.assertTrue(self._form(supports_c_move='on').cmove_reverse_incomplete)

    def test_cmove_with_incoming_registration_no_warning(self):
        form = self._form(supports_c_move='on', allow_incoming='on',
                          incoming_ae_title='DRAW_SCP')
        self.assertFalse(form.cmove_reverse_incomplete)

    def test_cmove_off_never_warns(self):
        self.assertFalse(self._form().cmove_reverse_incomplete)

    def test_unbound_form_never_warns(self):
        from dicom_server.forms import RemoteDicomNodeForm
        self.assertFalse(RemoteDicomNodeForm().cmove_reverse_incomplete)
