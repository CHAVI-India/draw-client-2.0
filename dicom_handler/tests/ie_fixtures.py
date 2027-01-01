"""Shared fixtures/helpers for the JSON import/export + clone test suite.

NOT a test file (Django's discovery only picks up ``test_*.py``).
"""

from django.contrib.auth.models import User
from django.contrib.auth.models import Permission

from dicom_handler.models import (
    AutosegmentationModel,
    AutosegmentationStructure,
    AutosegmentationTemplate,
    DICOMTagType,
    Rule,
    RuleGroup,
    RuleSet,
    StructureProperties,
)


def make_user(is_superuser=True, username=None):
    import uuid as _uuid

    username = username or f"ie_tester_{_uuid.uuid4().hex[:8]}"
    user = User.objects.create_user(
        username, f"{username}@example.com", "ie_pass123", is_superuser=is_superuser
    )
    return user


def grant_rulegroup_perms(user):
    for codename in ("add_ruleset", "view_ruleset", "change_ruleset", "delete_ruleset"):
        user.user_permissions.add(Permission.objects.get(codename=codename))
    user = User.objects.get(pk=user.pk)  # refresh permission cache
    return user


def grant_template_perms(user):
    for codename in (
        "add_autosegmentationtemplate",
        "view_autosegmentationtemplate",
        "change_autosegmentationtemplate",
        "delete_autosegmentationtemplate",
        "add_structureproperties",
    ):
        user.user_permissions.add(Permission.objects.get(codename=codename))
    user = User.objects.get(pk=user.pk)
    return user


def make_cs_tag(name=None, tag_id=None):
    """A CS (code string) tag — supports EQUALS/NOT_EQUALS + string ops.

    Uses a unique tag_id/tag_name by default so fixtures never collide with
    the seeded DICOM dictionary (which is loaded by a data migration into
    the test DB as well)."""
    import uuid as _uuid

    name = name or f"TestTag_{_uuid.uuid4().hex[:8]}"
    tag_id = tag_id or f"({_uuid.uuid4().hex[:4].upper()},{_uuid.uuid4().hex[:4].upper()})"
    return DICOMTagType.objects.create(
        tag_name=name, tag_id=tag_id, tag_description="test tag", value_representation="CS"
    )


def make_numeric_tag(name="SliceThickness", tag_id="(0020,0050)", vr="DS"):
    return DICOMTagType.objects.create(
        tag_name=name, tag_id=tag_id, tag_description="test numeric tag",
        value_representation=vr,
    )


def make_rulegroup(name="RG", template=None):
    rg = RuleGroup.objects.create(rulegroup_name=name,
                                  associated_autosegmentation_template=template)
    rs = RuleSet.objects.create(
        rulegroup=rg,
        ruleset_name="RS1",
        ruleset_description="first ruleset",
        rulset_order=1,
        ruleset_combination_type="OR",
        associated_autosegmentation_template=template,
    )
    tag = make_cs_tag()
    Rule.objects.create(
        ruleset=rs, rule_order=1, dicom_tag_type=tag,
        operator_type="EQUALS", tag_value_to_evaluate="HEAD",
        rule_combination_type="AND",
    )
    return rg


def make_template(name="T", with_model=True):
    tpl = AutosegmentationTemplate.objects.create(
        template_name=name, template_description="desc"
    )
    if with_model:
        model = AutosegmentationModel.objects.create(
            autosegmentation_template_name=tpl, model_id=42, name="OARModel",
            config="3d_fullres", trainer_name="nnUNetTrainerNoMirroring",
            postprocess="pp/postprocessing.pkl",
        )
        structure = AutosegmentationStructure.objects.create(
            autosegmentation_model=model, map_id=1, name="brain"
        )
        StructureProperties.objects.create(
            autosegmentation_structure=structure, roi_label="BRAIN",
            rt_roi_interpreted_type="ORGAN", roi_display_color="255\\0\\0",
        )
    return tpl
