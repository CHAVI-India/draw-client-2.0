"""Security tests: malformed and malicious JSON uploads are rejected safely,
before anything is parsed or written to the database."""

import json

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse

from dicom_handler.models import AutosegmentationTemplate, RuleGroup
from dicom_handler.serialization import JsonImportError, guard_load
from rule_based_segmentation.models import SegmentationPipeline
from .ie_fixtures import (
    grant_rulegroup_perms,
    grant_template_perms,
    make_rulegroup,
    make_template,
    make_user,
)

RG_URL = reverse("dicom_handler:rulegroup_import_json")
TPL_URL = reverse("dicom_handler:template_import_json")


def valid_rulegroup_payload(name="V"):
    return {
        "format": "draw-client-ruleset",
        "version": 1,
        "rulegroup": {"name": name, "associated_template": None},
        "rulesets": [],
    }


def _upload(client, url, data, filename="upload.json"):
    """POST multipart without CSRF enforcement (test client skips CSRF by default)."""
    return client.post(url, data)


# ---------------------------------------------------------------------------
# JsonGuard (raw-bytes level)
# ---------------------------------------------------------------------------

class JsonGuardTest(TestCase):
    def test_rejects_depth_bomb_before_parse(self):
        raw = b"[" * 5000 + b"]" * 5000
        with self.assertRaises(JsonImportError) as ctx:
            guard_load(raw, "rulegroup")
        self.assertIn("nesting", str(ctx.exception))

    def test_depth_limit_is_string_aware(self):
        # Brackets inside a string must not count toward depth.
        payload = dict(valid_rulegroup_payload())
        payload["rulegroup"] = {"name": "[[" * 100 + "]]" * 100, "associated_template": None}
        payload["rulesets"] = []
        envelope = guard_load(json.dumps(payload).encode(), "rulegroup")
        self.assertEqual(envelope["rulegroup"]["name"], "[[" * 100 + "]]" * 100)

    def test_rejects_nan_and_infinity(self):
        for literal in (b'{"a": NaN}', b'{"a": Infinity}', b'{"a": -Infinity}'):
            with self.assertRaises(JsonImportError):
                guard_load(literal, "rulegroup")

    def test_rejects_invalid_json(self):
        for bad in (b'{"a": ', b'"just a string"', b'123', b'[1,2,3]'):
            # non-object top level or syntax errors
            with self.assertRaises(JsonImportError):
                guard_load(bad, "rulegroup")

    def test_rejects_non_utf8(self):
        with self.assertRaises(JsonImportError):
            guard_load(b"\xff\xfe\x00\x00{", "rulegroup")

    def test_rejects_null_bytes(self):
        with self.assertRaises(JsonImportError):
            guard_load(b'{"a": "b\x00c"}', "rulegroup")

    def test_rejects_empty_and_whitespace(self):
        for raw in (b"", b"   ", b"\n\t"):
            with self.assertRaises(JsonImportError):
                guard_load(raw, "rulegroup")

    def test_rejects_wrong_format(self):
        with self.assertRaises(JsonImportError):
            guard_load(json.dumps(valid_rulegroup_payload()).encode(), "template")

    def test_rejects_wrong_version(self):
        payload = dict(valid_rulegroup_payload())
        payload["version"] = 99
        with self.assertRaises(JsonImportError):
            guard_load(json.dumps(payload).encode(), "rulegroup")

    def test_rejects_oversized_file(self):
        big = b'{"x": "' + b"a" * (600 * 1024) + b'"}'
        with self.assertRaises(JsonImportError):
            guard_load(big, "rulegroup")

    def test_rejects_too_many_nodes(self):
        payload = {"arr": [1] * 100_001}
        with self.assertRaises(JsonImportError):
            guard_load(json.dumps(payload).encode(), "rulegroup")

    def test_accepts_bom_prefix(self):
        payload = dict(valid_rulegroup_payload())
        raw = "\ufeff".encode("utf-8") + json.dumps(payload).encode()
        envelope = guard_load(raw, "rulegroup")
        self.assertEqual(envelope["format"], "draw-client-ruleset")

    def test_safe_session_token(self):
        from dicom_handler.serialization import safe_session_token

        self.assertEqual(safe_session_token("a" * 32), "a" * 32)
        self.assertIsNone(safe_session_token("../../../etc/passwd"))
        self.assertIsNone(safe_session_token("json_import_rulegroup_x"))
        self.assertIsNone(safe_session_token(""))
        self.assertIsNone(safe_session_token(None))


# ---------------------------------------------------------------------------
# View-level: upload through the real endpoints
# ---------------------------------------------------------------------------

