"""Round-trip tests: RuleGroup JSON export -> validation -> import."""

import json

from django.test import TestCase

from dicom_handler.models import Rule, RuleGroup, RuleSet
from dicom_handler.serialization import (
    import_rulegroup,
    export_rulegroup,
    rulegroup_summary,
    validate_rulegroup,
)
from .ie_fixtures import make_cs_tag, make_rulegroup, make_template, make_numeric_tag


class ExportRuleGroupTest(TestCase):
    def test_export_shape(self):
        template = make_template("HeadNeck")
        rg = make_rulegroup("Head CT Rules", template=template)
        # second ruleset to check ordering + multiple rules
        rs2 = RuleSet.objects.create(
            rulegroup=rg, ruleset_name="RS2", ruleset_description="second",
            rulset_order=2, ruleset_combination_type="AND",
        )
        numeric_tag = make_numeric_tag()
        Rule.objects.create(
            ruleset=rs2, rule_order=1, dicom_tag_type=numeric_tag,
            operator_type="GREATER_THAN", tag_value_to_evaluate="0.5",
        )

        payload = json.loads(export_rulegroup(rg))

        self.assertEqual(payload["format"], "draw-client-ruleset")
        self.assertEqual(payload["version"], 1)
        self.assertIn("exported_at", payload)
        self.assertEqual(payload["rulegroup"]["name"], "Head CT Rules")
        self.assertEqual(payload["rulegroup"]["associated_template"], "HeadNeck")
        self.assertEqual(len(payload["rulesets"]), 2)

        rs1, rs2_out = payload["rulesets"]
        self.assertEqual(rs1["order"], 1)
        self.assertEqual(rs1["combination"], "OR")
        self.assertEqual(rs1["associated_template"], "HeadNeck")
        self.assertEqual(len(rs1["rules"]), 1)
        rule1 = rs1["rules"][0]
        self.assertEqual(rule1["operator"], "EQUALS")
        self.assertEqual(rule1["value"], "HEAD")
        orig_rule = Rule.objects.filter(ruleset__rulegroup=rg).first()
        self.assertEqual(rule1["tag"]["tag_id"], orig_rule.dicom_tag_type.tag_id)
        self.assertEqual(rule1["tag"]["tag_name"], orig_rule.dicom_tag_type.tag_name)

        self.assertEqual(rs2_out["order"], 2)
        self.assertEqual(rs2_out["associated_template"], None)
        self.assertEqual(rs2_out["rules"][0]["operator"], "GREATER_THAN")

    def test_export_rulegroup_without_template(self):
        rg = make_rulegroup("No Template RG")
        rg.associated_autosegmentation_template = None
        rg.save()
        payload = json.loads(export_rulegroup(rg))
        self.assertIsNone(payload["rulegroup"]["associated_template"])
        for rs in payload["rulesets"]:
            self.assertIsNone(rs["associated_template"])


class ImportRuleGroupTest(TestCase):
    def test_round_trip(self):
        template = make_template("Lung")
        rg = make_rulegroup("Lung Rules", template=template)

        payload = json.loads(export_rulegroup(rg))
        self.assertEqual(validate_rulegroup(payload), [])

        new_rg = import_rulegroup(payload, user=None)

        self.assertNotEqual(new_rg.id, rg.id)
        self.assertEqual(new_rg.rulegroup_name, "Lung Rules")
        self.assertEqual(new_rg.associated_autosegmentation_template_id, template.id)

        old_rulesets = list(RuleSet.objects.filter(rulegroup=rg).order_by("rulset_order"))
        new_rulesets = list(RuleSet.objects.filter(rulegroup=new_rg).order_by("rulset_order"))
        self.assertEqual(len(new_rulesets), len(old_rulesets))
        for old, new in zip(old_rulesets, new_rulesets):
            self.assertNotEqual(new.id, old.id)
            self.assertEqual(new.ruleset_name, old.ruleset_name)
            self.assertEqual(new.rulset_order, old.rulset_order)
            self.assertEqual(new.ruleset_combination_type, old.ruleset_combination_type)
            old_rules = list(Rule.objects.filter(ruleset=old).order_by("rule_order"))
            new_rules = list(Rule.objects.filter(ruleset=new).order_by("rule_order"))
            self.assertEqual(len(new_rules), len(old_rules))
            for o, n in zip(old_rules, new_rules):
                self.assertNotEqual(n.id, o.id)
                self.assertEqual(n.rule_order, o.rule_order)
                self.assertEqual(n.operator_type, o.operator_type)
                self.assertEqual(n.tag_value_to_evaluate, o.tag_value_to_evaluate)
                self.assertEqual(n.dicom_tag_type_id, o.dicom_tag_type_id)
                self.assertEqual(n.rule_combination_type, o.rule_combination_type)

    def test_import_creates_new_not_updates(self):
        rg = make_rulegroup("Original")
        before = RuleGroup.objects.count()

        payload = json.loads(export_rulegroup(rg))
        import_rulegroup(payload)

        self.assertEqual(RuleGroup.objects.count(), before + 1)
        # original untouched
        original = RuleGroup.objects.get(id=rg.id)
        self.assertEqual(original.rulegroup_name, "Original")

    def test_import_missing_template_resolves_null(self):
        payload = {
            "format": "draw-client-ruleset",
            "version": 1,
            "rulegroup": {"name": "Ghost", "associated_template": "DoesNotExist"},
            "rulesets": [],
        }
        issues = validate_rulegroup(payload)
        self.assertTrue(all(i.severity == "warning" for i in issues))  # warning, not error
        rg = import_rulegroup(payload)
        self.assertIsNone(rg.associated_autosegmentation_template)

    def test_import_unknown_tag_blocks(self):
        payload = {
            "format": "draw-client-ruleset",
            "version": 1,
            "rulegroup": {"name": "Bad", "associated_template": None},
            "rulesets": [{
                "name": "RS", "description": "", "order": 1, "combination": "AND",
                "associated_template": None,
                "rules": [{
                    "order": 1, "combination": "AND", "operator": "EQUALS",
                    "value": "X", "tag": {"tag_id": "(9999,9999)", "tag_name": "Nope"},
                }],
            }],
        }
        issues = validate_rulegroup(payload)
        errors = [i for i in issues if i.severity == "error"]
        self.assertTrue(any("DICOM tag" in i.message for i in errors))
        # importing unvalidated payload raises
        before = RuleGroup.objects.count()
        with self.assertRaises(ValueError):
            import_rulegroup(payload)
        self.assertEqual(RuleGroup.objects.count(), before)

    def test_import_preserves_rulegroup_without_rulesets(self):
        payload = {
            "format": "draw-client-ruleset",
            "version": 1,
            "rulegroup": {"name": "EmptyRG", "associated_template": None},
            "rulesets": [],
        }
        rg = import_rulegroup(payload)
        self.assertEqual(rg.rulegroup_name, "EmptyRG")
        self.assertEqual(RuleSet.objects.filter(rulegroup=rg).count(), 0)

    def test_summary_counts(self):
        rg = make_rulegroup("Sum")
        summary = rulegroup_summary(json.loads(export_rulegroup(rg)))
        self.assertEqual(summary["name"], "Sum")
        self.assertEqual(summary["ruleset_count"], 1)
        self.assertEqual(summary["rule_count"], 1)
