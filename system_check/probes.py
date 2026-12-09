"""
Read-only probes for the System Check UI.

Each probe returns a section dict:
    {"title": str, "items": [{"name", "status", "detail", "value", "as_of_text"}]}
where status is one of "ok" | "warn" | "fail" | "unknown".

Probes answer "is it enabled / when did it last run / is the dependency
reachable" — they do NOT report whether a task is currently running.
The only external side effect is one GET to the DRAW API /api/health
endpoint (the same request task 4 makes before every transfer).
"""
import logging
import os
import socket
from datetime import timedelta
from urllib.parse import urlparse

from django.conf import settings
from django.db import connections
from django.utils import timezone
from django.utils.timesince import timesince

logger = logging.getLogger(__name__)

OK = "ok"
WARN = "warn"
FAIL = "fail"
UNKNOWN = "unknown"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def item(name, status, detail="", value=None, as_of=None):
    return {
        "name": name,
        "status": status,
        "detail": detail,
        "value": value,
        "as_of_text": f"{timesince(as_of, timezone.now())} ago" if as_of else None,
    }


def fmt_duration(start, end):
    if not start or not end:
        return "?"
    secs = int((end - start).total_seconds())
    if secs < 60:
        return f"{secs}s"
    return f"{secs // 60}m {secs % 60}s"


def latest_result(task_name):
    """Newest django_celery_results.TaskResult row for a task name."""
    from django_celery_results.models import TaskResult
    return (
        TaskResult.objects.filter(task_name=task_name)
        .order_by("-date_created")
        .values("status", "date_created", "date_started", "date_done",
                "worker", "result", "traceback")
        .first()
    )


def named_results_exist():
    """True once results are stored with task_name (CELERY_RESULT_EXTENDED).

    Without it every TaskResult row has task_name=NULL and per-task
    last-run tracking is impossible — the probes must say so explicitly
    instead of implying the worker is broken.
    """
    from django_celery_results.models import TaskResult
    return TaskResult.objects.filter(task_name__isnull=False).exists()


def _embedded_pipeline_error(result):
    """Chain A/B tasks return dicts that are SUCCESS at the Celery level but
    carry pipeline failures inside. Returns (status, detail) or None."""
    if not isinstance(result, dict):
        return None
    if result.get("error"):
        return FAIL, f"reported error: {str(result['error'])[:200]}"
    s = result.get("status")
    if s == "error":
        return FAIL, f"pipeline error: {str(result.get('message'))[:200]}"
    if s == "partial":
        return WARN, f"partial: {str(result.get('message'))[:200]}"
    if s == "skipped":
        return WARN, "skipped (pipeline lock was held)"
    return None


def evaluate_result_row(row, warn_seconds):
    """Turn a TaskResult row into (status, detail, as_of, value)."""
    now = timezone.now()
    if row["status"] == "SUCCESS":
        status, detail = OK, "completed"
        embedded = _embedded_pipeline_error(row["result"])
        if embedded:
            status, detail = embedded
        return (status, detail, row["date_done"],
                f"SUCCESS in {fmt_duration(row['date_created'], row['date_done'])}")
    if row["status"] == "FAILURE":
        lines = [l.strip() for l in (row.get("traceback") or "").strip().splitlines() if l.strip()]
        err = lines[-1][:200] if lines else "task failed"
        return (FAIL, f"failed — {err}", row["date_done"] or row["date_created"],
                f"FAILURE ({row.get('worker') or 'unknown worker'})")
    # PENDING / RECEIVED / STARTED / RETRY / PROGRESS
    started = row["date_started"] or row["date_created"]
    if now - started > timedelta(seconds=warn_seconds * 2):
        return (WARN,
                f"still {row['status']} for {timesince(started, now)} — may be stuck or lost",
                started, row["status"])
    return (OK, f"currently {row['status']} (started {timesince(started, now)} ago)",
            started, row["status"])


def _tcp_ok(host, port, timeout=3):
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


# ---------------------------------------------------------------------------
# Expected periodic (beat) tasks
# ---------------------------------------------------------------------------
# "warn_seconds" = how old PeriodicTask.last_run_at may be before we flag it.
# "no_result" = task uses ignore_result=True, so no TaskResult row is written.

