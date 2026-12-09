"""
Tests for the System Check page and its on-demand liveness-test trigger.

The probe itself is read-only; the page's "Run liveness test" button only
*queues* job rows (local C-STORE self-test + per-node C-ECHO) and then polls.
These tests check the page renders the trigger and that the trigger endpoint
wires up the job rows.
"""
from django.contrib.auth.models import AnonymousUser
from django.test import TestCase
from django.urls import reverse


class SystemCheckPageTC(TestCase):
    def setUp(self):
        from django.contrib.auth import get_user_model
        from dicom_server.models import DicomServerConfig
        DicomServerConfig.objects.create(pk=1, ae_title="DRAW_SCP", port=11112,
                                        service_enabled=True)
        self.user = get_user_model().objects.create_user(username="op", password="x")
        self.client.force_login(self.user)

    def test_page_requires_login(self):
        self.client.logout()
        resp = self.client.get(reverse("system_check:system_check_page"))
        self.assertIn(resp.status_code, (302, 403))  # redirect to login

    def test_page_renders_liveness_button_and_urls_when_enabled(self):
        resp = self.client.get(reverse("system_check:system_check_page"))
        self.assertEqual(resp.status_code, 200)
        content = resp.content.decode()
        self.assertIn('id="run-liveness"', content)
        self.assertIn('name="csrfmiddlewaretoken"', content)
        # The trigger endpoint URL must be present in the page JS config.
        self.assertIn(reverse("dicom_server:liveness_test_run"), content)
        # Read-only probe sections still render.
        self.assertIn("DICOM SCP C-STORE self-test", content)

    def test_button_hidden_when_service_disabled(self):
        from dicom_server.models import DicomServerConfig
        DicomServerConfig.objects.filter(pk=1).update(service_enabled=False)
        resp = self.client.get(reverse("system_check:system_check_page"))
        self.assertEqual(resp.status_code, 200)
        content = resp.content.decode()
        self.assertNotIn('id="run-liveness"', content)
        self.assertIn("service is disabled", content)


class LivenessRunFlowTC(TestCase):
    """The trigger endpoint creates the job rows the button will poll."""

    def test_run_creates_selftest_and_node_echo_rows(self):
        from dicom_server.models import (DicomServerConfig, RemoteDicomNode,
                                        DicomSelfTest, DicomConnectionTest)
        from django.contrib.auth import get_user_model

        DicomServerConfig.objects.create(pk=1, ae_title="DRAW_SCP", port=11112)
        node = RemoteDicomNode.objects.create(
            name="remote1", host="10.0.0.5", port=104,
            outgoing_ae_title="REMOTE_AE", allow_incoming=False,
        )
        RemoteDicomNode.objects.create(name="in_only", host="10.0.0.9", port=104)

        user = get_user_model().objects.create_user(username="op", password="x")
        self.client.force_login(user)

        resp = self.client.post(reverse("dicom_server:liveness_test_run"))
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data["success"])
        self.assertEqual(DicomSelfTest.objects.count(), 1)
        # Only the node with an outgoing AE gets a C-ECHO row.
        self.assertEqual(DicomConnectionTest.objects.count(), 1)
        self.assertEqual(DicomConnectionTest.objects.first().node_id, node.id)
        self.assertEqual(len(data["connection_test_ids"]), 1)

    def test_requires_login(self):
        self.assertEqual(
            self.client.post(reverse("dicom_server:liveness_test_run")).status_code, 302
        )
