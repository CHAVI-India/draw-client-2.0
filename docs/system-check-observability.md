# System Check / Observability — Task & Service Inventory

Purpose: single source of truth for building a unified "System Check" UI that
verifies the health of all tasks, services, and configuration in this
application and presents the result clearly to the user.

## 1. Application architecture

Django + Celery + standalone DICOM service, deployed via docker-compose:

| Component | Process / container | Role |
|---|---|---|
| Django web | `django-web` (gunicorn, behind nginx :8002) | UI, API, on-demand task dispatch |
| Celery worker | `celery` (prefetch 1, `acks_late`, `reject_on_worker_lost`, concurrency default 2) | Runs all chains and on-demand tasks |
| Celery Beat | `celery-beat` (DatabaseScheduler) | Periodic task dispatch |
| Postgres 17 | `db` (:5433, max_connections 300) | App + Celery results + beat schedule |
| RabbitMQ 3.12 | `rabbitmq` (:5675, mgmt :15675) | Celery broker |
| Memcached | `memcached` (:11212) | Cache + chain locks (DICOM handler) |
| DICOM SCP | `dicom-scp` → `python -m dicom_server.dicom_service` | Standalone process: C-STORE listener (port 11112), Query/Retrieve job poller (idle 1.5s, 2 worker threads, stale-claim 1800s), 30s liveness heartbeat to `DicomServiceStatus.last_heartbeat_at` |
| Nginx | `frontend-proxy` (:8002) | Static + reverse proxy |
| **DRAW API server** | **external** (configured in `SystemConfiguration`) | Autosegmentation + RTStruct source; endpoints: `/api/health`, upload, status, download, notify, token-refresh |

## 2. Celery task inventory

### 2.1 Chain A — DICOM Export (CRITICAL, beat every 10 min)
Orchestrator: `dicom_handler.run_chain_a_export_pipeline` (memcached lock
`dicom_handler:chain_a_lock`, 4h expiry).

| # | Task name | Implementation | Notes |
|---|---|---|---|
| 1 | `dicom_handler.task1_read_dicom_from_storage` | `export_services/task1_read_dicom_from_storage.py` | Reads DICOM from `SystemConfiguration.folder_configuration` (default `/app/datastore`); creates Patient/Study/Series/Instance rows. Soft 9000s / hard 10800s; checkpoint-resume via `task1_checkpoint_*` fields |
| 2 | `dicom_handler.task2_match_autosegmentation_template` | `export_services/task2_...` | Matches series against `AutosegmentationTemplate` rulesets |
| 3 | `dicom_handler.task3_deidentify_series` | `export_services/task3_...` | De-identify, build autoseg template, ZIP files |
| 4 | `dicom_handler.task4_export_series_to_api` | `export_services/task4_...` | Polls DRAW `/api/health` (3×503 → fail), token refresh, upload ZIP + checksum → `task_id`; updates `DICOMFileExport` + `DICOMSeries` status (`PENDING/SENT/FAILED_TRANSFER_TO_DRAW_SERVER`) |

### 2.2 Chain B — DICOM Import (CRITICAL, beat every 3 min)
Orchestrator: `dicom_handler.run_chain_b_pipeline` (memcached lock
`dicom_handler:chain_b_lock`).

| # | Task name | Implementation | Notes |
|---|---|---|---|
| 1 | `dicom_handler.task1_poll_and_retrieve_rtstruct` | `import_services/task1_...` | Polls DRAW status endpoint per `DICOMFileExport` task_id; downloads RTStruct, validates checksum, creates `RTStructureFileImport` |
| 2 | `dicom_handler.task2_reidentify_rtstruct` | `import_services/task2_...` | Re-identify UIDs, write RTStruct back into original series folders |

