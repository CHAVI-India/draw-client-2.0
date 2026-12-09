from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone

from . import probes


def run_all_checks():
    sections = []
    counts = {"ok": 0, "warn": 0, "fail": 0, "unknown": 0}
    for probe in probes.SECTIONS:
        try:
            section = probe()
        except Exception as e:  # noqa: BLE001 — one broken probe must not kill the page
            section = {
                "title": getattr(probe, "section_title", probe.__name__),
                "items": [{
                    "name": "Probe error",
                    "status": "fail",
                    "detail": f"{probe.__name__} raised: {e}",
                    "value": None,
                    "as_of_text": None,
                }],
            }
        sections.append(section)
        for it in section["items"]:
            counts[it["status"]] += 1
    overall = "fail" if counts["fail"] else ("warn" if counts["warn"] else "ok")
    now = timezone.now()
    return {
        "overall": overall,
        "counts": counts,
        "generated_at": now.isoformat(),
        "generated_at_text": "checked just now",
        "sections": sections,
    }


@login_required
def system_check_page(request):
    data = run_all_checks()
    context = {"data": data}
    # On-demand liveness-test endpoints (button in the page header). The probe
    # itself stays read-only; these URLs only let the button *trigger* a run.
    # The local C-STORE self-test only makes sense when the service (listener)
    # is enabled, so the button is gated on that.
    from dicom_server.models import DicomServerConfig
    try:
        cfg = DicomServerConfig.objects.filter(pk=1).first()
        context["dicom_service_enabled"] = bool(cfg and cfg.service_enabled)
    except Exception:  # noqa: BLE001
        context["dicom_service_enabled"] = False
    try:
        context["liveness_run_url"] = reverse("dicom_server:liveness_test_run")
        context["selftest_status_base"] = reverse(
            "dicom_server:selftest_status", args=[0]
        ).split("/0/")[0]
        context["connection_status_base"] = reverse(
            "dicom_server:connection_test_status", args=[0]
        ).split("/0/")[0]
    except Exception:  # noqa: BLE001 — URL missing should not break the page
        pass
    return render(request, "system_check/system_check.html", context)


@login_required
def system_check_api(request):
    return JsonResponse(run_all_checks())
