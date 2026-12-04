# DICOM Service Separation Plan

**Status:** Proposed (for review)
**Date:** 2026-12-04
**Scope:** `dicom_server` app, `entrypoint.docker.sh`, `docker-compose.yml`, `docker_install/example.docker-compose.yml`, QR templates

---

## 1. Background and Problem Statement

Today every DICOM protocol operation lives inside the `django-web` container:

| Operation | Where it runs today | Trigger |
|---|---|---|
| C-STORE **receive** (SCP) | Daemon thread in the gunicorn process (`dicom_server/apps.py` `AppConfig.ready()`) | Auto-start at boot |
| C-FIND / C-MOVE / C-GET / C-ECHO (SCU) | Synchronously inside the Django view that the UI calls (`query_retrieve_service.py`) | UI "Query" / "Retrieve" / "Test connection" |
| C-STORE **push** (SCU, "Send Files" export) | Synchronously inside `cstore_push_send()` view (`cstore_push_service.py`) | UI "Send" |

### Problems with the current architecture

1. **SCP lifecycle is coupled to the web server.** The SCP is a thread spawned from
   `AppConfig.ready()` when gunicorn is detected; with `--preload` it is entangled with the
   gunicorn master. Any `docker compose pull && up` redeploy of `django-web` drops the DICOM
   port, killing long-lived modality associations (VARIAN RTSTRUCT pushes) mid-transfer.
2. **No supervision.** If the SCP thread dies (an exception in `_run_server` is only logged
   and the thread exits), nothing restarts it. `DicomServiceStatus` may still claim "running"
   until the stale-status cleanup runs.
3. **Web-thread exhaustion by long DICOM operations.** Gunicorn runs
   `--workers 4 --threads 2` (8 threads). C-MOVE, large C-FINDs, and C-STORE pushes all run
   synchronously inside the request for the *entire* transfer. A handful of concurrent
   retrieves or one large export stalls the whole UI.
4. **Shared failure/resource domain.** Inbound C-STORE ingestion (decode, validate, write
   multi-GB files, chain-trigger) competes with the web UI for the same container CPU/RAM;
   a memory-heavy compressed instance can OOM the web container.
5. **Job state was not reconciled with reality (fixed in `8cd4c16`).** `retrieve_move()`
   marked jobs `completed` unconditionally and never verified that instances actually arrived
   (C-MOVE delivers on a separate inbound association). These fixes are already committed
   and are a prerequisite for this plan; the poller in §4 executes the same service methods.

### Why not just "make retrieve a Celery task"?

It would fix problem 3 but not 1/2/4, and it scatters DICOM protocol logic across
django-web (C-ECHO), celery (retrieves), and gunicorn (SCP). Moving **all** DICOM protocol
operations into one dedicated container is simpler: the DB already holds the job models
(`DicomQuery`, `DicomQueryResult`, `DicomRetrieveJob`), so the DICOM container can act as the
async executor with no broker involvement.

---

## 2. Goals / Non-Goals

### Goals

- Exactly **one** container owns all DICOM protocol activity: SCP (inbound C-STORE and
  server-side Q/R) + SCU operations (C-FIND, C-MOVE, C-GET, C-ECHO, outbound C-STORE push).
- No operation that can take longer than ~1 s runs inside a web request. The web layer only
  **creates and polls** job rows.
- The DICOM service is supervised: container `restart: unless-stopped` + TCP healthcheck on
  port 11112.
- Redeploying `django-web` never affects the DICOM port.
- Single bind of port 11112 at all times during migration and steady state.

### Non-Goals

- Processing chains (Task2 → Task3 → Task4: auto-segmentation, de-identification, export to
  API) stay in the **celery** container. The DICOM container only *triggers* them via
  `chain(...).apply_async()` (current behavior).
- No changes to DICOM protocol behavior (AE validation, IP validation, storage layout,
  file naming, series-completion tracking semantics).
- No multi-node/failover deployment of the DICOM service (single instance; the claim
  logic in §4.3 is nonetheless written so a second instance could not double-execute).
- Caching, DB schema, and datastore layout are unchanged (one new job model + migration).

---

## 3. Target Architecture