### 2.3 dicom_handler — other
| Task | Trigger | Notes |
|---|---|---|
| `dicom_handler.cleanup_backend` | beat every 6h | `cache.clear()`, release stale chain locks |
| `dicom_handler.gather_statistics` | beat every 30 min | Key/value `Statistics` rows (dashboard stats) |
| `dicom_handler.prepare_dicom_viewer` | on-demand (viewer) | Progress written to cache; consumed by UI |

### 2.4 dicom_server — event + periodic
| Task | Trigger | Notes |
|---|---|---|
| `dicom_server.tasks.log_dicom_transaction_async` | event (C-STORE) | Writes `DicomTransaction` |
| `dicom_server.tasks.update_service_status_async` | event (C-STORE) | Atomic counters on `DicomServiceStatus` |
| `dicom_server.tasks.update_storage_cache_async` | event (C-STORE) | `cached_storage_usage_bytes` on `DicomServerConfig` |
| `dicom_server.tasks.update_remote_node_connection_async` | event (C-STORE) | `RemoteDicomNode.last_incoming_connection` |
| `dicom_server.tasks.check_storage_limits_periodic` | beat every 10 min (600s) | Filesystem scan of datastore → cached usage stats. **Enforcement removed — quota is informational only** |
| `dicom_server.tasks.cleanup_expired_job_rows` | beat daily 02:30 | Prunes terminal Q/R job rows older than `DICOM_JOB_RETENTION_DAYS` (default 90) |

### 2.5 spatial_overlap
| Task | Trigger | Notes |
|---|---|---|
| `spatial_overlap.compute_metrics_bulk` | on-demand (user) | Computes Dice/other + MDC metrics for RTStructure comparisons; per-item success/error; uses `celery_progress` ProgressRecorder; status endpoint `spatial-overlap/bulk-compute-status/<task_id>/` |

### 2.6 rule_based_segmentation
| Task | Trigger | Notes |
|---|---|---|
| `rule_based_segmentation.prepare_job` | on-demand chain head | Soft 900s / hard 1200s |
| `rule_based_segmentation.run_rule_step` | chain step | Per-rule; soft 600s / hard 900s; idempotent, re-does at most one rule on redelivery |
| `rule_based_segmentation.finalize_job` | chain tail | Soft 600s / hard 900s; pushes output back to source node |
| `rule_based_segmentation.retrieve_rtstruct_for_pipeline` | on-demand | C-MOVE/C-GET of RTStruct + referenced image series from a `RemoteDicomNode`, waits up to 600s, creates a segmentation job; reports `PROGRESS` state |
| `rule_based_segmentation.reap_stuck_jobs` | beat every 5 min | Safety net: RUNNING steps > 1800s → FAILED; non-progressing STARTED jobs > 1800s → FAILED; stale PENDING jobs > 600s → FAILED; removes work dirs of FAILED jobs > 7 days |

## 3. Beat schedule — three conflicting sources (config risk)

1. `draw_client/settings.py::CELERY_BEAT_SCHEDULE` — 5 tasks:
   `backend-cleanup` (6h), `gather-statistics` (30 min — comment wrongly says
   "every 30 hours"), `dicom-export` (10 min), `dicom-import` (3 min),
   `rbs-reap-stuck-jobs` (5 min).
2. `draw_client/celery.py::app.conf.beat_schedule` — 2 tasks:
   `check-storage-limits-every-10-minutes` (600s),
   `cleanup-expired-dicom-job-rows-daily` (02:30).
3. `CELERY_BEAT_SCHEDULER = django_celery_beat DatabaseScheduler` — **the DB
   (`PeriodicTask` rows) is what beat actually dispatches**; the two static
   schedules above are ignored when the DB scheduler is active, and no code
   seeds the DB rows.

➡ System-check implication: enumerate DB `PeriodicTask` rows and diff against
the *expected* set of 7 periodic tasks; flag missing/disabled/mis-scheduled
rows (especially `dicom-export` and `dicom-import`).

## 4. State models usable by a system-check UI

