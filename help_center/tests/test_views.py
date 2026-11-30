from django.test import TestCase
from django.urls import reverse


class HelpIndexSmokeTest(TestCase):
    def test_help_index_is_public_and_renders(self):
        response = self.client.get(reverse("help_center:help_index"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Help Center")