```
                        ┌──────────────────────────────┐
  Modalities / PACS ───▶│  dicom-scp  (new container)  │◀─── Postgres
        :11112          │                              │
                        │  run_dicom_service:          │
                        │   • SCP listener thread      │
                        │   • Q/R job poller + workers │
                        └──────────┬───────────────────┘
                                   │ chain(...).apply_async()
                                   ▼
                        ┌─────────────────────┐
                        │  celery  (unchanged)│◀─── RabbitMQ
                        └─────────────────────┘

  Browser ──▶ nginx ──▶ django-web ──(creates/polls job rows)──▶ Postgres
```

| Operation | Direction | Where after migration |
|---|---|---|
| C-STORE receive | inbound | `dicom-scp` — SCP listener |
| C-STORE sub-ops of C-GET | inbound (SCU-initiated) | `dicom-scp` — Q/R executor (`_handle_cstore_subop`) |
| C-STORE push / export | outbound | `dicom-scp` — Q/R executor (queued) |
| C-FIND / C-MOVE / C-GET / C-ECHO | outbound | `dicom-scp` — Q/R executor (queued) |
| Task2→3→4 processing chain | — | `celery` (unchanged) |
| Everything non-DICOM | — | `django-web` (fast, thin) |

Shared state is already external (Postgres, memcached, `dicomdata` volume), so no data needs
to be "split". The in-memory `_series_reception_state` dict already resets on any process
restart today; moving to a dedicated container does not regress that.

---

## 4. Component Changes

### 4.1 New management command: `dicom_server/management/commands/run_dicom_service.py`

Long-running foreground process for the `dicom-scp` container.