| Model (app) | Fields that answer "is it healthy / when did it last run?" |
|---|---|
| `DicomServiceStatus` (dicom_server) | `is_running`, `last_heartbeat_at` (fresh ≤ 300s; 30s cadence), `total_files_received`, `last_file_received_at`, `total_errors`, `active_connections` |
| `DicomServerConfig` (dicom_server) | `service_enabled`, `cached_storage_usage_bytes`, `cached_storage_last_updated`, `max_storage_size_gb` (informational), `ae_title`/`port` |
| `RemoteDicomNode` (dicom_server) | `allow_incoming`, `last_incoming_connection`, C-MOVE/C-GET/C-FIND flags, host/port |
| `DicomQuery` / `DicomRetrieveJob` / `DicomPushJob` / `DicomConnectionTest` (dicom_server) | status + timestamps; detect stuck pending/in-progress rows vs. the 1800s stale-claim window |
| `SystemConfiguration` (dicom_handler) | `draw_base_url` + endpoints, token validity (`draw_bearer_token_validaty` vs now), `folder_configuration` exists?, `data_pull_start_datetime`, task1 checkpoint fields |
| `DICOMFileExport` + `DICOMSeries` (dicom_handler) | transfer status pipeline `PENDING → SENT → FAILED`; counts by status, oldest pending |
| `RTStructureFileImport` (dicom_handler) | imported RTStructs, errors |
| `ChainExecutionLock` (dicom_handler) | **defined but never used by tasks** (admin-only) — do not rely on it |
| `SegmentationJob` / `RuleStep` (rule_based_segmentation) | PENDING/STARTED/RUNNING/SUCCESS/FAILED, step progress, error messages |
| `RTStructureFileComparison` / `ComparisonResult` (spatial_overlap) | comparisons pending vs. results present |
| `Statistics` (dicom_handler) | key/value stats from `gather_statistics` |
| `TaskResult` (django_celery_results) | result backend is `django-db` → last-run state/result per task id |
| `PeriodicTask` (django_celery_beat) | the *real* beat schedule |
| Memcached keys `dicom_handler:chain_a_lock` / `chain_b_lock` | lock presence (see gap G1 — currently unreliable) |
| `celery_progress` | live progress for `compute_metrics_bulk` (already wired: `/celery-progress/`) |

## 5. Existing health/observability surfaces

- `GET /dicom-server/api/status/` — DICOM service status JSON (`service_status_api`).
- `GET /dicom/api/health-check/` — DRAW API health (checks `/api/health`, refreshes expired token).
- `spatial-overlap/bulk-compute-status/<task_id>/` — bulk metrics job status.
- `rule-based-segmentation/jobs/<id>/status/`, `remote-retrieve-status/` — job status.
- `dicom-server/qr/...` job status endpoints (query/retrieve/push/connection-test).
- `/celery-progress/` — celery_progress websocket dashboard.
- `dicom_server/apps.py` ready hook — marks service stopped if heartbeat stale > 5 min (web process side only).
- Logs: `logs/` with tagged formatters (`[CELERY]`, `[DICOM]`, `[EXPORT]`, `[IMPORT]`, `[DICOM_SERVER]`, `[SEGMENTATION]`); `log_console` app (`/logs/`).

## 6. Findings / gaps the UI (or its back end) should surface

- **G1 — chain locks are released immediately.** Both `run_chain_a_export_pipeline`
  and `run_chain_b_pipeline` acquire the memcached lock, fire the chain via
  `apply_async()`, and release the lock in `finally` *before* the chain runs.
  So the lock only serializes dispatch, not execution; `is_chain_a_running()`
  / `get_chain_*_status()` essentially always report "not running".
  ➡ Consequence for the system check: **never** use the lock keys (or those
  helpers) for enabled/last-ran or running checks — use
  `PeriodicTask` + `TaskResult` instead. (Task 1's checkpoint logic partly
  compensates for overlapping Chain A runs, but overlapping dispatches are
  still possible.)
