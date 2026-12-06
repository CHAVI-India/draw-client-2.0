"""Capture help-center screenshots from a running DRAW dev instance.

Usage:
    # 1) ensure the app is running:  ./venv/bin/python manage.py runserver 127.0.0.1:8932
    # 2) (re)create fixture data:    ./venv/bin/python manage.py shell < capture_setup.sql  (or see README)
    # 3) ./venv/bin/python docs/help/img/capture.py [--base URL] [--only name1,name2]

Env/args:
    --base   base URL (default http://127.0.0.1:8932)
    --only   comma-separated capture names to run (default: all)

Captures are written next to this file (docs/help/img/<name>).
Screenshots may contain synthetic fixture data and real dev patient names;
mask identifiers before publishing externally (see README in this directory).
"""
import argparse
import sys
import tempfile
from pathlib import Path

from playwright.sync_api import sync_playwright

# ---------------------------------------------------------------------------
# Fixture data (dev DB) — created by the setup script in the Task 7 plan
PATIENT_UUID = "3b093098-e581-4f91-afe5-48482e19c05e"          # DAS^PRAMOD KUMAR
SERIES_UID = "1.2.840.113619.2.55.3.279720729.759.1727915279.278"
GYN_TEMPLATE_UUID = "a4a772ee-e872-4326-a7b8-0627b736228d"     # has 3-rule pipeline
PROSTATE_TEMPLATE_UUID = "450058ba-a0fd-45e0-9756-9fb832269650"
RULEGROUP_UUID = "0e952a0d-05b5-4be3-aed7-551b24afc47a"
RBS_PIPELINE_UUID = "cb7fb50e-7ee6-4e44-99b8-2723af2951d6"
RBS_JOB_UUID = "28a11bcd-72f6-48fc-bd74-c4972e4b661b"
COMPARISON_ID = "1"
REMOTE_NODE_ID = "1"
SAMPLE_PATIENT_SEARCH = "DAS"
# Completed C-FIND (node 7, C-MOVE-capable) with a mix of retrieved /
# not-yet-retrieved results — used for the query-results screenshot (filter
# bar, bulk selection, Retrieved badges).
QUERY_RESULTS_ID = "af364fac-402f-4ee4-a5d6-229210f70569"

SAMPLE_ECLIPSE_XML = """<?xml version="1.0" encoding="UTF-8"?>
<StructureTemplate ID="DocSample">
  <Preview ID="Preview1" Diagnosis="Prostate" TreatmentSite="Prostate"
           Description="Sample structure template for documentation screenshots"
           Type="StructureTemplate"/>
  <Structure ID="Prostate">
    <Identification><VolumeType>ORGAN</VolumeType></Identification>
    <ColorAndStyle>Segment - Cyan</ColorAndStyle>
  </Structure>
  <Structure ID="Bladder">
    <Identification><VolumeType>ORGAN</VolumeType></Identification>
    <ColorAndStyle>Segment - Red</ColorAndStyle>
  </Structure>
  <Structure ID="LSpI">
    <Identification><VolumeType>ORGAN</VolumeType></Identification>
    <ColorAndStyle>Segment - Yellow</ColorAndStyle>
  </Structure>
</StructureTemplate>
"""


def shot(pg, out, name, full=False, settle=1.2):
    """Wait for network to quiet down, then screenshot."""
    try:
        pg.wait_for_load_state("networkidle", timeout=8000)
    except Exception:
        pass
    pg.wait_for_timeout(int(settle * 1000))
    path = out / name
    pg.screenshot(path=str(path), full_page=full)
    print(f"  OK  {name}")


def login(pg, base):
    pg.goto(base + "/accounts/login/")
    pg.fill('input[type=email], input[name=email], input[type=text]', "docs_capture")
    pg.fill('input[type=password]', "docs_capture_pw")
    pg.click('button[type=submit], input[type=submit]')
    pg.wait_for_load_state("domcontentloaded")


def capture_patient_list(pg, base, out):
    pg.goto(base + "/dicom/patients/")
    shot(pg, out, "patient-list.png", full=True)