- **SCP listener thread** — reuses `DicomSCPService` (`initialize()` / `_run_server`)
  unchanged. On fatal listener error: log, mark `DicomServiceStatus` stopped, and **exit
  non-zero** so the container supervisor restarts it (instead of today's silent death).
- **Q/R job poller** — loop every `DICOM_QR_POLL_INTERVAL` seconds (default 1.5):
  1. Claim next pending job (see §4.3), run on a small thread pool
     (`DICOM_QR_WORKERS`, default 2; C-MOVE of two studies may proceed in parallel, while
      the SCP listener is unaffected since it has its own thread).
  2. Job kinds:
     - `DicomQuery` with `status='pending'` → `DicomQueryRetrieveService.query()`
       (fills `DicomQueryResult` rows, `mark_completed/failed`).
     - `DicomRetrieveJob` with `status='pending'` → `retrieve_move()` /
       `retrieve_get()` (including the reconciliation fix from `8cd4c16`).
     - `DicomPushJob` with `status='pending'` (§4.5) → `cstore_push_service`
       send path, updating per-file progress.
     - `DicomConnectionTest` row (§4.6) → `test_connection()`.
  3. Update job rows in the DB as progress happens (existing fields); UI polls.
- **Config refresh** — periodic `DicomServerConfig` reload (existing `refresh_config()`);
  if `service_enabled` is toggled off, stop the listener; if the port/AE changed, restart it.
- **Heartbeat** — update `DicomServiceStatus` (last heartbeat timestamp, active
  connections) every ~30 s so the web dashboard shows accurate liveness of the separate
  process (replaces the in-process "is the thread alive?" check).

### 4.2 Entrypoint: `entrypoint.docker.sh`

New mode (or use of the existing `*` fallthrough):

```yaml
command: ["./entrypoint.docker.sh", "python", "manage.py", "run_dicom_service"]
```

Preparation stays gated by `RUN_MIGRATIONS=false` (the `migrate` service already ran).

### 4.3 Job claiming (correctness under restart / re-deploy)

- Claim = `SELECT ... FOR UPDATE SKIP LOCKED` on the job row inside a transaction, flipping
  `pending → in_progress` and storing a `worker_id` (container hostname + thread id) and
  `claimed_at`.
- **Stale-claim recovery:** on boot and every poll, any `in_progress` job whose
  `claimed_at` is older than `DICOM_JOB_STALE_SECONDS` (default: 30 min, must exceed the
  longest plausible transfer) and whose `worker_id` heartbeat is absent is reset to
  `pending` (or `failed` with "worker lost" for partial C-STORE pushes). Because the
  transfer itself is idempotent on the receiver side (duplicate SOP UIDs are skipped in
  `_process_cstore_file_to_database`), re-claiming a retrieve is safe.
- Only the `dicom-scp` container runs the poller; `django-web` and `celery` never do (they
  also never import the command), so double-execution is structurally impossible in the
  intended deployment; the claim protocol is defense-in-depth.

### 4.4 Web-layer changes: `dicom_server/views_qr.py` + `views.py`

- `query_interface()` (POST): create `DicomQuery(status='pending')` and redirect to a
  results page that polls until `status != 'pending'` (existing `DicomQuery` row already
  carries everything the UI needs).
- `retrieve_study()` / `retrieve_series()`: create `DicomRetrieveJob(status='pending')`,
  return `job_id` immediately (shape of the JSON response unchanged → template changes are
  minimal: start polling `retrieve_job_status/` which already exists).
- `remote_node_test()`: create a connection-test row (§4.6), return its id; UI polls.
- `cstore_push_send()`: validate selections and file existence (files live on the shared
  `dicomdata` volume, readable by the DICOM container), create `DicomPushJob`, return id;
  UI polls.
- `views.py` service start/stop/restart endpoints: the SCP is no longer in-process.
  Decision (see §7, open item 1): **deprecate** manual start/stop — the service is
  "always on" with container-level control (`docker compose restart dicom-scp`) and the
  healthcheck. Endpoints either return a clear "managed by the DICOM service container"
  message or are removed along with their UI buttons (preferred: keep a read-only status
  panel fed by the heartbeat).

### 4.5 New model: `DicomPushJob` (`dicom_server/models.py` + migration)

Mirrors `DicomRetrieveJob`:

- `job_id` (UUID), `remote_node` FK, `series_uids` (JSON) or `selected_file_paths` (JSON) +
  `include_rtstruct` flag, `initiated_by`, `status`
  (`pending/in_progress/completed/partial/failed/cancelled`),
  `total_files`, `sent_files`, `failed_files`, `error_message`,
  `claimed_at`, `worker_id`, timestamps, `duration_seconds`.
- Reuses `cstore_push_service.send_files_to_node()` / `send_series_to_node()`; those are
  refactored to accept an optional progress callback that updates the job row per file.

### 4.6 New model: `DicomConnectionTest` (small)

`node` FK, `status` (`pending/success/failed`), `message`, `checked_at`, timestamps.
Keeps C-ECHO out of the web thread while giving the node form immediate-ish feedback
(poll every 500 ms–1 s; C-ECHO completes in seconds).

### 4.7 Templates (polling instead of blocking)

- `query_interface.html` / results flow: after POST, redirect to `query_results`; the page
  polls the query status (new tiny endpoint `query_status/<query_id>/`) until completed,
  then renders results.
- `query_results.html`: after "Retrieve Study/Series", poll `retrieve_job_status/`
  (endpoint exists) and show live progress instead of the current fire-and-forget note.
- `remote_node_form.html`: "Test connection" polls the test row.
- `cstore_push_interface.html`: after "Send", poll push-job status and show
  `sent/total files`.
- All polling: plain `setInterval` fetch, stop on terminal status; show error state on
  failure/timeout (e.g. 10 min cap for retrieves with a "check Retrieve Jobs page" link).

### 4.8 `dicom_server/apps.py` — the critical gate

- Add env flag `DICOM_SCP_AUTOSTART` (default **false** for gunicorn once the new container
  exists; during migration it is explicitly set):
  `AppConfig.ready()` spawns the SCP thread **only if** `DICOM_SCP_AUTOSTART=true`.
  This guarantees a single bind of 11112 during the cutover window.
- The stale-status cleanup currently started here should instead key off the
  `DicomServiceStatus` **heartbeat** from §4.1 (no heartbeat for N minutes ⇒ mark stopped).

### 4.9 Compose files (`docker-compose.yml` and `docker_install/example.docker-compose.yml`)

```yaml
  dicom-scp:
    image: public.ecr.aws/g0w3c0z2/draw-client-2.0:latest   # (build: . in the root file)
    container_name: draw-client-dicom-scp-docker
    command: ["./entrypoint.docker.sh", "python", "manage.py", "run_dicom_service"]
    env_file: [.env]
    environment:
      - DOCKER_CONTAINER=true
      - RUN_MIGRATIONS=false
      - DICOM_SCP_AUTOSTART=true        # only this container runs the SCP
    ports:
      - "11112:11112"                    # moved off django-web
    volumes:
      - dicomdata:/app/datastore
      - ./logs:/app/logs
      - ./certs:/usr/local/share/ca-certificates:ro
    depends_on:
      db:
        condition: service_healthy
      migrate:
        condition: service_completed_successfully
    restart: unless-stopped
    healthcheck:
      test: ["CMD-SHELL", "python -c \"import socket; socket.create_connection(('127.0.0.1', 11112), 3)\""]
      interval: 30s
      timeout: 5s
      retries: 3
```

- Remove `ports: ["11112:11112"]` from `django-web`; set `DICOM_SCP_AUTOSTART=false` on
  `django-web` (belt-and-braces; the default is already false).
- `celery` / `celery-beat`: no change needed for the SCP (their `sys.argv` never matches the
  gunicorn check), but set `DICOM_SCP_AUTOSTART=false` explicitly for clarity.
- `extra_hosts` (e.g. `variantps=<IP>`) should be added to **`dicom-scp`** as well as
  `django-web`/`celery` if used, since outbound Q/R now runs in the DICOM container.

### 4.10 QR/SCP service code (`query_retrieve_service.py`, `dicom_scp_service.py`,
`cstore_push_service.py`)

