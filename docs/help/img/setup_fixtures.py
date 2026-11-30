"""Create idempotent documentation fixture data in the dev DB.

Run: ./venv/bin/python manage.py shell < /tmp/hc_setup.py
Creates (only if missing):
- a sample RuleGroup + RuleSet + Rule (modality CT) tied to 'Example Prostate Template'
- a sample RemoteDicomNode + AllowedAETitle
- a synthetic RTStruct comparison + metric results (for comparison-detail screenshots)
"""
from django.contrib.auth.models import User
from dicom_handler.models import (
    RuleGroup, RuleSet, Rule, DICOMTagType, AutosegmentationTemplate,
)
from dicom_server.models import RemoteDicomNode, AllowedAETitle
from spatial_overlap.models import (
    RTStructureSetVOI, RTStructureFileComparison, ComparisonResult,
)

user = User.objects.get(username="docs_capture")

# --- Rule group -----------------------------------------------------------
template = (
    AutosegmentationTemplate.objects.filter(template_name="Example Prostate Template").first()
    or AutosegmentationTemplate.objects.order_by("id").first()
)
rg, created = RuleGroup.objects.get_or_create(
    rulegroup_name="Documentation Sample Rule Group",
    defaults={"associated_autosegmentation_template": template},
)
if not created:
    rg.associated_autosegmentation_template = template
    rg.save()
print("rulegroup:", rg.id, "created" if created else "existing")

rs, created = RuleSet.objects.get_or_create(
    ruleset_name="Documentation Sample Ruleset",
    rulegroup=rg,
    defaults={
        "ruleset_description": "Matches CT modality series for the prostate template (documentation sample).",
        "rulset_order": 1,
        "ruleset_combination_type": "ALL",
        "associated_autosegmentation_template": template,
    },
)
print("ruleset:", rs.id, "created" if created else "existing")

modality_tag = DICOMTagType.objects.filter(tag_name__icontains="Modality").first()
if modality_tag is None:
    modality_tag = DICOMTagType.objects.filter(tag_id="(0008,0060)").first()
if modality_tag is None:
    modality_tag = DICOMTagType.objects.order_by("id").first()
rule, created = Rule.objects.get_or_create(
    ruleset=rs,
    dicom_tag_type=modality_tag,
    defaults={
        "rule_order": 1,
        "operator_type": "EQUALS",
        "tag_value_to_evaluate": "CT",
        "rule_combination_type": "ALL",
    },
)
print("rule:", rule.id, "created" if created else "existing")

# --- DICOM server fixtures ------------------------------------------------
node, created = RemoteDicomNode.objects.get_or_create(
    name="Documentation Remote PACS",
    defaults={
        "host": "pacs.example.local",
        "port": 104,
        "allow_incoming": True,
        "incoming_ae_title": "DOCDRAW",
        "supports_c_find": True,
        "supports_c_move": True,
        "supports_c_get": True,
        "outgoing_ae_title": "DOCDRAW_OUT",
        "timeout": 30,
        "max_pdu_size": 16382,
        "is_active": True,
        "description": "Sample remote node for documentation screenshots.",
    },
)
print("node:", node.id, "created" if created else "existing")

ae, created = AllowedAETitle.objects.get_or_create(
    ae_title="DOCPACS",
    defaults={"ip_address": "0.0.0.0", "is_active": True, "description": "Documentation sample"},
)
print("ae:", ae.id, "created" if created else "existing")

# --- Synthetic comparison + metrics ---------------------------------------
v1 = (
    RTStructureSetVOI.objects.filter(roi_name__isnull=False)
    .exclude(rtstructure_set_file_id__isnull=True)
    .order_by("rtstructure_set_file_id", "roi_number")
)
files = list(
    v1.values_list("rtstructure_set_file_id", flat=True).distinct()[:2]
)
if len(files) >= 2:
    f1, f2 = files
    a = RTStructureSetVOI.objects.filter(rtstructure_set_file_id=f1).order_by("roi_number").first()
    b = RTStructureSetVOI.objects.filter(rtstructure_set_file_id=f2).order_by("roi_number").first()
    comp, created = RTStructureFileComparison.objects.get_or_create(
        first_rtstructure=a,
        second_rtstructure=b,
        defaults={"user": user},
    )
    if created or not ComparisonResult.objects.filter(comparison=comp).exists():
        ComparisonResult.objects.filter(comparison=comp).delete()
        metrics = {
            "dsc": 0.87, "jsc": 0.74, "hd95": 4.62, "msd": 2.31,
            "apl": 1.87, "surface_dsc": 0.85, "mdc": 1.94,
            "umdc": 1.62, "omdc": 2.25, "voe": 0.18, "vi": 0.42, "cs": 0.86,
        }
        for k, v in metrics.items():
            slice_data = None
            if k in ("mdc", "umdc", "omdc"):
                # shape matches spatial_overlap/utils/metrics.py
                # mean_distance_to_conformity(return_detailed=True)['slice_data']
                slice_data = {"_overlap_count": 40}
                for i in range(0, 40, 4):
                    slice_data[str(i)] = {
                        "under_distances": [round(1.0 + 0.02 * i, 3)] * 3,
                        "over_distances": [round(1.4 + 0.02 * i, 3)] * 3,
                    }
            ComparisonResult.objects.create(
                comparison=comp, comparision_type=k, result_value=v, slice_wise_data=slice_data,
            )
        print("comparison:", comp.id, "created with 12 synthetic results")
    else:
        print("comparison:", comp.id, "existing")
else:
    print("comparison: SKIPPED (fewer than 2 RTStructureSetFiles)")
print("SETUP DONE")

# --- Viewer rating state (so the viewer shows the rating UI) ---------------
from datetime import date as _date
from dicom_handler.models import (
    DICOMSeries, RTStructureFileImport, RTStructureFileVOIData,
    ContourModificationChoices,
)
_ds = DICOMSeries.objects.filter(
    series_instance_uid="1.2.840.113619.2.55.3.279720729.759.1727915279.278"
).first()
_imp = (
    RTStructureFileImport.objects.filter(
        deidentified_series_instance_uid=_ds,
        reidentified_rt_structure_file_path__isnull=False,
    )
    .order_by("-id")
    .first()
)
if _imp:
    _imp.date_contour_reviewed = _date.today()
    _imp.assessor_name = "Documentation Assessor"
    _imp.overall_rating = 8
    _imp.contour_modification_time_required = 15
    _imp.save()
    for _vol, _mod in (("Bladder", ContourModificationChoices.MINOR_MODIFICATION),
                       ("PTV_TOTAL", ContourModificationChoices.NO_MODIFICATION)):
        RTStructureFileVOIData.objects.get_or_create(
            rt_structure_file_import=_imp,
            volume_name=_vol,
            defaults={
                "contour_modification": _mod,
                "contour_modification_comments": "Documentation sample rating.",
            },
        )
    print("viewer rating state: set on import", str(_imp.id)[:8])
else:
    print("viewer rating state: SKIPPED (no reidentified import for series)")