def capture_patient_details(pg, base, out):
    pg.goto(base + f"/dicom/patient/{PATIENT_UUID}/")
    shot(pg, out, "patient-details.png", full=True)
    # Series section
    loc = pg.locator("text=Series #1").first
    if loc.count():
        loc.scroll_into_view_if_needed()
        pg.wait_for_timeout(600)
        shot(pg, out, "patient-details-series.png", settle=0.8)
    # RT structures tab/section
    rt = pg.get_by_text("RT Structure Sets", exact=False).first
    if rt.count():
        rt.scroll_into_view_if_needed()
        pg.wait_for_timeout(600)
        shot(pg, out, "patient-rt-structures.png", settle=0.8)


def capture_viewer(pg, base, out):
    # discover the rt-structure id from the RT structure list page
    pg.goto(base + f"/dicom/rt-structures/{SERIES_UID}/")
    link = pg.locator("a[href*='/dicom/dicom-viewer/']").first
    if not link.count():
        raise RuntimeError("no viewer link found on rt-structure list")
    viewer_url = link.evaluate("el => el.href")
    pg.goto(viewer_url)
    # wait for slice rendering (canvas/img) up to 90s
    try:
        pg.wait_for_selector("canvas, img[src*='slice']", timeout=90000)
    except Exception:
        pass
    pg.wait_for_timeout(3000)
    shot(pg, out, "viewer-slices.png", settle=1.5)
    # structures panel (visible by default; select one structure to show the overlay)
    pg.get_by_text("RT Structures & Quality Rating").first.scroll_into_view_if_needed()
    pg.wait_for_timeout(800)
    bladder = pg.get_by_text("Bladder", exact=True).first
    if bladder.count():
        bladder.click(timeout=5000)
        pg.wait_for_timeout(2000)
    shot(pg, out, "viewer-structures.png", settle=1.0)
    # rating UI: overall form appears once a structure is selected
    pg.wait_for_selector("#overall-rating-section:not([style*='none'])", timeout=10000)
    pg.locator("#overall-rating-section").scroll_into_view_if_needed()
    pg.wait_for_timeout(800)
    shot(pg, out, "viewer-rating-overall-form.png", settle=0.8)
    # per-structure rating: expand the Bladder entry via its chevron toggle button
    row = pg.locator('div:has(> label:text-is("Bladder"))').first
    if row.count():
        row.locator('button[title="Toggle rating form"]').first.click(timeout=5000)
        pg.wait_for_timeout(800)
        pg.locator("#rating-section-Bladder").scroll_into_view_if_needed()
        shot(pg, out, "viewer-rating-per-structure.png", settle=0.8)


def capture_processing(pg, base, out):
    pg.goto(base + "/dicom/series-status/")
    shot(pg, out, "processing-series-status.png", full=True)
    # filtered
    box = pg.locator('input[placeholder*="patient name" i]').first
    if box.count():
        box.fill(SAMPLE_PATIENT_SEARCH)
        box.press("Enter")
        pg.wait_for_timeout(1500)
        shot(pg, out, "processing-series-status-filtered.png", full=True)
    # export dialog
    pg.goto(base + "/dicom/series-status/")
    try:
        pg.locator("input[type=checkbox]").first.check(timeout=5000)
        pg.wait_for_timeout(500)
        pg.click("#export-dicom-btn", timeout=5000)
        pg.wait_for_timeout(2500)
        shot(pg, out, "processing-export-dialog.png", settle=1.0)
    except Exception as e:
        print(f"  WARN processing-export-dialog: {str(e)[:80]}")


def capture_templates(pg, base, out):
    pg.goto(base + "/dicom/templates/")
    shot(pg, out, "template-list.png", full=True)
    pg.goto(base + f"/dicom/templates/{PROSTATE_TEMPLATE_UUID}/")
    shot(pg, out, "template-detail.png", full=True)


def capture_template_pipeline(pg, base, out):
    pg.goto(base + f"/dicom/template-pipeline/{GYN_TEMPLATE_UUID}/")
    pg.wait_for_timeout(2500)
    shot(pg, out, "template-pipeline-editor.png", full=True)