EXPECTED_PERIODIC = [
    {"task": "dicom_handler.run_chain_a_export_pipeline",
     "label": "Chain A — DICOM export pipeline",
     "cadence": "every 10 min", "warn_seconds": 30 * 60},
    {"task": "dicom_handler.run_chain_b_pipeline",
     "label": "Chain B — DICOM import pipeline",
     "cadence": "every 3 min", "warn_seconds": 15 * 60},
    {"task": "dicom_handler.cleanup_backend",
     "label": "Backend cleanup",
     "cadence": "every 6 hours", "warn_seconds": 8 * 3600},
    {"task": "dicom_handler.gather_statistics",
     "label": "Gather statistics",
     "cadence": "every 30 min", "warn_seconds": 60 * 60},
    {"task": "rule_based_segmentation.reap_stuck_jobs",
     "label": "Reap stuck segmentation jobs",
     "cadence": "every 5 min", "warn_seconds": 15 * 60},
    {"task": "dicom_server.tasks.check_storage_limits_periodic",
     "label": "Storage usage refresh",
     "cadence": "every 10 min", "warn_seconds": 30 * 60, "no_result": True},
    {"task": "dicom_server.tasks.cleanup_expired_job_rows",
     "label": "Prune old job-history rows",
     "cadence": "daily at 02:30", "warn_seconds": 25 * 3600, "no_result": True},
]


def probe_periodic_tasks():
    from django_celery_beat.models import PeriodicTask

    now = timezone.now()
    items = []
    pts = {
        p.task: p
        for p in PeriodicTask.objects.filter(task__in=[e["task"] for e in EXPECTED_PERIODIC])
    }
    named = named_results_exist()
    for exp in EXPECTED_PERIODIC:
        task, label = exp["task"], exp["label"]
        pt = pts.get(task)
        if pt is None:
            items.append(item(
                label, FAIL,
                "Not scheduled — no PeriodicTask row exists, so beat will never "
                "dispatch this task. Check the beat schedule in Django admin.",
                as_of=None))
            continue
        if not pt.enabled:
            items.append(item(
                label, FAIL, "Scheduled but disabled in the beat schedule.",
                as_of=pt.last_run_at))
            continue

        # Enabled: check dispatch freshness.
        status, detail = OK, f"Enabled — {exp['cadence']}."
        if pt.last_run_at is None:
            status, detail = WARN, "Enabled but never dispatched (last_run_at is null)."
        elif now - pt.last_run_at > timedelta(seconds=exp["warn_seconds"]):
            status = WARN
            detail = (f"Last dispatched {timesince(pt.last_run_at, now)} ago "
                      f"(expected {exp['cadence']}).")

        as_of = pt.last_run_at
        # Worker-side result (skip ignore_result tasks).
        if not exp.get("no_result"):
            row = latest_result(task)
            if row is None:
                if pt.last_run_at is not None:
                    if named:
                        status, detail = WARN, detail + " No result recorded for this task — it may have never completed, or results were cleaned."
                    else:
                        status, detail = WARN, detail + (" Results are being stored without task names — "
                                                         "set CELERY_RESULT_EXTENDED=True and restart the worker "
                                                         "to track last runs per task.")
                as_of = pt.last_run_at
            else:
                r_status, r_detail, r_asof, r_value = evaluate_result_row(row, exp["warn_seconds"])
                if r_status == FAIL:
                    status, detail, as_of = FAIL, r_detail, r_asof
                elif r_status == WARN:
                    detail = f"{detail} {r_detail}"
                    as_of = r_asof
                else:
                    as_of = r_asof

        items.append(item(label, status, detail, as_of=as_of))

    return {"title": "Periodic tasks (Celery Beat)", "items": items}


# ---------------------------------------------------------------------------
# Chains A / B — last runs per step
# ---------------------------------------------------------------------------