- Almost no protocol logic changes. Required refactor:
  - `DicomQueryRetrieveService.__init__` currently builds the AE eagerly and reads the DB
    config; make it lazily per-job (one AE per job is fine and avoids stale state across
    hours of poller life; config can change under a long-lived process).
  - `query()` / `retrieve_move()` / `retrieve_get()` already take plain arguments and write
    their own job rows — usable from the poller as-is. The poller creates the job row with
    `status='pending'` **before** claiming; the service methods flip it to `in_progress`
    (already do via `mark_started()`).
  - `cstore_push_service`: add progress-callback hooks (per-file success/failure) for
    `DicomPushJob` updates.
  - `_handle_cstore_subop` (C-GET path) unchanged.

---

## 5. Migration / Rollout Plan

Designed so every step is reversible and the DICOM port has exactly one owner at all times.

1. **Phase 0 (this repo, no deployment change):** land all code (command, models +
   migration, views, templates, env gate with default **off**, compose additions commented
   or inert). Existing deployments behave exactly as today because
   `DICOM_SCP_AUTOSTART` default must remain **on for gunicorn until the new container
   exists** — implement as: autostart runs when `DICOM_SCP_AUTOSTART` is unset/true AND the
   `dicom-scp` container env is not present… *concretely*: flag semantics
   `DICOM_SCP_AUTOSTART` (unset → legacy behavior = start in gunicorn; `false` → never;
   `true` → start). Old deployments keep working until reconfigured.
2. **Phase 1 (deploy new image, old topology):** image with all code is live;
   `django-web` still owns 11112 via legacy autostart; the `dicom-scp` service is **not**
   in the compose file yet (or is present but stopped). Verify web + DICOM unchanged.
3. **Phase 2 (cutover):** in the compose file — start `dicom-scp`, set
   `DICOM_SCP_AUTOSTART=false` on `django-web`, remove port 11112 from `django-web`,
   `docker compose up -d`. Order inside the compose file guarantees `migrate` (and thus the
   new migration) has run before either binds. Verify:
   - C-ECHO from a workstation to host:11112.
   - Modality/PACS C-STORE push (check `dicomdata` + DB registration).
   - UI: query → retrieve (C-MOVE) → confirm instances stored and job `completed`
     with reconciled counts.
   - UI: Send Files (outbound C-STORE) to a test node.
   - `docker compose restart django-web` while a modality association is open → DICOM port
     must stay up (owned by `dicom-scp`).
4. **Phase 3 (cleanup, later release):** remove legacy autostart path from `apps.py`,
   remove deprecated start/stop UI, drop `DICOM_SCP_AUTOSTART` legacy default, update
   `docker_install/README.md` + `QUERY_RETRIEVE_SETUP.md` + `CONFIG_SETTINGS_GUIDE.md`.

**Rollback:** remove/stop `dicom-scp`, restore `ports: 11112` on `django-web`, unset
`DICOM_SCP_AUTOSTART` (legacy behavior) on `django-web`, `docker compose up -d`. No data
migration is involved (new tables only).

---

## 6. Testing Plan

- **Unit:**
  - Job claim: concurrency test (two pollers, one job → exactly one claimer), stale-claim
    recovery, `SKIP LOCKED` behavior.
  - `DicomRetrieveJob.mark_completed()` matrix (completed/partial/failed incl. total=0).
  - `_count_stored_instances_for_study()` (series count, transaction fallback, `-1` path).
  - Push-job progress accounting.
