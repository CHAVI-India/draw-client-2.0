"""
Tests for C-MOVE push-destination resolution (c_move_handler._resolve_push_host).

The C-MOVE Move Destination carries only an AE title, never an address. In
multi-workstation setups (e.g. Varian DCIE) the C-STORE listener is on the
workstation that sent the C-MOVE, so the push must target the C-MOVE
association's source address; the statically configured node host is the
fallback when the source address is not a usable remote IP.

Run: python manage.py test dicom_server.tests.test_c_move_destination
"""

from django.test import SimpleTestCase

from dicom_server.handlers.c_move_handler import _resolve_push_host


def _dc(host='172.16.19.0', port=104):
    return {'host': host, 'port': port, 'ae_title': 'CTSTORE'}


class ResolvePushHostTests(SimpleTestCase):
    def test_workstation_originator_overrides_configured_host(self):
        # Import initiated from workstation .36 -> push must go to .36,
        # not the statically configured node host.
        self.assertEqual(_resolve_push_host(_dc(), '172.16.19.36'), '172.16.19.36')

    def test_same_as_configured_host_is_unchanged(self):
        self.assertEqual(_resolve_push_host(_dc(), '172.16.19.0'), '172.16.19.0')

    def test_case_insensitive_match(self):
        self.assertEqual(_resolve_push_host(_dc(host='HostA'), 'hosta'), 'HostA')

    def test_loopback_falls_back_to_configured(self):
        self.assertEqual(_resolve_push_host(_dc(), '127.0.0.1'), '172.16.19.0')

    def test_link_local_falls_back_to_configured(self):
        self.assertEqual(_resolve_push_host(_dc(), '169.254.10.10'), '172.16.19.0')

    def test_unspecified_falls_back_to_configured(self):
        self.assertEqual(_resolve_push_host(_dc(), '0.0.0.0'), '172.16.19.0')

    def test_invalid_address_falls_back_to_configured(self):
        self.assertEqual(_resolve_push_host(_dc(), 'not-an-ip'), '172.16.19.0')
        self.assertEqual(_resolve_push_host(_dc(), ''), '172.16.19.0')
        self.assertEqual(_resolve_push_host(_dc(), None), '172.16.19.0')