CHAIN_A_STEPS = [
    ("Orchestrator — run Chain A", "dicom_handler.run_chain_a_export_pipeline"),
    ("Task 1 — Read DICOM from storage", "dicom_handler.task1_read_dicom_from_storage"),
    ("Task 2 — Match autosegmentation template", "dicom_handler.task2_match_autosegmentation_template"),
    ("Task 3 — Deidentify series", "dicom_handler.task3_deidentify_series"),
    ("Task 4 — Export series to DRAW API", "dicom_handler.task4_export_series_to_api"),
]

CHAIN_B_STEPS = [
    ("Orchestrator — run Chain B", "dicom_handler.run_chain_b_pipeline"),
    ("Task 1 — Poll and retrieve RTStruct", "dicom_handler.task1_poll_and_retrieve_rtstruct"),
    ("Task 2 — Reidentify RTStruct", "dicom_handler.task2_reidentify_rtstruct"),
]


def _probe_chain(steps, warn_seconds):
    named = named_results_exist()
    items = []
    for label, task in steps:
        row = latest_result(task)
        if row is None:
            if named:
                items.append(item(label, WARN, "No run recorded — this task may never have completed."))
            else:
                items.append(item(label, WARN, "Last run unknown — results are stored without task names (enable CELERY_RESULT_EXTENDED and restart the worker)."))
            continue
        status, detail, as_of, value = evaluate_result_row(row, warn_seconds)
        items.append(item(label, status, detail, value=value, as_of=as_of))
    return items


def probe_chain_a():
    return {"title": "Chain A — DICOM export (last runs)", "items": _probe_chain(CHAIN_A_STEPS, 30 * 60)}


def probe_chain_b():
    return {"title": "Chain B — DICOM import (last runs)", "items": _probe_chain(CHAIN_B_STEPS, 15 * 60)}


# ---------------------------------------------------------------------------
# Services
# ---------------------------------------------------------------------------