- **G2 — no persistent execution history for Chains A/B.** Nothing records
  "which run, what status, when started/finished, which step failed".
  Recommend a `ChainExecutionLog` model (chain, started_at, finished_at,
  status, per-step status, error) written by the orchestrators/task wrappers;
  this is also the natural data source for the unified UI's history panel.
- **G3 — beat schedule fragmentation** (see §3): static settings vs. DB
  scheduler mismatch means "configured" ≠ "dispatched". Check must read the
  DB.
- **G4 — `gather-statistics` schedule comment typo** ("every 30 hours" vs.
  `*/30` minutes) — cosmetic but indicates drift.
- **G5 — storage-quota field is misleading.** `max_storage_size_gb` is
  informational only (enforcement removed); UI should label it as such.
- **G6 — external dependency (DRAW API) is only probed opportunistically.**
  No periodic liveness probe; health is checked on-demand by task 4 / the
  health-check view. A unified check should probe `draw_base_url + /api/health`
  on demand from the UI and show token validity countdown.
- **G7 — `ChainExecutionLock` model is dead code** (admin only).

## 6b. Scope clarification — "enabled" and "last ran", not "running"

The system check answers, for each task: **is it enabled (will beat dispatch
it)?** and **when did it last run (and how did it end)?** It does NOT report
"is it currently running". Data sources, all in Postgres:

- **Enabled** = `django_celery_beat.PeriodicTask` row exists, `enabled=True`,
  and its schedule matches the expected cadence. (Nothing in code seeds these
  rows — §3 — so a missing row means the task is silently off.)
- **Last dispatched by beat** = `PeriodicTask.last_run_at` + `total_run_count`
  (DatabaseScheduler updates both on every dispatch, verified in
  `django_celery_beat/schedulers.py` `apply_async`).
- **Last run by a worker** = newest `django_celery_results.TaskResult` for the
  task name: `state` (SUCCESS/FAILURE), `date_done`, `result`. **Requires
  `CELERY_RESULT_EXTENDED = True`** (settings; Celery `result.extended` option)
  — otherwise every row is stored with `task_name=NULL` and per-task
  attribution is impossible (existing rows are not backfilled; restart the
  worker after enabling). All tasks in
  `dicom_handler`, `spatial_overlap`, and `rule_based_segmentation` leave
  results (none use `ignore_result`), so this covers chains A/B, the
  orchestrators, cleanup, statistics, viewer, bulk metrics, and all
  segmentation jobs. Only the 6 `dicom_server` tasks use `ignore_result=True`
  → no `TaskResult` rows; for those, use the side-effect timestamps below.

Per-task source map (expected 7 periodic tasks):

| Periodic task | Enabled check | Last-run check |
|---|---|---|
| `dicom_handler.run_chain_a_export_pipeline` (10 min) | PeriodicTask row | last dispatch: `last_run_at`; last completed: `TaskResult` (result dict has `status` initiated/skipped/error, `start_time`, `chain_id`); per-step: `TaskResult` of the 4 member tasks |
| `dicom_handler.run_chain_b_pipeline` (3 min) | PeriodicTask row | same pattern; 2 member tasks |
| `dicom_handler.cleanup_backend` (6h) | PeriodicTask row | `TaskResult` (result has `cleanup_results`) |
| `dicom_handler.gather_statistics` (30 min) | PeriodicTask row | `TaskResult`; side-effect: newest `Statistics` row |
| `rule_based_segmentation.reap_stuck_jobs` (5 min) | PeriodicTask row | `TaskResult` (result: `reaped`, `cleaned_workdirs`) |
| `dicom_server.tasks.check_storage_limits_periodic` (600s) | PeriodicTask row | `ignore_result=True` → no TaskResult; use `DicomServerConfig.cached_storage_last_updated` + `last_run_at` |
| `dicom_server.tasks.cleanup_expired_job_rows` (daily 02:30) | PeriodicTask row | `ignore_result=True` → `last_run_at` only |