def capture_wizard(pg, base, out):
    # step 1
    pg.goto(base + f"/dicom/xml-template-wizard/start/?template={GYN_TEMPLATE_UUID}")
    shot(pg, out, "wizard-step1-upload.png", full=True)
    # upload sample xml -> step 2
    xml_path = Path(tempfile.mkdtemp()) / "sample.xml"
    xml_path.write_text(SAMPLE_ECLIPSE_XML, encoding="utf-8")
    pg.set_input_files('input[type=file]', str(xml_path))
    pg.wait_for_timeout(800)
    pg.click('button[type=submit], input[type=submit]', timeout=8000)
    pg.wait_for_load_state("domcontentloaded")
    pg.wait_for_timeout(2000)
    if "wizard/map" in pg.url or "Step 2" in (pg.title() or "") or pg.get_by_text("Map XML Structures").count():
        shot(pg, out, "wizard-step2-map.png", full=True)
        # proceed to review (the "Review & Save" text is also the step-3
        # progress-bar label, so target the button by its exact name)
        btn = pg.get_by_role("button", name="Next: Review Mappings")
        if btn.count():
            btn.click(timeout=8000)
            pg.wait_for_load_state("domcontentloaded")
            pg.wait_for_timeout(1500)
            shot(pg, out, "wizard-step3-review.png", full=True)
    else:
        print(f"  WARN wizard step2 not reached: {pg.url}")
        shot(pg, out, "wizard-step2-map.png", full=True)


def capture_rulegroups(pg, base, out):
    pg.goto(base + "/dicom/rulesets/")
    shot(pg, out, "rulegroup-list.png", full=True)
    pg.goto(base + f"/dicom/rulegroups/{RULEGROUP_UUID}/")
    shot(pg, out, "rulegroup-detail.png", full=True)


def capture_rbs(pg, base, out):
    pg.goto(base + "/rule-based-segmentation/pipelines/")
    shot(pg, out, "rbs-pipeline-list.png", full=True)
    pg.goto(base + f"/rule-based-segmentation/pipelines/{RBS_PIPELINE_UUID}/edit/")
    pg.wait_for_timeout(2000)
    shot(pg, out, "rbs-pipeline-form.png", full=True)
    pg.goto(base + f"/rule-based-segmentation/pipelines/{RBS_PIPELINE_UUID}/run/")
    pg.wait_for_timeout(1500)
    shot(pg, out, "rbs-job-create.png", full=True)
    pg.goto(base + f"/rule-based-segmentation/jobs/{RBS_JOB_UUID}/")
    pg.wait_for_timeout(1500)
    shot(pg, out, "rbs-job-status.png", full=True)


def capture_overlap(pg, base, out):
    pg.goto(base + "/spatial-overlap/compare-reference/")
    shot(pg, out, "overlap-compare-step1.png", full=True)
    try:
        pg.locator("input[type=radio]").first.check(timeout=5000)
        pg.wait_for_timeout(500)
        nxt = pg.get_by_text("Continue to RT Structure Selection", exact=False).first
        if nxt.count():
            nxt.click(timeout=8000)
        else:
            pg.click('button[type=submit], input[type=submit]', timeout=8000)
        pg.wait_for_load_state("domcontentloaded")
        pg.wait_for_timeout(1500)
        shot(pg, out, "overlap-compare-step2.png", full=True)
    except Exception as e:
        print(f"  WARN overlap step2: {str(e)[:80]}")
    pg.goto(base + f"/spatial-overlap/comparison/{COMPARISON_ID}/")
    pg.wait_for_timeout(1500)
    # viewport shots (page is very tall due to per-slice tables)
    shot(pg, out, "overlap-comparison-detail.png", full=False, settle=1.0)
    metrics = pg.get_by_text("Spatial Overlap Metrics", exact=False).first
    if metrics.count():
        metrics.scroll_into_view_if_needed()
        shot(pg, out, "overlap-comparison-metrics.png", full=False, settle=1.0)
    pg.goto(base + "/spatial-overlap/all-metrics/")
    shot(pg, out, "overlap-all-metrics.png", full=True)