def probe_services():
    from dicom_handler.models import SystemConfiguration
    from dicom_server.models import DicomServerConfig, DicomServiceStatus, DicomSelfTest

    now = timezone.now()
    items = []

    # Postgres
    try:
        with connections["default"].cursor() as cur:
            cur.execute("SELECT 1")
        items.append(item("PostgreSQL", OK, "Reachable."))
    except Exception as e:  # noqa: BLE001
        items.append(item("PostgreSQL", FAIL, f"Unreachable: {e}"))

    # RabbitMQ (Celery broker)
    url = settings.CELERY_BROKER_URL or "amqp://localhost:5672"
    parsed = urlparse(url)
    host = parsed.hostname or "localhost"
    port = parsed.port or 5672
    rabbit_ok = _tcp_ok(host, port)
    items.append(item(
        "RabbitMQ (broker)",
        OK if rabbit_ok else FAIL,
        f"amqp://{host}:{port}" + (" — reachable." if rabbit_ok else " — unreachable.")))

    # Memcached
    location = (settings.CACHES.get("default") or {}).get("LOCATION", "127.0.0.1:11211")
    m_host, _, m_port = location.partition(":")
    m_port = int(m_port or 11211)
    cache_ok = _tcp_ok(m_host, m_port)
    items.append(item("Memcached (cache/sessions)", OK if cache_ok else FAIL,
                      f"{m_host}:{m_port} — " + ("reachable." if cache_ok else "unreachable.")))

    # Celery worker — two signals:
    # 1) Control-plane RPC through the shared broker: the web process opens a
    #    short-lived AMQP connection (same RABBITMQ_URL as the worker) and
    #    asks the worker's control queue for a pong. In a dockerised
    #    deployment this works because all containers share the broker.
    # 2) Execution evidence: TaskResult rows written BY the worker
    #    (STARTED/SUCCESS/FAILURE/RETRY). A live system produces one within
    #    the shortest beat interval (Chain B: 3 min), so this proves the
    #    worker is actually executing, not merely reachable.
    from django.db.models import Max, Q
    from django_celery_beat.models import PeriodicTask
    from django_celery_results.models import TaskResult

    recent_exec = TaskResult.objects.filter(
        Q(date_done__gte=now - timedelta(minutes=15))
        | Q(status="STARTED", date_started__gte=now - timedelta(minutes=30))
    ).exists()

    try:
        from draw_client.celery import app
        pings = app.control.inspect(timeout=4).ping() or {}
        hostnames = sorted({n.split("@")[-1] for n in pings})
        if pings:
            items.append(item("Celery worker", OK,
                              f"{len(pings)} worker(s) responding on the broker: {', '.join(hostnames)}"))
        elif recent_exec:
            items.append(item("Celery worker", WARN,
                              "No control-plane response, but task executions were recorded "
                              "recently — the broker control path may be misconfigured."))
        else:
            items.append(item("Celery worker", FAIL,
                              "No worker responded to ping and no recent task executions recorded "
                              "— the worker appears down."))
    except Exception as e:  # noqa: BLE001
        if recent_exec:
            items.append(item("Celery worker", WARN,
                              f"Could not query the broker ({e}); recent executions recorded, "
                              "worker probably up."))
        else:
            items.append(item("Celery worker", UNKNOWN,
                              f"Could not query the broker: {e}"))

    # Celery beat — beat does not answer control commands (and has no
    # beat_heartbeat in Celery 5.x), so the shared Postgres is the source of
    # truth: the django_celery_beat DatabaseScheduler bumps
    # PeriodicTask.last_run_at on every dispatch.
    max_last = PeriodicTask.objects.exclude(last_run_at__isnull=True).aggregate(
        m=Max("last_run_at"))["m"]
    if max_last is None:
        items.append(item("Celery beat", WARN,
                          "No dispatch has ever been recorded — beat may never have run."))
    else:
        age = now - max_last
        if age > timedelta(minutes=30):
            items.append(item("Celery beat", FAIL,
                              f"No dispatch recorded for {timesince(max_last, now)} — beat appears down.",
                              as_of=max_last))
        elif age > timedelta(minutes=10):
            items.append(item("Celery beat", WARN,
                              f"No dispatch recorded for {timesince(max_last, now)} — beat may be lagging.",
                              as_of=max_last))
        else:
            items.append(item("Celery beat", OK,
                              f"Dispatching (most recent {timesince(max_last, now)} ago).",
                              as_of=max_last))

    # DICOM SCP process
    try:
        cfg, _ = DicomServerConfig.objects.get_or_create(pk=1)
        st, _ = DicomServiceStatus.objects.get_or_create(pk=1)
        fresh = st.is_heartbeat_fresh
        if cfg.service_enabled and fresh:
            if st.last_heartbeat_at:
                hb_text = f"heartbeat {timesince(st.last_heartbeat_at, now)} ago"
                hb_asof = st.last_heartbeat_at
            else:
                hb_text = "no heartbeat recorded yet"
                hb_asof = None
            items.append(item("DICOM SCP service", OK,
                              f"Running (AE {cfg.ae_title} on port {cfg.port}); "
                              f"{hb_text}.",
                              as_of=hb_asof))
        elif cfg.service_enabled and not fresh:
            last = st.last_heartbeat_at
            items.append(item("DICOM SCP service", FAIL,
                              "Enabled but no recent heartbeat — the dicom-scp process appears down.",
                              as_of=last))
        elif not cfg.service_enabled and fresh:
            items.append(item("DICOM SCP service", WARN,
                              "Service is disabled, but a recent heartbeat was received.",
                              as_of=st.last_heartbeat_at))
        else:
            items.append(item("DICOM SCP service", OK,
                              "Stopped (service disabled in configuration)."))
    except Exception as e:  # noqa: BLE001
        items.append(item("DICOM SCP service", UNKNOWN, f"Check failed: {e}"))

    # DICOM SCP C-STORE self-test — the on-demand test that actually proves the
    # service *stores* a study (the heartbeat above only proves the process is
    # alive). Read-only here: it just displays the latest recorded result and
    # never triggers a run (that is an explicit action on the DICOM page).
    try:
        st_selftest = DicomSelfTest.objects.order_by("-created_at").first()
        if st_selftest is None:
            items.append(item(
                "DICOM SCP C-STORE self-test", UNKNOWN,
                "No self-test run yet — trigger it on-demand from the DICOM "
                "server page. It C-STOREs a tiny synthetic object to prove the "
                "service stores a study.",
            ))
        elif st_selftest.status in ("pending", "in_progress"):
            items.append(item(
                "DICOM SCP C-STORE self-test", WARN,
                f"Self-test currently {st_selftest.status} — not yet complete.",
                as_of=st_selftest.checked_at or st_selftest.created_at,
            ))
        elif st_selftest.status == "success":
            latency = f" in {st_selftest.latency_ms} ms" if st_selftest.latency_ms is not None else ""
            items.append(item(
                "DICOM SCP C-STORE self-test", OK,
                f"Last C-STORE self-test succeeded{latency} — the service stores a study.",
                as_of=st_selftest.checked_at,
            ))
        else:
            items.append(item(
                "DICOM SCP C-STORE self-test", FAIL,
                f"Last self-test FAILED: {st_selftest.error or 'unknown'} — "
                "the service may not be accepting C-STOREs.",
                as_of=st_selftest.checked_at or st_selftest.created_at,
            ))
    except Exception as e:  # noqa: BLE001
        items.append(item("DICOM SCP C-STORE self-test", UNKNOWN, f"Check failed: {e}"))

    # DRAW API server (external)
    sc = SystemConfiguration.get_singleton()
    if not sc or not sc.draw_base_url:
        items.append(item("DRAW API server", FAIL,
                          "Not configured — set draw_base_url in System Configuration."))
    else:
        health_url = sc.draw_base_url.rstrip("/") + "/api/health"
        try:
            import requests
            r = requests.get(health_url, timeout=5)
            if r.status_code == 200:
                items.append(item("DRAW API server", OK, f"Reachable (HTTP 200) at {sc.draw_base_url}"))
            elif r.status_code == 503:
                items.append(item("DRAW API server", WARN,
                                  "Up but refusing connections (HTTP 503)."))
            else:
                items.append(item("DRAW API server", FAIL,
                                  f"Unexpected HTTP {r.status_code} from {health_url}"))
        except Exception as e:  # noqa: BLE001
            items.append(item("DRAW API server", FAIL, f"Unreachable: {e}"))
        if sc.draw_bearer_token_validaty:
            if sc.draw_bearer_token_validaty > now:
                items.append(item("DRAW API token", OK,
                                  f"Bearer token valid until {sc.draw_bearer_token_validaty:%Y-%m-%d %H:%M}."))
            else:
                items.append(item("DRAW API token", WARN,
                                  "Bearer token expired — a refresh will be attempted on the next transfer."))
        else:
            items.append(item("DRAW API token", UNKNOWN,
                              "Token expiry not tracked (draw_bearer_token_validaty is null)."))

    return {"title": "Services", "items": items}


