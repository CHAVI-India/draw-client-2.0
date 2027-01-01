"""Views for JSON export/import of AutosegmentationTemplates and RuleGroups,
and for cloning a RuleGroup (with its rulesets and rules).

Import is a two-step, server-rendered flow (modeled on the XML template
wizard): step 1 uploads + validates the file (issues are reported, nothing is
written); step 2 confirms and saves atomically inside
``transaction.atomic``. Parsed payloads are staged in the session under a
random hex token.
"""

import json
import logging
import uuid

from django.contrib import messages
from django.contrib.auth.decorators import login_required, permission_required
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.db import transaction
from django.views.decorators.http import require_http_methods
from django.utils.text import slugify

from .models import AutosegmentationTemplate, RuleGroup
from .forms import RuleGroupJsonImportForm, TemplateJsonImportForm
from .serialization import (
    JsonImportError,
    export_rulegroup,
    export_template,
    guard_load,
    import_rulegroup,
    import_template,
    rulegroup_summary,
    safe_session_token,
    template_summary,
    validate_rulegroup,
    validate_template,
)

logger = logging.getLogger(__name__)

# Session key prefixes for staged import payloads (must match the kind check)
_SESSION_PREFIX = {
    "rulegroup": "json_import_rulegroup_",
    "template": "json_import_template_",
}


def _staging_key(kind, token):
    return _SESSION_PREFIX[kind] + token


def _download_response(json_text, prefix, name):
    filename = f"{prefix}_{slugify(name)}.json"
    response = HttpResponse(json_text, content_type="application/json")
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response


# ---------------------------------------------------------------------------
# RuleGroup
# ---------------------------------------------------------------------------

@login_required
@permission_required("dicom_handler.view_ruleset", raise_exception=True)
def rulegroup_export_json(request, rulegroup_id):
    """Download a RuleGroup (rulesets + rules) as JSON."""
    rulegroup = get_object_or_404(RuleGroup, id=rulegroup_id)
    json_text = export_rulegroup(rulegroup)
    logger.info(
        "Exported rulegroup '%s' (%s) by %s",
        rulegroup.rulegroup_name,
        rulegroup.id,
        request.user.username,
    )
    return _download_response(json_text, "rulegroup", rulegroup.rulegroup_name)


@login_required
@permission_required("dicom_handler.add_ruleset", raise_exception=True)
def rulegroup_import_json(request):
    """Two-step JSON import of a RuleGroup.

    GET:  show the upload form.
    POST: first upload (validates and stages in session), then confirm.
    """
    kind = "rulegroup"
    if request.method == "POST":
        # ---- Step 2: confirm (staged payload in session) ----
        token = safe_session_token(request.POST.get("token", ""))
        if token:
            key = _staging_key(kind, token)
            staged = request.session.pop(key, None)
            if staged is None:
                messages.error(request, "Import session expired or is invalid. Please upload the file again.")
                return redirect("dicom_handler:rulegroup_import_json")
            try:
                envelope = json.loads(staged)
                # Re-validate before committing (defense in depth).
                issues = [i for i in validate_rulegroup(envelope) if i.severity == "error"]
                if issues:
                    messages.error(request, "Import file failed final validation and was not imported.")
                    return redirect("dicom_handler:rulegroup_import_json")
                rulegroup = import_rulegroup(envelope, request.user)
            except Exception as exc:  # noqa: BLE001 - roll back + report
                logger.error("RuleGroup JSON import failed: %s", exc, exc_info=True)
                messages.error(request, f"Import failed: {exc}. Nothing was created.")
                return redirect("dicom_handler:rulegroup_import_json")

            messages.success(
                request,
                f'Rule Group "{rulegroup.rulegroup_name}" imported successfully.',
            )
            return redirect("dicom_handler:rulegroup_detail", rulegroup_id=rulegroup.id)

        # ---- Step 1: upload + validate ----
        form = RuleGroupJsonImportForm(request.POST, request.FILES)
        if form.is_valid():
            raw = form.cleaned_data["json_file"].read()
            try:
                envelope = guard_load(raw, kind)
            except JsonImportError as exc:
                messages.error(request, f"Import rejected: {exc}")
                return render(request, "dicom_handler/rulegroup_import.html", {"form": form})

            issues = validate_rulegroup(envelope)
            if any(i.severity == "error" for i in issues):
                return render(
                    request,
                    "dicom_handler/rulegroup_import.html",
                    {"form": form, "issues": issues},
                )

            token = uuid.uuid4().hex
            request.session[_staging_key(kind, token)] = json.dumps(envelope)
            request.session.modified = True
            return render(
                request,
                "dicom_handler/rulegroup_import.html",
                {
                    "form": form,
                    "token": token,
                    "summary": rulegroup_summary(envelope),
                    "issues": [i for i in issues if i.severity == "warning"],
                    "confirm": True,
                },
            )
        return render(request, "dicom_handler/rulegroup_import.html", {"form": form})

    return render(request, "dicom_handler/rulegroup_import.html",
                  {"form": RuleGroupJsonImportForm()})