On-demand (non-beat) tasks — "enabled" means *registered with a live worker*
(always true if the worker runs; verify via `celery -A draw_client inspect
registered` or worker liveness); last ran = newest `TaskResult` per task name:
`compute_metrics_bulk` (+celery_progress), `prepare_job`/`run_rule_step`/
`finalize_job` (or directly from `SegmentationJob`/`RuleStep`),
`retrieve_rtstruct_for_pipeline` (+`PROGRESS` state),
`prepare_dicom_viewer`, the 4 C-STORE event tasks (side-effect:
`DicomTransaction` / `DicomServiceStatus` timestamps).

"Freshness" rules of thumb for the UI (warn thresholds):
- Chain B dispatch interval 3 min → warn if `last_run_at` > 15 min old.
- Chain A dispatch interval 10 min → warn if `last_run_at` > 30 min old.
- reap 5 min → > 15 min; statistics 30 min → > 60 min; storage check 10 min
  → `cached_storage_last_updated` > 30 min; cleanup_backend 6h → > 8h;
  daily prune → > 25h.
- Last `TaskResult.state` = FAILURE → fail row regardless of age.
- Beat itself: if NO periodic task's `last_run_at` has advanced recently,
  beat is down even if individual rows look healthy.

## 7. Proposed unified System Check UI — sections

1. **Services** — Django web, Celery worker, Celery beat, DICOM SCP
   (heartbeat freshness), Postgres, RabbitMQ, Memcached, nginx, DRAW API
   (on-demand probe + token validity).
2. **Periodic tasks** — the §6b table rendered per row: enabled?, schedule,
   last dispatch, last worker run (state + time), freshness verdict.
3. **Chain A (Export)** — enabled/last-ran per orchestrator and per step from
   `TaskResult`; last-run errors from result dicts / step results; oldest
   pending series for context. (Optional extra: current-run view later.)
4. **Chain B (Import)** — same for poll/retrieve/re-identify; RTStruct import
   errors.
5. **DICOM server** — enabled flag, AE/port, connection stats, last file
   received, error count, remote nodes + last incoming connection + last
   connection test, stuck Q/R jobs vs. stale-claim window, storage usage vs.
   informational quota.
6. **Rule-based segmentation** — jobs by status, stuck steps (vs. 30-min
   grace), last reap count, work-dir hygiene.
7. **Spatial overlap** — pending comparisons, last bulk run, errors.
8. **Configuration** — `SystemConfiguration` completeness (URLs, endpoints,
   tokens, datastore path exists & writable, pull-start date),
   `DicomServerConfig` (service_enabled matches actual process, port),
   env vars (`DICOM_JOB_RETENTION_DAYS`, QR poller tuning), beat schedule diff.
9. **History** — per-task last N runs from `TaskResult`; chain execution log
   (once G2 implemented) as a richer view.

### Suggested backend: one aggregator API

`GET /system-check/` (staff/superuser only) returning JSON sections that map
1:1 to the UI sections above, each item: `{status: ok|warn|fail|unknown,
detail, since}`. Each section is a small pure-Python probe function in a new
`system_check` app so probes are individually testable. Core probes:
- `periodic_tasks_probe()`: expected-7 diff against `PeriodicTask`
  (missing / disabled / wrong cadence), plus `last_run_at`, `total_run_count`
  and newest `TaskResult` per task; derives the beat-liveness signal from
  `MAX(last_run_at)`.
- `chain_probe(chain)`: newest `TaskResult` of orchestrator + member tasks,
  with states/durations/error messages.
- `services_probe()`: heartbeat, TCP ports, cache ping, broker (amqp
  heartbeat via `celery.app.amqp` or `pika`), DRAW health + token expiry.
Keep probes read-only; the only on-demand side effects are the DRAW API
health probe and optional C-ECHO connection tests (already available via
`DicomConnectionTest`).