def capture_ratings(pg, base, out):
    pg.goto(base + "/dicom/rt-structure-ratings/")
    shot(pg, out, "ratings-list.png", full=True)
    pg.goto(base + f"/dicom/rate-contour/{SERIES_UID}/")
    pg.wait_for_timeout(1000)
    shot(pg, out, "ratings-standalone-form.png", full=True)


def capture_dicom_server(pg, base, out):
    pg.goto(base + "/dicom-server/")
    shot(pg, out, "dicom-server-dashboard.png", full=True)
    pg.goto(base + "/dicom-server/config/")
    shot(pg, out, "dicom-server-config.png", full=True)
    pg.goto(base + "/dicom-server/ae-titles/")
    shot(pg, out, "dicom-server-ae-titles.png", full=True)


def capture_qr(pg, base, out):
    pg.goto(base + "/dicom-server/qr/nodes/")
    shot(pg, out, "qr-nodes.png", full=True)
    pg.goto(base + "/dicom-server/qr/query/")
    pg.wait_for_timeout(1200)
    shot(pg, out, "qr-query.png", full=True)
    pg.goto(base + "/dicom-server/qr/retrieve/jobs/")
    shot(pg, out, "qr-retrieve-jobs.png", full=True)
    pg.goto(base + f"/dicom-server/qr/nodes/{REMOTE_NODE_ID}/send/")
    pg.wait_for_timeout(1200)
    shot(pg, out, "qr-cstore-push.png", full=True)


def capture_query_results(pg, base, out):
    """Query-results page: search/filter bar, bulk selection, Retrieved badges."""
    pg.goto(base + f"/dicom-server/qr/query/{QUERY_RESULTS_ID}/results/")
    pg.wait_for_timeout(1200)
    # Select two not-yet-retrieved results so the bulk bar shows "N selected"
    # and the Retrieve-selected buttons are enabled.
    boxes = pg.locator(".result-select:not(:disabled)")
    for i in range(min(2, boxes.count())):
        boxes.nth(i).check()
        pg.wait_for_timeout(250)
    shot(pg, out, "qr-query-results.png", full=True)


def capture_system_check(pg, base, out):
    """The System Check page (server-side probes run during the request)."""
    pg.goto(base + "/system-check/")
    shot(pg, out, "system-check.png", full=True, settle=1.5)


def capture_misc(pg, base, out):
    pg.goto(base + "/dicom/statistics/")
    shot(pg, out, "stats-dashboard.png", full=True)
    pg.goto(base + "/logs/")
    pg.wait_for_timeout(1500)
    shot(pg, out, "logs-console.png", full=True)
    pg.goto(base + "/")
    shot(pg, out, "navbar-help.png", settle=1.0)


CAPTURES = {
    "patient": capture_patient_list,
    "patient-details": capture_patient_details,
    "viewer": capture_viewer,
    "processing": capture_processing,
    "templates": capture_templates,
    "template-pipeline": capture_template_pipeline,
    "wizard": capture_wizard,
    "rulegroups": capture_rulegroups,
    "rbs": capture_rbs,
    "overlap": capture_overlap,
    "ratings": capture_ratings,
    "dicom-server": capture_dicom_server,
    "qr": capture_qr,
    "query-results": capture_query_results,
    "system-check": capture_system_check,
    "misc": capture_misc,
}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8932")
    ap.add_argument("--only", default="")
    args = ap.parse_args()
    only = {s for s in args.only.split(",") if s}
    out = Path(__file__).parent

    with sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page(viewport={"width": 1440, "height": 900})
        login(pg, args.base)
        failures = []
        for name, fn in CAPTURES.items():
            if only and name not in only:
                continue
            print(f"capturing {name} …")
            try:
                fn(pg, args.base, out)
            except Exception as e:
                failures.append((name, str(e)[:120]))
                print(f"  FAIL {name}: {str(e)[:120]}")
        b.close()
    if failures:
        print(f"\n{len(failures)} capture(s) failed: {[f[0] for f in failures]}")
        sys.exit(1)
    print("\nall captures done")


if __name__ == "__main__":
    main()