class MaliciousRuleGroupUploadTest(TestCase):
    def setUp(self):
        self.user = grant_rulegroup_perms(make_user(is_superuser=False))
        self.client.force_login(self.user)

    def _rejected(self, raw, filename="evil.json"):
        """POST raw bytes; assert nothing was created and the page re-renders."""
        before_rg = RuleGroup.objects.count()
        resp = self.client.post(
            RG_URL, {"json_file": SimpleUploadedFile(filename, raw)}
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(RuleGroup.objects.count(), before_rg)
        return resp

    def test_upload_depth_bomb_rejected(self):
        self._rejected(b"[" * 5000 + b"]" * 5000)

    def test_upload_oversized_rejected_by_form(self):
        big = b'{"x": "' + b"a" * (600 * 1024) + b'"}'
        resp = self._rejected(big)
        # form error rendered (size validator fired at the form layer)
        self.assertContains(resp, "too large")

    def test_upload_nan_rejected(self):
        self._rejected(b'{"format": "draw-client-ruleset", "version": 1, "a": NaN}')

    def test_upload_invalid_json_rejected(self):
        self._rejected(b"{not json")

    def test_upload_wrong_format_rejected(self):
        raw = json.dumps({
            "format": "draw-client-template", "version": 1,
            "template": {"name": "T"}, "models": [], "pipeline": None,
        }).encode()
        self._rejected(raw)

    def test_upload_non_json_extension_rejected(self):
        # .txt extension fails the form validator even with valid JSON inside
        raw = json.dumps(valid_rulegroup_payload()).encode()
        resp = self.client.post(
            RG_URL, {"json_file": SimpleUploadedFile("evil.txt", raw)}
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(RuleGroup.objects.count(), 0)
        self.assertContains(resp, "File must be a JSON file")

    def test_upload_unknown_keys_rejected(self):
        payload = valid_rulegroup_payload()
        payload["evil_extra"] = {"nested": [1, 2, 3]}
        resp = self._rejected(json.dumps(payload).encode())
        self.assertContains(resp, "unknown top-level key")

    def test_upload_bad_enum_rejected(self):
        payload = valid_rulegroup_payload()
        payload["rulesets"] = [{
            "name": "RS", "description": "", "order": 1,
            "combination": "XOR", "associated_template": None, "rules": [],
        }]
        resp = self._rejected(json.dumps(payload).encode())
        self.assertContains(resp, "AND or OR")

    def test_upload_wrong_type_rejected(self):
        payload = valid_rulegroup_payload()
        payload["rulesets"] = [{
            "name": "RS", "description": "", "order": "1st",  # not an int
            "combination": "AND", "associated_template": None, "rules": [],
        }]
        resp = self._rejected(json.dumps(payload).encode())
        self.assertContains(resp, "must be an integer")

    def test_upload_overlong_name_rejected(self):
        payload = valid_rulegroup_payload()
        payload["rulegroup"]["name"] = "N" * 300
        resp = self._rejected(json.dumps(payload).encode())
        self.assertContains(resp, "too long")

    def test_upload_unknown_dicom_tag_rejected(self):
        payload = valid_rulegroup_payload()
        payload["rulesets"] = [{
            "name": "RS", "description": "", "order": 1, "combination": "AND",
            "associated_template": None,
            "rules": [{
                "order": 1, "combination": "AND", "operator": "EQUALS",
                "value": "HEAD", "tag": {"tag_id": "(9999,9999)", "tag_name": "Nope"},
            }],
        }]
        resp = self._rejected(json.dumps(payload).encode())
        self.assertContains(resp, "does not exist in the local DICOM tag dictionary")

    def test_upload_bad_vr_operator_rejected(self):
        # GREATER_THAN is not valid for a CS (string) tag
        payload = valid_rulegroup_payload()
        from .ie_fixtures import make_cs_tag

        tag = make_cs_tag()  # unique id/name, CS VR
        payload["rulesets"] = [{
            "name": "RS", "description": "", "order": 1, "combination": "AND",
            "associated_template": None,
            "rules": [{
                "order": 1, "combination": "AND", "operator": "GREATER_THAN",
                "value": "HEAD", "tag": {"tag_id": tag.tag_id, "tag_name": tag.tag_name},
            }],
        }]
        resp = self._rejected(json.dumps(payload).encode())
        self.assertContains(resp, "not compatible")

    def test_upload_happy_path_two_step(self):
        """Valid file -> confirm -> created exactly once."""
        from dicom_handler.models import RuleGroup as _RG

        payload = valid_rulegroup_payload("TwoStep")
        before = _RG.objects.count()

        # step 1: upload
        resp = self.client.post(
            RG_URL, {"json_file": SimpleUploadedFile("ok.json", json.dumps(payload).encode())}
        )
        self.assertEqual(resp.status_code, 200)
        token = resp.context["token"]
        self.assertIsNotNone(token)
        self.assertEqual(_RG.objects.count(), before)  # nothing created yet

        # step 2: confirm with a bogus token -> nothing created
        resp = self.client.post(RG_URL, {"token": "f" * 32})
        self.assertEqual(_RG.objects.count(), before)
        self.assertRedirects(resp, RG_URL, fetch_redirect_response=False)

        # step 2: confirm with the real token
        resp = self.client.post(RG_URL, {"token": token})
        self.assertEqual(_RG.objects.count(), before + 1)
        self.assertRedirects(
            resp,
            reverse("dicom_handler:rulegroup_detail", args=[_RG.objects.latest("created_at").id]),
            fetch_redirect_response=False,
        )

        # the staged payload is consumed: confirming again does nothing
        resp = self.client.post(RG_URL, {"token": token})
        self.assertEqual(_RG.objects.count(), before + 1)

    def test_confirm_without_token_field_ignored(self):
        # POST with no token and no file -> form error, nothing staged
        resp = self.client.post(RG_URL, {})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(RuleGroup.objects.count(), 0)


class MaliciousTemplateUploadTest(TestCase):
    def setUp(self):
        self.user = grant_template_perms(make_user(is_superuser=False))
        self.client.force_login(self.user)

    def _rejected(self, raw, filename="evil.json"):
        before = AutosegmentationTemplate.objects.count()
        before_pipelines = SegmentationPipeline.objects.count()
        resp = self.client.post(
            TPL_URL, {"json_file": SimpleUploadedFile(filename, raw)}
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(AutosegmentationTemplate.objects.count(), before)
        self.assertEqual(SegmentationPipeline.objects.count(), before_pipelines)
        return resp

    def test_upload_depth_bomb_rejected(self):
        self._rejected(b"[" * 5000 + b"]" * 5000)

    def test_upload_bad_pipeline_rule_type_rejected(self):
        payload = {
            "format": "draw-client-template", "version": 1,
            "template": {"name": "Bad", "description": ""},
            "models": [],
            "pipeline": {
                "name": "P", "description": "", "is_public": False,
                "structures": [],
                "rules": [{
                    "rule_type": "NUCLEAR", "name": "x", "output_action": "CREATE_NEW",
                    "output_color": "#FF0000", "output_roi_type": "ORGAN", "config": {},
                }],
            },
        }
        resp = self._rejected(json.dumps(payload).encode())
        self.assertContains(resp, "a known rule type")

    def test_upload_pipeline_unknown_config_key_rejected(self):
        payload = {
            "format": "draw-client-template", "version": 1,
            "template": {"name": "Bad2", "description": ""},
            "models": [],
            "pipeline": {
                "name": "P", "description": "", "is_public": False,
                "structures": [],
                "rules": [{
                    "rule_type": "MARGIN", "name": "x", "output_action": "CREATE_NEW",
                    "output_color": "#FF0000", "output_roi_type": "ORGAN",
                    "config": {"source": "brain", "margin_mm": 1.0, "evil_key": "x"},
                }],
            },
        }
        resp = self._rejected(json.dumps(payload).encode())
        self.assertContains(resp, "unknown key")

    def test_upload_boolean_tree_rejected(self):
        payload = {
            "format": "draw-client-template", "version": 1,
            "template": {"name": "Bad3", "description": ""},
            "models": [],
            "pipeline": {
                "name": "P", "description": "", "is_public": False,
                "structures": [],
                "rules": [{
                    "rule_type": "BOOLEAN", "name": "x", "output_action": "CREATE_NEW",
                    "output_color": "#FF0000", "output_roi_type": "ORGAN",
                    "config": {"operation": "MERGE", "operands": []},
                }],
            },
        }
        resp = self._rejected(json.dumps(payload).encode())
        self.assertContains(resp, "UNION")

    def test_happy_path_creates_template_with_pipeline(self):
        template = make_template("SrcTpl")
        from .test_template_import_export import build_pipeline_for

        build_pipeline_for(template)
        from dicom_handler.serialization import export_template

        raw = export_template(template).encode()
        before_tpl = AutosegmentationTemplate.objects.count()

        resp = self.client.post(
            TPL_URL, {"json_file": SimpleUploadedFile("ok.json", raw)}
        )
        self.assertEqual(resp.status_code, 200)
        token = resp.context["token"]

        resp = self.client.post(TPL_URL, {"token": token})
        self.assertEqual(AutosegmentationTemplate.objects.count(), before_tpl + 1)
        new_tpl = AutosegmentationTemplate.objects.latest("created_at")
        self.assertEqual(new_tpl.template_name, "SrcTpl")
        self.assertIsNotNone(new_tpl.additional_structures_pipeline)
        self.assertEqual(
            new_tpl.additional_structures_pipeline.rules.count(),
            template.additional_structures_pipeline.rules.count(),
        )


# ---------------------------------------------------------------------------
# Auth / CSRF gating
# ---------------------------------------------------------------------------

class ImportGatingTest(TestCase):
    def test_import_requires_login(self):
        self.client.logout()
        for url in (RG_URL, TPL_URL):
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 302)
            self.assertIn("login", resp.url)

    def test_import_requires_permission(self):
        from .ie_fixtures import make_user

        bare = make_user(is_superuser=False)  # no dicom_handler perms
        self.client.force_login(bare)
        resp = self.client.get(RG_URL)
        self.assertEqual(resp.status_code, 403)
        resp = self.client.get(TPL_URL)
        self.assertEqual(resp.status_code, 403)

    def test_import_csrf_enforced(self):
        # In this Django version the CSRF toggle lives on the handler,
        # so use a client instance built with enforcement on.
        from django.test import Client

        self.user = grant_rulegroup_perms(make_user(is_superuser=False))
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        payload = json.dumps(valid_rulegroup_payload("Csrf")).encode()
        resp = client.post(
            RG_URL,
            {"json_file": SimpleUploadedFile("ok.json", payload)},
        )
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(RuleGroup.objects.count(), 0)

    def test_export_requires_login_and_permission(self):
        from uuid import uuid4

        export_url = reverse("dicom_handler:rulegroup_export_json", args=[uuid4()])
        self.client.logout()
        resp = self.client.get(export_url)
        self.assertEqual(resp.status_code, 302)
        self.assertIn("login", resp.url)

    def test_export_unknown_id_404(self):
        from .ie_fixtures import make_user

        self.client.force_login(make_user(is_superuser=True))
        for url in (
            reverse("dicom_handler:rulegroup_export_json", args=["00000000-0000-4000-8000-000000000000"]),
            reverse("dicom_handler:template_export_json", args=["00000000-0000-4000-8000-000000000000"]),
        ):
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 404)


# ---------------------------------------------------------------------------
# Export views
# ---------------------------------------------------------------------------

class ExportViewTest(TestCase):
    def setUp(self):
        self.client.force_login(make_user(is_superuser=True))

    def test_rulegroup_export_download(self):
        rg = make_rulegroup("Export RG")
        resp = self.client.get(reverse("dicom_handler:rulegroup_export_json", args=[rg.id]))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp["Content-Type"], "application/json")
        self.assertEqual(
            resp["Content-Disposition"], 'attachment; filename="rulegroup_export-rg.json"'
        )
        payload = json.loads(resp.content)
        self.assertEqual(payload["rulegroup"]["name"], "Export RG")
        self.assertEqual(len(payload["rulesets"]), 1)

    def test_template_export_download(self):
        template = make_template("Export Tpl")
        resp = self.client.get(reverse("dicom_handler:template_export_json", args=[template.id]))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp["Content-Type"], "application/json")
        payload = json.loads(resp.content)
        self.assertEqual(payload["template"]["name"], "Export Tpl")
        self.assertIsNone(payload["pipeline"])


class ImportPageRenderTest(TestCase):
    """Regression: the import pages must render on plain GET (no local-import
    UnboundLocalError on the form variable)."""

    def setUp(self):
        from .ie_fixtures import make_user, grant_rulegroup_perms, grant_template_perms

        self.user = grant_rulegroup_perms(grant_template_perms(make_user(is_superuser=False)))
        self.client.force_login(self.user)

    def test_rulegroup_import_get_renders(self):
        resp = self.client.get(RG_URL)
        self.assertEqual(resp.status_code, 200)
        self.assertTemplateUsed(resp, "dicom_handler/rulegroup_import.html")
        self.assertIn("json_file", resp.context["form"].fields)

    def test_template_import_get_renders(self):
        resp = self.client.get(TPL_URL)
        self.assertEqual(resp.status_code, 200)
        self.assertTemplateUsed(resp, "dicom_handler/template_import.html")
        self.assertIn("json_file", resp.context["form"].fields)