- **Integration (pynetdicom in-test, 127.0.0.1):**
  - Spin up the real `DicomSCPService` in a thread; SCU C-STORE a study → DB registered.
  - Fake remote SCP: C-FIND returns N studies; C-MOVE destination = our SCP → poller
    executes job, instances stored, job reconciled to `completed` with correct counts.
  - C-MOVE where the "remote" cannot reach our move destination → job `failed` with the
    actionable message (regression test for the `8cd4c16` fix).
  - Poller crash mid-job (kill process) → stale claim recovered, re-run is idempotent
    (duplicate SOP UIDs skipped).
- **Manual E2E checklist (staging with real nodes):** C-ECHO, inbound C-STORE (VARIAN
  RTSTRUCT + CT from scanner), STUDY-level C-FIND, C-MOVE retrieve, series push, redeploy
  django-web mid-association.
- Existing test suite must stay green (`test_port_validation` in
  `dicom_server.tests.test_models` is a **pre-existing** failure on `main`, unrelated to
  this work — tracked separately).

---

## 7. Open Items (decisions needed)

1. **UI service start/stop:** deprecate entirely (recommended — "always on", container
   restart instead) vs. keep via an internal control channel into the `dicom-scp`
   container (extra HTTP API or poller-obeyed flag). *Leaning: deprecate.*
2. **C-ECHO location:** queued via `DicomConnectionTest` (recommended, uniform) vs.
   synchronous in the web view (simpler; C-ECHO is < 1 s). *Leaning: queued.*
3. **Job row retention:** `DicomQueryResult.result_data` and job rows accumulate; add a
   retention/cleanup management command or rely on existing `storage_cleanup`? *Leaning:
   small cleanup command, 90 days.*
4. **`DicomPushJob` shape:** one model vs. generalizing `DicomRetrieveJob` into a single
   `DicomTransferJob` with a direction field. *Leaning: separate `DicomPushJob` (less
   churn, existing UI/queries untouched).*
5. **Poll interval / worker defaults** (`DICOM_QR_POLL_INTERVAL=1.5`,
   `DICOM_QR_WORKERS=2`, `DICOM_JOB_STALE_SECONDS=1800`) — confirm against expected
   transfer sizes.

---

## 8. Implementation Order (proposed commits)

| # | Commit | Contents |
|---|---|---|
| 1 | `models: add DicomPushJob + DicomConnectionTest` | Models, migration, no behavior change |
| 2 | `dicom_server: add run_dicom_service command` | SCP listener thread + poller + claim logic + heartbeat; unit tests |
| 3 | `dicom_server: gate in-process SCP autostart (DICOM_SCP_AUTOSTART)` | `apps.py` env gate with legacy default; heartbeat-based stale status |
| 4 | `qr views: queue query/retrieve/push/connection-test jobs` | View refactor + status endpoints; `cstore_push_service` progress hooks |
| 5 | `templates: poll job status instead of blocking` | QR templates polling |
| 6 | `deploy: dicom-scp container + cutover config` | Entrypoint, both compose files, healthcheck, README updates |

Each commit is independently mergeable and leaves the system functional with the legacy
topology (phases in §5).

---

## 9. Risks and Mitigations

| Risk | Mitigation |
|---|---|
| Double bind of 11112 during cutover | `DICOM_SCP_AUTOSTART` gate + explicit cutover order (§5.3); compose healthcheck surfaces bind failure immediately |
| Poller silently dead while SCP alive (or vice versa) | Heartbeat in `DicomServiceStatus` shown on dashboard; command exits non-zero on listener death so container restarts; healthcheck covers the port |
| Long transfer exceeds stale-claim timeout → duplicate work | `DICOM_JOB_STALE_SECONDS` defaults high (30 min); receiver-side dedup (SOP UID check) makes re-runs safe |
| UI polling adds load on web | Polling is a single-row PK read; intervals ≥ 1 s; stop on terminal status |
| Outbound hostnames (`variantps`) unresolvable from new container | `extra_hosts` added to `dicom-scp` in §4.9; connection-test UI gives fast, specific errors |
| Migration on large existing DB | New tables only, no `ALTER` on big tables; standard `migrate` service path |