# ---------------------------------------------------------------------------
# DICOM server operations
# ---------------------------------------------------------------------------

def probe_dicom_server():
    from dicom_server.models import (DicomPushJob, DicomQuery, DicomRetrieveJob,
                                     DicomServerConfig, DicomServiceStatus,
                                     RemoteDicomNode, DicomConnectionTest)

    now = timezone.now()
    items = []
    cfg, _ = DicomServerConfig.objects.get_or_create(pk=1)
    st, _ = DicomServiceStatus.objects.get_or_create(pk=1)

    # Storage (informational quota — enforcement was removed)
    usage_gb = (cfg.cached_storage_usage_bytes or 0) / 1e9
    quota_gb = cfg.max_storage_size_gb
    if quota_gb and usage_gb > 0.9 * quota_gb:
        items.append(item("Datastore storage", WARN,
                          f"{usage_gb:.1f} GB used of {quota_gb} GB informational quota (>90%).",
                          as_of=cfg.cached_storage_last_updated))
    else:
        items.append(item("Datastore storage", OK,
                          f"{usage_gb:.1f} GB used (quota {quota_gb} GB is informational only).",
                          as_of=cfg.cached_storage_last_updated))

    if st.last_file_received_at:
        items.append(item("Last C-STORE received", OK,
                          f"Total files: {st.total_files_received}, errors: {st.total_errors}.",
                          as_of=st.last_file_received_at))
    else:
        items.append(item("Last C-STORE received", UNKNOWN,
                          "No files received since the service status was initialised."))
    if st.total_errors:
        items.append(item("C-STORE errors", WARN,
                          f"{st.total_errors} cumulative transfer errors."))

    # Remote nodes
    for node in RemoteDicomNode.objects.all().order_by("name"):
        detail = []
        if node.allow_incoming:
            if node.last_incoming_connection:
                detail.append(f"last incoming {timesince(node.last_incoming_connection, now)} ago")
            else:
                detail.append("no incoming connections yet")
        if node.host:
            detail.append(f"outgoing {node.host}:{node.port or 104}")

        # On-demand C-ECHO liveness (latest recorded connection test). Read-only:
        # displays the most recent result; it never triggers a new test.
        node_status = OK if detail else UNKNOWN
        last_test = DicomConnectionTest.objects.filter(node=node).order_by("-created_at").first()
        if last_test is not None:
            if last_test.status == "success":
                when = timesince(last_test.checked_at, now) if last_test.checked_at else ""
                detail.append(f"C-ECHO last succeeded {when}".strip())
            elif last_test.status in ("pending", "in_progress"):
                detail.append(f"C-ECHO currently {last_test.status}")
                node_status = WARN
            else:
                detail.append(f"C-ECHO last FAILED ({last_test.message or 'unknown'})")
                node_status = WARN
        elif node.host and node.outgoing_ae_title:
            detail.append("no C-ECHO run yet")

        items.append(item(f"Remote node: {node.name}", node_status,
                          ", ".join(detail) or "no connectivity configured",
                          as_of=node.last_incoming_connection if node.last_incoming_connection else None))

    # Stuck Q/R jobs (poller stale-claim window is 1800s = 30 min)
    stuck_threshold = now - timedelta(minutes=30)
    active = ["pending", "in_progress"]
    stuck = []
    for model, label in ((DicomQuery, "queries"),
                         (DicomRetrieveJob, "retrieve jobs"),
                         (DicomPushJob, "push jobs")):
        n = model.objects.filter(status__in=active, initiated_at__lt=stuck_threshold).count()
        if n:
            stuck.append(f"{n} {label}")
    if stuck:
        items.append(item("Query/Retrieve jobs", WARN,
                          "Possibly stuck (active >30 min, poller claim window is 30 min): "
                          + ", ".join(stuck) + "."))
    else:
        items.append(item("Query/Retrieve jobs", OK, "No stuck pending/in-progress jobs."))

    return {"title": "DICOM server", "items": items}


