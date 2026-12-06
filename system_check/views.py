from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import render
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
    return render(request, "system_check/system_check.html", {"data": run_all_checks()})


@login_required
def system_check_api(request):
    return JsonResponse(run_all_checks())