@login_required
@permission_required("dicom_handler.add_ruleset", raise_exception=True)
@require_http_methods(["POST"])
def rulegroup_clone(request, rulegroup_id):
    """Clone a RuleGroup with all its rulesets and rules (new UUIDs)."""
    source = get_object_or_404(RuleGroup, id=rulegroup_id)
    from .models import Rule, RuleSet

    try:
        with transaction.atomic():
            # The template association is intentionally NOT copied: rule-group
            # based matching resolves the template from the RuleGroup's
            # associated_autosegmentation_template, and a second rule group
            # linked to the same template would make the same template match
            # twice. The clone starts unlinked and gets associated on purpose.
            clone = RuleGroup.objects.create(
                rulegroup_name=source.rulegroup_name + " (copy)",
                associated_autosegmentation_template=None,
            )
            for ruleset in RuleSet.objects.filter(rulegroup=source).order_by("rulset_order"):
                new_ruleset = RuleSet.objects.create(
                    rulegroup=clone,
                    ruleset_name=ruleset.ruleset_name,
                    ruleset_description=ruleset.ruleset_description,
                    rulset_order=ruleset.rulset_order,
                    ruleset_combination_type=ruleset.ruleset_combination_type,
                    associated_autosegmentation_template=ruleset.associated_autosegmentation_template,
                )
                for rule in Rule.objects.filter(ruleset=ruleset).order_by("rule_order"):
                    new_rule = Rule(
                        ruleset=new_ruleset,
                        rule_order=rule.rule_order,
                        dicom_tag_type=rule.dicom_tag_type,
                        operator_type=rule.operator_type,
                        tag_value_to_evaluate=rule.tag_value_to_evaluate,
                        rule_combination_type=rule.rule_combination_type,
                    )
                    new_rule.save()  # runs Rule.clean() VR validation
    except Exception as exc:  # noqa: BLE001
        logger.error("RuleGroup clone failed for %s: %s", source.id, exc, exc_info=True)
        messages.error(request, f"Cloning failed: {exc}. Nothing was created.")
        return redirect("dicom_handler:rulegroup_detail", rulegroup_id=source.id)

    messages.success(
        request,
        f'Cloned "{source.rulegroup_name}" as "{clone.rulegroup_name}". '
        "The template association was not copied — assign a template to the clone as needed.",
    )
    return redirect("dicom_handler:rulegroup_detail", rulegroup_id=clone.id)


# ---------------------------------------------------------------------------
# AutosegmentationTemplate
# ---------------------------------------------------------------------------

@login_required
@permission_required("dicom_handler.view_autosegmentationtemplate", raise_exception=True)
def template_export_json(request, template_id):
    """Download an AutosegmentationTemplate (models, structures, pipeline) as JSON."""
    template = get_object_or_404(AutosegmentationTemplate, id=template_id)
    json_text = export_template(template)
    logger.info(
        "Exported template '%s' (%s) by %s",
        template.template_name,
        template.id,
        request.user.username,
    )
    return _download_response(json_text, "template", template.template_name)


@login_required
@permission_required("dicom_handler.add_autosegmentationtemplate", raise_exception=True)
def template_import_json(request):
    """Two-step JSON import of an AutosegmentationTemplate (see
    rulegroup_import_json)."""
    kind = "template"
    if request.method == "POST":
        # ---- Step 2: confirm ----
        token = safe_session_token(request.POST.get("token", ""))
        if token:
            key = _staging_key(kind, token)
            staged = request.session.pop(key, None)
            if staged is None:
                messages.error(request, "Import session expired or is invalid. Please upload the file again.")
                return redirect("dicom_handler:template_import_json")
            try:
                envelope = json.loads(staged)
                issues = [i for i in validate_template(envelope) if i.severity == "error"]
                if issues:
                    messages.error(request, "Import file failed final validation and was not imported.")
                    return redirect("dicom_handler:template_import_json")
                template = import_template(envelope, request.user)
            except Exception as exc:  # noqa: BLE001
                logger.error("Template JSON import failed: %s", exc, exc_info=True)
                messages.error(request, f"Import failed: {exc}. Nothing was created.")
                return redirect("dicom_handler:template_import_json")

            messages.success(
                request,
                f'Template "{template.template_name}" imported successfully.',
            )
            return redirect("dicom_handler:template_detail", template_id=template.id)

        # ---- Step 1: upload + validate ----
        form = TemplateJsonImportForm(request.POST, request.FILES)
        if form.is_valid():
            raw = form.cleaned_data["json_file"].read()
            try:
                envelope = guard_load(raw, kind)
            except JsonImportError as exc:
                messages.error(request, f"Import rejected: {exc}")
                return render(request, "dicom_handler/template_import.html", {"form": form})

            issues = validate_template(envelope)
            if any(i.severity == "error" for i in issues):
                return render(
                    request,
                    "dicom_handler/template_import.html",
                    {"form": form, "issues": issues},
                )

            token = uuid.uuid4().hex
            request.session[_staging_key(kind, token)] = json.dumps(envelope)
            request.session.modified = True
            return render(
                request,
                "dicom_handler/template_import.html",
                {
                    "form": form,
                    "token": token,
                    "summary": template_summary(envelope),
                    "issues": [i for i in issues if i.severity == "warning"],
                    "confirm": True,
                },
            )
        return render(request, "dicom_handler/template_import.html", {"form": form})

    return render(request, "dicom_handler/template_import.html",
                  {"form": TemplateJsonImportForm()})