# ---------------------------------------------------------------------------
# Rule-based segmentation
# ---------------------------------------------------------------------------

def probe_segmentation():
    from django.db.models import Count
    from rule_based_segmentation.models import SegmentationJob

    now = timezone.now()
    counts = {s: 0 for s in ("PENDING", "STARTED", "SUCCESS", "FAILED")}
    for status, n in SegmentationJob.objects.values("status").annotate(n=Count("id")):
        if status in counts:
            counts[status] = n
    items = [item("Jobs by status", OK,
                  f"PENDING {counts['PENDING']}, STARTED {counts['STARTED']}, "
                  f"SUCCESS {counts['SUCCESS']}, FAILED {counts['FAILED']} (all time)")]

    stale_pending = SegmentationJob.objects.filter(
        status="PENDING", created_at__lt=now - timedelta(minutes=10)).count()
    if stale_pending:
        items.append(item("Stuck PENDING jobs", WARN,
                          f"{stale_pending} job(s) pending >10 min — the reap task (6 min grace) "
                          "should have failed them; check the worker/reap task."))
    stuck_started = SegmentationJob.objects.filter(
        status="STARTED", started_at__lt=now - timedelta(minutes=35)).count()
    if stuck_started:
        items.append(item("Stuck STARTED jobs", WARN,
                          f"{stuck_started} job(s) started >35 min ago — the reap task "
                          "(30 min grace) should have failed them; check the worker/reap task."))

    last_job = (SegmentationJob.objects.exclude(status__in=["PENDING"])
                .order_by("-completed_at").first())
    if last_job:
        items.append(item("Last finished job",
                          OK if last_job.status == "SUCCESS" else WARN,
                          f"{last_job.status} (job {last_job.id})",
                          as_of=last_job.completed_at))
    else:
        items.append(item("Last finished job", UNKNOWN, "No jobs have completed yet."))

    return {"title": "Rule-based segmentation", "items": items}


