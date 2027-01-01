"""Tests for RuleGroup cloning (view + behavior)."""

from django.contrib.auth.models import Permission
from django.test import TestCase
from django.urls import reverse

from dicom_handler.models import Rule, RuleGroup, RuleSet
from .ie_fixtures import make_rulegroup, make_template


class RuleGroupCloneViewTest(TestCase):
    def setUp(self):
        from .ie_fixtures import make_user, grant_rulegroup_perms

        self.user = grant_rulegroup_perms(make_user(is_superuser=False))
        self.client.force_login(self.user)
        self.template = make_template("CloneSrc")
        self.rg = make_rulegroup("Source RG", template=self.template)
        # extra ruleset + rule for depth
        rs2 = RuleSet.objects.create(
            rulegroup=self.rg, ruleset_name="RS2", ruleset_description="",
            rulset_order=2, ruleset_combination_type="AND",
        )
        tag = Rule.objects.filter(ruleset__rulegroup=self.rg).first().dicom_tag_type
        Rule.objects.create(
            ruleset=rs2, rule_order=1, dicom_tag_type=tag,
            operator_type="NOT_EQUALS", tag_value_to_evaluate="CT",
        )
        self.url = reverse("dicom_handler:rulegroup_clone", args=[self.rg.id])

    def test_clone_get_not_allowed(self):
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 405)

    def test_clone_creates_full_copy(self):
        before_rg = RuleGroup.objects.count()
        before_rs = RuleSet.objects.count()
        before_rule = Rule.objects.count()

        resp = self.client.post(self.url)
        self.assertEqual(resp.status_code, 302)

        clone = RuleGroup.objects.exclude(id=self.rg.id).get()
        self.assertEqual(RuleGroup.objects.count(), before_rg + 1)
        self.assertEqual(RuleSet.objects.count(), before_rs + 2)
        self.assertEqual(Rule.objects.count(), before_rule + 2)

        self.assertEqual(clone.rulegroup_name, "Source RG (copy)")
        # template association must NOT be copied (two rulegroups matching the
        # same template would break rule-group based template matching)
        self.assertIsNone(clone.associated_autosegmentation_template)
        self.assertNotEqual(clone.id, self.rg.id)

        # redirect to the clone's detail page
        self.assertRedirects(
            resp, reverse("dicom_handler:rulegroup_detail", args=[clone.id]), fetch_redirect_response=False
        )

        # rulesets preserved in order
        clone_rulesets = list(RuleSet.objects.filter(rulegroup=clone).order_by("rulset_order"))
        self.assertEqual([rs.ruleset_name for rs in clone_rulesets], ["RS1", "RS2"])
        self.assertEqual(clone_rulesets[0].ruleset_combination_type, "OR")
        self.assertEqual(clone_rulesets[1].ruleset_combination_type, "AND")

        # rules preserved
        clone_rules = Rule.objects.filter(ruleset=clone_rulesets[0]).first()
        self.assertEqual(clone_rules.operator_type, "EQUALS")
        self.assertEqual(clone_rules.tag_value_to_evaluate, "HEAD")
        clone_rule2 = Rule.objects.filter(ruleset=clone_rulesets[1]).first()
        self.assertEqual(clone_rule2.operator_type, "NOT_EQUALS")

        # original untouched
        self.assertEqual(RuleSet.objects.filter(rulegroup=self.rg).count(), 2)

    def test_clone_does_not_duplicate_template_association(self):
        """Matching resolves the template from the RuleGroup FK, so a clone of
        an associated rulegroup must stay unassociated (ruleset-level links
        are preserved, since the matcher does not use them)."""
        clone = RuleGroup.objects.exclude(id=self.rg.id).first()
        self.assertIsNone(clone)
        self.client.post(self.url)

        clone = RuleGroup.objects.exclude(id=self.rg.id).get()
        self.assertIsNone(clone.associated_autosegmentation_template)
        self.assertEqual(
            RuleGroup.objects.filter(associated_autosegmentation_template=self.template).count(),
            1,
        )
        # ruleset-level associations are preserved exactly as in the source
        source_rss = {
            rs.ruleset_name: rs.associated_autosegmentation_template_id
            for rs in RuleSet.objects.filter(rulegroup=self.rg)
        }
        for rs in RuleSet.objects.filter(rulegroup=clone):
            self.assertEqual(rs.associated_autosegmentation_template_id, source_rss[rs.ruleset_name])
        # and the source rulegroup's own association is unchanged
        self.assertEqual(
            RuleGroup.objects.get(id=self.rg.id).associated_autosegmentation_template_id,
            self.template.id,
        )

    def test_clone_requires_permission(self):
        from .ie_fixtures import make_user

        anon_user = make_user(is_superuser=False)  # no rulegroup perms
        self.client.force_login(anon_user)
        resp = self.client.post(self.url)
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(RuleGroup.objects.count(), 1)

    def test_clone_requires_login(self):
        self.client.logout()
        resp = self.client.post(self.url)
        self.assertEqual(resp.status_code, 302)  # redirect to login
        self.assertIn("login", resp.url)

    def test_clone_404_unknown_id(self):
        from uuid import uuid4

        resp = self.client.post(reverse("dicom_handler:rulegroup_clone", args=[uuid4()]))
        self.assertEqual(resp.status_code, 404)