# ---------------------------------------------------------------------------
# Spatial overlap
# ---------------------------------------------------------------------------

def probe_spatial_overlap():
    from django.db.models import Exists, OuterRef
    from spatial_overlap.models import ComparisonResult, RTStructureFileComparison

    total = RTStructureFileComparison.objects.count()
    with_results = RTStructureFileComparison.objects.annotate(
        has_results=Exists(ComparisonResult.objects.filter(comparison=OuterRef("id")))
    ).filter(has_results=True).count()
    if total == 0:
        items = [item("Comparisons", OK, "No RTStructure comparisons created yet.")]
    else:
        items = [item("Comparisons", OK,
                      f"{total} total, {total - with_results} without computed results.")]
    row = latest_result("spatial_overlap.compute_metrics_bulk")
    if row is None:
        items.append(item("Bulk metrics", UNKNOWN, "No bulk compute run recorded yet."))
    else:
        status, detail, as_of, value = evaluate_result_row(row, 30 * 60)
        items.append(item("Bulk metrics (last run)", status, detail, value=value, as_of=as_of))
    return {"title": "Spatial overlap", "items": items}


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

def probe_configuration():
    from dicom_handler.models import SystemConfiguration
    from dicom_server.models import DicomServerConfig

    items = []
    sc = SystemConfiguration.get_singleton()
    if sc is None:
        items.append(item("SystemConfiguration", FAIL,
                          "Singleton row missing — create it in Django admin."))
        return {"title": "Configuration", "items": items}
    items.append(item("SystemConfiguration", OK, "Singleton present."))

    if sc.draw_base_url:
        items.append(item("DRAW API base URL", OK, sc.draw_base_url))
    else:
        items.append(item("DRAW API base URL", FAIL, "Not set — export/import chains cannot reach the DRAW API."))

    items.append(item("DRAW API client_id",
                      OK if sc.client_id else WARN,
                      "Set." if sc.client_id else "Not set — required for uploads to be attributed to this center."))

    folder = sc.folder_configuration
    if not folder:
        items.append(item("DICOM datastore path", FAIL, "folder_configuration is not set."))
    elif os.path.isdir(folder):
        items.append(item("DICOM datastore path", OK, f"{folder} (exists and is a directory)."))
    else:
        items.append(item("DICOM datastore path", FAIL,
                          f"{folder} does not exist in this container — C-STORE writes and Chain A reads will fail."))

    if sc.data_pull_start_datetime:
        items.append(item("Data pull start datetime", OK,
                          f"Set to {sc.data_pull_start_datetime:%Y-%m-%d %H:%M}."))
    else:
        items.append(item("Data pull start datetime", WARN,
                          "Not set — exports are not date-filtered; every scan of the datastore "
                          "re-processes the full history (checkpointed, but slower)."))

    cfg, _ = DicomServerConfig.objects.get_or_create(pk=1)
    items.append(item("DICOM server config",
                      OK if cfg.service_enabled else WARN,
                      f"service_enabled={cfg.service_enabled}, AE={cfg.ae_title}, port={cfg.port}."
                      + ("" if cfg.service_enabled else " The service is disabled — inbound C-STORE is refused.")))

    try:
        int(os.getenv("DICOM_JOB_RETENTION_DAYS", "90"))
        items.append(item("Job retention (env)", OK,
                          f"DICOM_JOB_RETENTION_DAYS={os.getenv('DICOM_JOB_RETENTION_DAYS', '90')} days."))
    except (TypeError, ValueError):
        items.append(item("Job retention (env)", WARN,
                          "DICOM_JOB_RETENTION_DAYS is not a valid integer — defaulting to 90."))

    return {"title": "Configuration", "items": items}


SECTIONS = [
    probe_periodic_tasks,
    probe_services,
    probe_chain_a,
    probe_chain_b,
    probe_dicom_server,
    probe_segmentation,
    probe_spatial_overlap,
    probe_configuration,
]
