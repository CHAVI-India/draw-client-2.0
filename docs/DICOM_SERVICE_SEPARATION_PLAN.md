# DICOM Service Separation Plan

**Status:** Proposed — revised 2026-12-04 after full code audit, pynetdicom 3.0.4 API cross-check, and NEMA PS3.2 §F.4.2.3.4 (Storage SCP association policy) conformance review
**Date:** 2026-12-04
**Scope:** `dicom_server` app (models, views, templates, services, QR/SCP/C-STORE-push handlers), `docker-compose.yml`, `docker_install/example.docker-compose.yml`
(Note: no `entrypoint.docker.sh` change is needed — its `*` fallthrough already runs `manage.py` commands verbatim.)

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
- No changes to DICOM protocol behavior (AE validation, storage layout, file naming,
  series-completion tracking semantics) — except (a) the pre-existing handler/SCU bugs
  repaired in commit #1 (§4.11 F1–F6, F8–F11, F13–F14), and (b) **IP-address validation,
  which is removed entirely** (§4.11 F7): its matcher is broken (substring/prefix, no
  CIDR math despite the help text) and it is ineffective in Docker, where the observed
  peer IP is the bridge gateway, not the modality. AE-title validation remains as the
  effective access control.
- **Storage Commitment Push Model is out of scope** (NEMA PS3.2 §F.4.2.3.4.1.5): the SCP
  does not accept the `Storage Commitment Push Model` context
  (`1.2.840.10008.1.20.1`) and never sends `N-EVENT-REPORT` notifications. Peers that
  rely on storage commitment to flush objects cannot do so against us — they must
  re-send (which the duplicate-instance policy in F14 is designed to absorb). Revisit if
  a specific modality (e.g. a VMS configuration) requires it.
- No multi-node/failover deployment of the DICOM service (single instance; the claim
  logic in §4.3 is nonetheless written so a second instance could not double-execute).
- Caching and datastore layout are unchanged. DB schema changes are strictly additive:
  two new models (`DicomPushJob`, `DicomConnectionTest`), claim/liveness fields
  (`claimed_at`, `worker_id`) on `DicomQuery`, `DicomRetrieveJob`, and `DicomPushJob`, and a
  heartbeat field on the `DicomServiceStatus` singleton — one migration, no `ALTER` on
  large tables.

---

## 3. Target Architecture

```
                        ┌──────────────────────────────┐
  Modalities / PACS ───▶│  dicom-scp  (new container)  │◀─── Postgres
        :11112          │                              │
                        │  dicom_server.dicom_service: │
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

### 4.1 Standalone entry point: `dicom_server/dicom_service.py`

The DICOM service is **always** a standalone process — a plain Python entry point, not a
Django management command (no `execute_from_command_line` overhead, no command framework):

```python
# dicom_server/dicom_service.py (skeleton)
import os
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'draw_client.settings')
import django
django.setup()
# ... SCP listener thread + poller loop, as below ...
```

Run as `python -m dicom_server.dicom_service` (Docker: container command; bare metal:
systemd unit — §4.12; dev: a terminal). Long-running foreground process:

- **SCP listener thread** — reuses `DicomSCPService` (`initialize()` / `start()`) and
  `start_server(..., block=True)` in a dedicated thread. `_run_server` currently swallows
  fatal errors, so the process must detect listener death (readiness/death event set by the
  listener, or `join()` with timeout) and, on death: log, mark `DicomServiceStatus`
  stopped, and **exit non-zero** so the supervisor (container or systemd) restarts it
  (instead of today's silent death).
- **Association idle timeout (design note, NEMA §F.4.2.3.4.1.1)** — the reference Storage SCP
  keeps a configurable timeout for waiting on new requests on an open association, reset by
  peer C-ECHO. pynetdicom has no idle-association timer (`dimse_timeout` only bounds
  DIMSE *response* waits), so an abandoned-but-open modality association is held forever.
  Optional hardening for the standalone command: a background sweep that aborts associations
  idle beyond `DICOM_ASSOC_IDLE_TIMEOUT` (default: disabled/long, since modalities legally
  hold associations open between C-STOREs and C-ECHO keep-alive is supported by us).
- **Per-thread DB hygiene** — each poller worker thread must call
  `django.db.connection.close()` after finishing a job; Django's DB connection is
  process-local and must not be shared across threads on Postgres.
- **Q/R job poller** — loop every `DICOM_QR_POLL_INTERVAL` seconds (default 1.5):
  1. Claim next pending job (see §4.3), run on a small thread pool
     (`DICOM_QR_WORKERS`, default 2; C-MOVE of two studies may proceed in parallel, while
      the SCP listener is unaffected since it has its own thread).
  2. Job kinds (each executed against the **pre-created, claimed row** — §4.4/§4.10):
     - `DicomQuery` with `status='pending'` → `query(query_obj=claimed_row)`
       (fills `DicomQueryResult` rows, `mark_completed/failed`).
     - `DicomRetrieveJob` with `status='pending'` → `retrieve_move(job=claimed_row)` /
       `retrieve_get(job=claimed_row)` (including the reconciliation fix from `8cd4c16`).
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

No change needed — the existing `*` fallthrough executes the arguments verbatim:

```yaml
command: ["./entrypoint.docker.sh", "python", "-m", "dicom_server.dicom_service"]
```

Preparation stays gated by `RUN_MIGRATIONS=false` (the `migrate` service already ran).

### 4.3 Job claiming (correctness under restart / re-deploy)

- Claim = `SELECT ... FOR UPDATE SKIP LOCKED` on the job row inside a transaction, flipping
  `pending → in_progress` and storing a `worker_id` (container hostname + thread id) and
  `claimed_at`. Claim fields are added to **all** claimed models: `DicomQuery`,
  `DicomRetrieveJob`, and the new `DicomPushJob` (§4.5) — see commit #2.
- **Claim liveness:** while a job runs, the executing thread periodically refreshes the
  row's `claimed_at` (every ~60 s). This doubles as the worker heartbeat, so no separate
  heartbeat table is needed.
- **Stale-claim recovery:** on boot and every poll, any `in_progress` job whose
  `claimed_at` is older than `DICOM_JOB_STALE_SECONDS` (default: 30 min; with refreshes
  every ~60 s this comfortably exceeds the longest plausible transfer) is reset to
  `pending` (or `failed` with "worker lost" for partial C-STORE pushes). Because the
  transfer itself is idempotent on the receiver side (duplicate SOP UIDs are skipped in
  `_process_cstore_file_to_database`), re-claiming a retrieve is safe.
- Only the `dicom-scp` container runs the poller; `django-web` and `celery` never do (they
  also never import the command), so double-execution is structurally impossible in the
  intended deployment; the claim protocol is defense-in-depth.

### 4.4 Web-layer changes: `dicom_server/views_qr.py` + `views.py`

- `query_interface()` (POST): **the view creates the job row** (`status='pending'`, fully
  populated) and never invokes the service's execution path — the poller claims the row and
  passes it to the service method (§4.10, job-row ownership refactor). Concretely:
  create `DicomQuery(status='pending')` and redirect to a results page that polls the new
  `query_status/<query_id>/` endpoint until `status != 'pending'`.
- `retrieve_study()` / `retrieve_series()`: create `DicomRetrieveJob(status='pending')`,
  return `job_id` immediately (shape of the JSON response unchanged → template changes are
  minimal: start polling `retrieve_job_status/`, which already exists).
- `remote_node_test()`: create a connection-test row (§4.6), return its id; UI polls.
  (`cstore_test_connection()` / `test-cstore/` has the same shape; no template references
  it today — fold into the same flow if a UI button is ever added.)
- `cstore_push_send()`: validate selections and file existence (files live on the shared
  `dicomdata` volume, readable by the DICOM container), create `DicomPushJob`, return id;
  UI polls.
- `views.py` service start/stop/restart endpoints: the SCP is no longer in-process.
  Decision (§7.1): **deprecate** manual start/stop — the service is "always on" with
  OS-level control (`docker compose restart dicom-scp` in Docker, `systemctl restart`
  outside — §4.12) and the healthcheck. Endpoints either return a clear "managed by the
  DICOM service container" message or are removed along with their UI buttons (preferred:
  keep a read-only status panel fed by the heartbeat).

### 4.5 New model: `DicomPushJob` (`dicom_server/models.py` + migration)

Mirrors `DicomRetrieveJob`:

- `job_id` (UUID), `remote_node` FK, `series_uids` (JSON) or `selected_file_paths` (JSON,
  the normalized list from the "selective export" format) + `include_rtstruct` flag,
  `initiated_by`, `status` (`pending/in_progress/completed/partial/failed` — no
  `cancelled` state in v1; there is no cancellation mechanism),
  `total_files`, `sent_files`, `failed_files`, `error_message`,
  `claimed_at`, `worker_id` (refreshed while running — §4.3), timestamps,
  `duration_seconds`.
- Reuses `cstore_push_service.send_files_to_node()` / `send_series_to_node()`; those are
  refactored to accept an optional progress callback that updates the job row per file.

### 4.6 New model: `DicomConnectionTest` (small)

`node` FK, `status` (`pending/success/failed`), `message`, `checked_at`, timestamps.
Keeps C-ECHO out of the web thread while giving the node form immediate-ish feedback
(UI polls every 500 ms–1 s; with the 1.5 s poller interval a test completes in ~2–4 s
end-to-end — fine for this UX).

### 4.7 Templates (polling instead of blocking)

- `query_interface.html` / results flow: after POST, redirect to `query_results`; the page
  polls the query status (new tiny endpoint `query_status/<query_id>/`) until completed,
  then renders results.
- `query_results.html`: after "Retrieve Study/Series", poll `retrieve_job_status/`
  (endpoint exists) and show live progress instead of the current single blocking fetch
  (the request today waits for the entire transfer to finish).
- `remote_nodes_list.html` (the "Test connection" button actually lives here, **not** in
  `remote_node_form.html`): the test-result area polls the test row instead of the
  blocking fetch.
- `cstore_push_interface.html`: after "Send", poll push-job status and show
  `sent/total files`.
- All polling: plain `setInterval` fetch, stop on terminal status; show error state on
  failure/timeout (e.g. 10 min cap for retrieves with a "check Retrieve Jobs page" link).

### 4.8 `dicom_server/apps.py` — remove the in-process autostart

There is **no opt-out flag and no new environment variable**: in-process SCP autostart is
simply removed. `AppConfig.ready()` no longer spawns the SCP thread; the only remaining
startup work is the stale-status cleanup, re-keyed off the `DicomServiceStatus`
**heartbeat** from §4.1 (no heartbeat for N minutes ⇒ mark stopped). Consequences:

- Merging the removal commit is **inert until the new image is deployed** — it must be
  part of the cutover commit (§8, #6) so that the `dicom-scp` container and the autostart
  removal land in the **same image / compose-up**.
- The DICOM service runs exactly one way everywhere — `python -m
  dicom_server.dicom_service` — in Docker, on bare metal (§4.12), and in dev.
- Rollback is trivial: redeploy the previous image (its `apps.py` still autostarts
  in-process). No environment variable to unset.

### 4.9 Compose files (`docker-compose.yml` and `docker_install/example.docker-compose.yml`)

```yaml
  dicom-scp:
    build: .                      # root file; the install example uses the published image
    # image: public.ecr.aws/g0w3c0z2/draw-client-2.0:latest
    container_name: draw-client-dicom-scp-docker
    command: ["./entrypoint.docker.sh", "python", "-m", "dicom_server.dicom_service"]
    env_file: [.env.docker]        # root file; install example uses [.env]
    environment:
      - DOCKER_CONTAINER=true
      - RUN_MIGRATIONS=false
      # Optional tuning (defaults are fine): DICOM_QR_POLL_INTERVAL, DICOM_QR_WORKERS,
      # DICOM_JOB_STALE_SECONDS — see §4.1. No opt-in/opt-out flag: the service is
      # standalone by design (§4.8).
    ports:
      - "11112:11112"                    # install example only — the root compose file
                                         # publishes 11112 nowhere today
    volumes:
      - dicomdata:/app/datastore
      - ./logs:/app/logs
      - ./certs:/usr/local/share/ca-certificates:ro
    depends_on:
      db:
        condition: service_healthy
      migrate:
        condition: service_completed_successfully
      # REQUIRED — the SCP path uses the Django cache (AE validation) and queues Celery
      # work (transaction log, series chain trigger). If memcached is unreachable, the
      # AE-validation cache errors out and inbound associations get rejected; if
      # RabbitMQ is unreachable, chain triggers and transaction logging are lost.
      memcached:
        condition: service_started
      rabbitmq:
        condition: service_started
    restart: unless-stopped
    healthcheck:
      test: ["CMD-SHELL", "python -c \"import socket; socket.create_connection(('127.0.0.1', 11112), 3)\""]
      interval: 30s
      timeout: 5s
      retries: 3
```

- `docker_install/example.docker-compose.yml`: remove `ports: ["11112:11112"]` from
  `django-web`. The root `docker-compose.yml` publishes 11112 **nowhere** today — there is
  nothing to remove there (dev via the root compose never allowed modality access). No
  environment variables are needed on the other services — the in-process autostart is
  gone from `apps.py` in the same image (§4.8).
- `extra_hosts` (e.g. `variantps=<IP>`) should be added to **`dicom-scp`** as well as
  `django-web`/`celery` if used, since outbound Q/R now runs in the DICOM container.
- **IP-address validation is removed** (F7) before cutover: in published-port mode the
  observed peer IP is the Docker bridge gateway, so an IP whitelist is ineffective; AE
  validation remains the effective access control. If genuine source-IP filtering is ever
  required, the option is `network_mode: host` on `dicom-scp` (real peer IPs become
  visible, at the cost of port-mapping isolation on that port).

### 4.10 QR/SCP service code (`query_retrieve_service.py`, `dicom_scp_service.py`,
`cstore_push_service.py`)

- Required refactor (the "almost no protocol logic changes" does not apply — see §4.11
  for the handler contract fixes found by the pynetdicom cross-check):
  - `DicomQueryRetrieveService.__init__` currently builds the AE eagerly and reads the DB
    config; make it lazily per-job (one AE per job is fine and avoids stale state across
    hours of poller life; config can change under a long-lived process).
  - **Job-row ownership refactor (critical):** today `query()`, `retrieve_move()`, and
    `retrieve_get()` each **create their own job row** and then execute — so the poller
    cannot "use them as-is" against a pre-created, claimed row (it would create a second
    row). Add an optional `query_obj=None` / `job=None` argument: when provided, the
    method executes **against that row** (flipping `pending → in_progress`); when omitted,
    it keeps the legacy create-and-run behavior (CLI/tests). The web view pre-creates the
    row (§4.4); the poller always passes the row it claimed. Note `DicomQuery` has no
    `mark_started()` (the service sets `status='in_progress'` directly) — add one, mirroring
    `DicomRetrieveJob.mark_started()`.
  - `cstore_push_service`: add progress-callback hooks (per-file success/failure) for
    `DicomPushJob` updates; also request only the presentation contexts required by the
    selected files' SOP classes instead of all 120 (`storescu` `--required-contexts`
    guidance — F12).
  - `_handle_cstore_subop` (C-GET sub-operation path) unchanged apart from the dead-code
    fix in §4.11 (F4).

---

### 4.11 pynetdicom 3.0.4 API cross-check (audit, 2026-12-04)

Every pynetdicom/pydicom call in `dicom_scp_service.py`, `query_retrieve_service.py`,
`cstore_push_service.py`, and `handlers/*` was checked against the installed
`pynetdicom==3.0.4` / `pydicom==3.0.2` (pinned in `requirements.txt`) — signatures, event
names, and the documented handler contracts (`doc_handle_echo/find/c_get/move/store`).
Also cross-checked against the official example docs: *Storage Service Examples*
(`examples/storage.html`), *Query/Retrieve (Move)* (`examples/qr_move.html`),
*Query/Retrieve (Get)* (`examples/qr_get.html`), and the `storescp`/`storescu` application
pages (`apps/storescp.html`, `apps/storescu.html`). A second operational cross-check against
the pii.services *Back to Basics* guides — *C-MOVE: the third AE title*
(<https://pii.services/basics/c-move-the-third-ae-title/>) and *C-STORE basics*
(<https://pii.services/basics/c-store-basics/>) — is recorded at the end of this section
(confirms the C-MOVE/C-STORE behavior and adds findings F15–F18).

**C-STORE fast path vs. the documented storage example** — `handle_c_store` implements
the documented raw-bytes optimization: `event.encoded_dataset()` (preamble + `DICM` + file
meta + raw dataset), configurable `maximum_pdu_size`, `0x0000` returned on success.
The documented caveat ("you are responsible for adding the File Meta Information") does
not apply: `event.file_meta` is populated by pynetdicom itself — SOP Class/Instance UIDs
from the C-STORE command, *Transfer Syntax UID* from the negotiated presentation context
— so the written file is DICOM File Format conformant even if the peer's own file meta
is incomplete. (The remaining gap is finding F8 below.)

**Verified correct (no action):**

| Call | Where | Result |
|---|---|---|
| `AE.start_server((host, port), block=True, evt_handlers=...)`, `AE.shutdown()` | `dicom_scp_service.py` | Matches signature |
| `AE.associate(addr, port, ae_title=, max_pdu=, contexts=, ext_neg=, evt_handlers=)` | `query_retrieve_service.py`, `c_move_handler.py` | Matches signature; all kwargs exist |
| `maximum_pdu_size` / `network_timeout` / `acse_timeout` / `dimse_timeout` / `maximum_associations` / `require_called_aet` on `AE` | `dicom_scp_service.py` | All attributes exist |
| `add_supported_context` / `add_requested_context` / direct `ae.requested_contexts = ...` assignment | all | Valid |
| `assoc.send_c_echo() / send_c_find(ds, model) / send_c_move(ds, move_aet, model) / send_c_get(ds, model) / send_c_store(ds)`, `assoc.release()`, `assoc.is_established`, `assoc.accepted_contexts` | SCU + handlers | Match |
| `build_role(uid, scp_role=True)`, `build_context(abstract_syntax, transfer_syntaxes)` | `retrieve_get()` | Match |
| All `evt.EVT_*` names used (C_ECHO/C_STORE/C_FIND/C_MOVE/C_GET, CONN_OPEN/CLOSE, REQUESTED/ACCEPTED/REJECTED/RELEASED/ABORTED) | all | Exist |
| `event.identifier`, `event.move_destination`, `event.file_meta`, `event.encoded_dataset()`, `event.assoc.requestor.{ae_title,address,primitive}`, `event.assoc.acse.send_reject(result, source, diagnostic)` | handlers + `dicom_scp_service.py` | All exist; reject codes used (`0x01/0x01/0x03`, `0x01/0x01/0x07`) are valid A-ASSOCIATE-RJ diagnostics, and rejecting from `EVT_REQUESTED` is the documented pattern (the framework checks `is_rejected` after the handler and skips negotiation) |
| C-ECHO handler `return 0x0000`; C-STORE handler `return` int statuses (`0x0000`/`0xA700`/`0xC000`/`0xC210`) | `dicom_scp_service.py`, `c_store_handler.py` | Valid return types and status codes |
| C-FIND handler yielding `(0xFF00, dataset)` pairs; framework appends the final `0x0000` | `c_find_handler.py` | Matches contract |
| C-GET handler: first yield int sub-op count, then `(status, dataset)` pairs; `yield 0` for no-match → clean `0x0000` | `c_get_handler.py` | Matches contract |
| C-MOVE handler happy path: first yield `(addr, port, kwargs)`, second yield int sub-op count, then `(0xFF00, dataset)` | `c_move_handler.py` | Matches contract (bugs below are in the *error/no-match* paths) |
| `StoragePresentationContexts` (120) / `AllStoragePresentationContexts` (170) | all | Exist; the 120-item list is used on the SCU side to stay under the 128-context association limit |
| pydicom: `dcmread(..., stop_before_pixels=, force=)`, `Dataset.save_as(..., enforce_file_format=)`, `Dataset.decompress()` | handlers | Valid in pydicom 3.0.2 |

**Findings (pre-existing code bugs found by the cross-check — F1–F11 and F13–F14 fixed in
commit #1; F12 folded into the §4.10 push refactor):**

- **F1 — C-MOVE "no matches" returns a protocol failure.** `handle_c_move` yields a bare
  `0` as its *first* yield when no instances match. pynetdicom treats the first yield as
  the move destination and runs `None in destination[:2]` — an `int` raises `TypeError`
  inside its guard, so the remote receives `0xC514` (failure) instead of the correct
  `0x0000` with zero sub-operations. Fix: always yield the destination tuple first (known
  destination — pynetdicom never opens the second association when the sub-op count is 0),
  then `yield 0`.
- **F2 — C-MOVE "destination AE not configured" returns `0xC514` instead of `0xA801`.**
  Same root cause: the first yield is the bare int `0xA801`. Fix: `yield (None, None)` —
  pynetdicom then sends `0xA801` ("move destination unknown") itself.
- **F3 — C-MOVE "no move destination" works by accident.** First yield `(0xA801, None)`
  happens to make pynetdicom's `None in destination[:2]` check send `0xA801`, but the
  documented form is `(None, None)`. Change it (identical behavior, explicit contract).
- **F4 — C-GET per-file status accounting is dead code.** `status = yield (0xFF00, ds)` —
  pynetdicom only *iterates* the handler generator (its `_wrap_handler` never calls
  `.send()`), so `status` is always `None` and every file is counted as success regardless
  of the actual C-STORE sub-op result (pynetdicom performs and tracks the sub-operation
  itself). Fix: drop the assignment and the local success/warning/failure bookkeeping.
- **F5 — no C-CANCEL handling (conformance gap, defer).** The documented contract says the
  handler should check `event.is_cancelled` and yield `(0xFE00, None)` (the bundled
  `qrscp` example does this). None of the C-FIND/C-GET/C-MOVE handlers do. Deferred to a
  separate ticket per decision §7.6 (long C-MOVEs already complete despite the gap).
  **Landed 2026-12-05:** the C-MOVE handler now checks `event.is_cancelled` (a property
  on the pynetdicom 3.0.4 event; it auto-matches the C-CANCEL's
  MessageIDBeingRespondedTo against this C-MOVE's MessageID and consumes the cancel on
  first read) before each sub-operation and yields `(0xFE00, None)`; the framework then
  answers with the final `0xFE00` C-MOVE-RSP and honest counters. Regression-tested with
  a live in-process C-CANCEL mid-transfer (`test_cmove_cancel_mid_transfer`).
- **F6 — wrong comment, valid call.** The IP-rejection path calls
  `send_reject(0x01, 0x01, 0x07)` with a comment "reason=7: application-context-name-not-
  supported"; per the 3.0.4 docs `0x07` = *called AE title not recognised*
  (application-context-name-not-supported is `0x02`). (Moot — the call is removed with F7.)
- **F7 — IP-address validation: remove the feature (decided).** Off by default
  (`require_ip_validation=False`), and broken in two ways: (a) the matcher is
  substring/prefix string comparison with **no CIDR math** despite the help text claiming
  CIDR support (`allowed_ip in remote_ip` / `startswith(allowed_ip.split('/')[0])` —
  `10.0.0.5` does not match `10.0.0.0/8`; an entry like `0.1` would match `172.17.0.1`);
  (b) in Docker (published port) the observed peer IP is the **bridge gateway**
  (`172.17.0.1`), not the modality — so whitelisting real modality IPs rejects everything,
  and whitelisting the gateway adds no security. AE-title validation remains the effective
  access control. **Removal scope (commit #1):** drop `require_ip_validation` +
  `allowed_ip_addresses` from `DicomServerConfig` (migration), delete
  `_validate_remote_ip()` and both call sites (EVT_REQUESTED + `handle_c_store`), remove
  from `forms.py` + the config UI template, and drop the CIDR-shape check in
  `DicomServerConfig.clean()`.
- **F8 — C-STORE: DB registration/series tracking/chain trigger is coupled to the decode
  decision (latent, high).** `handle_c_store` only runs
  `_trigger_dicom_handler_integration()` when `ds is not None`, i.e. only when
  `needs_decoding` was true (`validate_dicom_on_receive OR storage_structure != 'flat' OR
  file_naming_convention != 'timestamp'`). With a flat structure + timestamp naming +
  validation off, files are written (into `UNKNOWN/UNKNOWN/...` dirs, since the path also
  needs the dataset) and acknowledged `0x0000`, but **no Patient/Study/Series/Instance
  rows are created, series tracking never runs, and Task2 is never triggered** — C-FIND/
  C-GET/C-MOVE and C-MOVE reconciliation then break silently. Fix: when
  `trigger_processing_chain` is on, re-read the (now-written) file with `dcmread`
  (stop_before_pixels is not enough for registration) if `ds is None`, so registration
  never depends on the fast-path decode decision.
- **F9 — last series is never finalized on aborted associations (medium).** Series
  completion relies on (a) series-change detection and (b)
  `finalize_series_for_ae_title()` — called **only** from the EVT_RELEASED handler.
  `_handle_association_aborted` never calls it, so if a modality's association is *aborted*
  (network blip, power loss mid-push — exactly the VARIAN scenario), the in-memory
  `_series_reception_state` for that AE points at a never-completed series and, because the
  state is per-process, that final series is silently dropped from the processing chain.
  Fix: call `finalize_series_for_ae_title()` from the abort handler too.
- **F10 — SCU retrieve final-status check misclassifies warnings/cancels (medium).**
  `retrieve_move()` (line 369) and `retrieve_get()` (line 512) treat any
  `final_status.Status >= 0x0100` as "rejected by remote node" and `mark_failed()`. The
  legitimate *final* statuses `0xB000`/`0xB001` (sub-operations complete, one or more
  failed — partial success) and `0xFE00` (cancel) are all `>= 0x0100`, so a retrieve where
  most instances arrived is marked `failed` and the reconciliation that would have produced
  `partial` is skipped. Fix: only true failure codes (0x01xx–0xCxxx, excluding 0xFFxx,
  0xFE00, 0xBxxx) fail the job; let 0xBxxx fall through to reconciliation.
- **F11 — C-MOVE handler swallows unreadable files, making the sub-op count lie (medium).**
  In `handle_c_move`, a `dcmread` failure increments a local counter but yields **nothing**
  for that file; pynetdicom then sends fewer C-STORE sub-operations than declared and the
  final response omits `NumberOfRemainingSuboperations`, so the remote believes the move
  completed with the declared count (verified in `service_class.py`). Fix: on read failure
  yield a failure pair (e.g. `(0xC521, None)`) so pynetdicom counts the sub-op as failed.
- **F12 — outbound push requests all 120 storage contexts (optimization, not a bug).**
  `send_dicom_files_to_node()` sets `ae.requested_contexts = StoragePresentationContexts`
  for every push; the `storescu` app's `--required-contexts` option documents the
  recommended practice of requesting only the contexts required by the files being sent.
  120 < 128 (association limit), so this is not a conformance bug — but requesting the
  union of SOP classes in the selection is cheaper negotiation and avoids problems with
  strict peers. Do alongside the §4.10 push refactor.

**NEMA PS3.2 Annex F §F.4.2.3.4 ("Association Acceptance Policy" — Storage SCP) cross-check.**
Checked against the 2018b publication; the section defines the association acceptance/rejection
policy, presentation-context acceptance, C-STORE status codes, duplicate-instance behavior, and
communication-failure handling for a Storage SCP.

*Confirmed conformant (no action):*
- "Accepts Associations only if they have valid Presentation Contexts; if none are accepted
  the Association Request itself is rejected" — pynetdicom's default behavior when none of the
  proposed abstract syntaxes match our supported contexts (unknown called-AE is likewise rejected
  by the framework with `0x01,0x01,0x07` = *called-AE-title-not-recognized*, matching Table
  F.4.2-29). Our explicit reject for an unauthorized *calling* AE uses `0x01,0x01,0x03`
  (*calling-AE-title-not-recognized*) — correct per Table F.4.2-29. Unparseable association
  requests are rejected by the framework with `0x01,0x02,0x01` (*no-reason-given*) as the table
  requires. The transient rejections (`local-limit-exceeded` / `temporary-congestion`) are never
  sent because pynetdicom has no association-count cap — acceptable at our scale; revisit if a
  modality floods associations.
- "It can be configured to only accept Associations with certain hosts (using TCP/IP address)
  and/or Application Entity Titles" — AE-title allow-list implemented (effective access
  control); host-based restriction is the removed IP-validation feature (F7).
- "There is no limit on the number of SOP Instances or the maximum amount of total data
  transferred over a single Association" — consistent with our design (per-file PDU chunking via
  `maximum_pdu_size`, no per-association caps).
- Transfer-syntax preference: the example policy prefers a configurable order when several are
  proposed per context; pynetdicom accepts the peer's *first* proposed syntax within our supported
  set. We support all six uncompressed transfer syntaxes, so the peer's own preference order
  wins — acceptable (a stricter order could be modeled by reordering supported-context TS lists).
  Note the table's "inclusion of Implicit VR Little Endian being mandatory" (for the reference
  AE's configurable subset): if an operator trims `supported_transfer_syntaxes`, implicit LE
  should be retained for maximum modality compatibility.
- Communication-failure behavior (Table F.4.2-32 + note): instances already received
  successfully over a failed/aborted association are **maintained**, never discarded — matches
  our write-once files + F8/F9 fixes (and reinforces why F9's aborted-association finalization
  matters).

*New findings:*
- **F13 — C-STORE status-code semantics deviate from Table F.4.2-31 (low).** Three deviations:
  (a) authorization failures at C-STORE level (calling-AE not allowed) return
  `0xA700` (*Refused: Out of Resources*) — PS3.7 Table E-1 defines `0xA710` *Not Authorized* as
  the correct further meaning; (b) a parseable-but-invalid dataset (our
  `validate_dicom_on_receive` → `ds.validate()` failure) returns `0xC000` (*Cannot understand*)
  where the table specifies `0xA900` (*Data Set does not match SOP Class*); (c) the broad
  `except Exception` at the end of `handle_c_store` returns `0xC000` for **every** other
  failure — including disk write errors, `os.makedirs`/permission errors, and even a Celery
  broker error from `update_service_status_async.delay()`. §F.4.2.3.4.1.4 requires that a
  Storage failure ("unable to store the images") be reported as such; per the table that is
  `0xA700`/`0xA701` (*Out of Resources / Unable to perform requested operation*), not
  *Cannot understand* — the wrong code makes peers/operators suspect the data rather than our
  storage, and some peers re-send on `0xC000`, producing the F14 duplicate-skip case. Fix in
  commit #1 alongside the other handler work: split the broad except into
  decode/validation → `0xA900`/`0xC000` (as appropriate) vs. storage/infra failure → `0xA701`,
  and make the post-write async status updates non-fatal (log, don't change the C-STORE
  status — the file was written and registered). (No `0xB000` coercion warning is needed: the
  fast path writes bytes verbatim and coerces nothing; the table notes B000 is disabled by
  default in the reference AE anyway. Disk-space `0xA700` was deliberately removed from
  C-STORE — the datastore is a multi-TB share and quota must never reject instances — so no
  disk check remains. See the code note in `handle_c_store`.)
- **F14 — duplicate SOP Instance handling is a third, undocumented policy (medium).**
  §F.4.2.3.4.1.4 makes the duplicate behavior configurable between (i) assign a new SOP
  Instance UID and (ii) replace the existing instance — the table notes (ii) "is most commonly
  enabled if a Storage SCU re-sends entire Studies or Series if a single failure occurs", which
  is exactly the VMS failure-resend pattern we hit in the field. Our code does *neither*: it
  overwrites the file on disk but **skips DB registration** when the SOP Instance UID already
  exists (`c_store_handler.py` ~line 792), leaving file and DB out of sync when a re-send
  replaces content (e.g. updated beam data), and distorting series tracking and the §4.10
  reconciliation counts. Fix (commit #1): adopt the *replace* policy — upsert the
  Patient/Study/Series/Instance rows on re-send (update mutable elements, refresh file path),
  which is also the documented default-friendly option.

**Operational guide cross-check (pii.services *Back to Basics*: “C-MOVE — the third
AE title” and “C-STORE basics”, 2026-12-05).** Both guides were checked against the
installed pynetdicom 3.0.4 source (`service_class.py::_move_scp`, `StorageServiceClass.SCP`)
and our handlers, for the behaviors the guides call out.

*Confirmed conformant (no action):*
- **C-MOVE two-association model**: the guide's core point — the *archive* opens the second
  association to the move destination; the requester never sees an image — is exactly what
  pynetdicom does: `store_assoc = self.ae.associate(dest[0], dest[1], **kwargs)` with calling
  AE = our `config.ae_title` (DRAW_SCP) and called AE = the move destination (our
  `c_move_handler` first yield supplies host/port/`ae_title`). Unknown destination or a
  failed destination association → `0xA801` (the F1–F3 fixes landed exactly here).
- **Move Originator (0000,1030/0000,1031)**: pynetdicom sets them on every C-MOVE
  sub-operation C-STORE automatically (`send_c_store(..., originator_aet=self.ae.ae_title,
  originator_id=req.MessageID)`) — the guide calls them optional; we include them for free,
  so a receiving system's log can attribute each moved image to the originating move.
- **Failed SOP Instance UID List (0008,0058)** in the final response on Warning/Failure/
  Cancel: pynetdicom tracks failed sub-op SOP UIDs and attaches the list automatically.
- **Final-status semantics**: pynetdicom derives `0x0000`/`0xB000` from the actual C-STORE
  results and sends per-sub-op Pending responses with the four counters (Pending is optional
  per PS3.4 C.4.2.3.1; we emit one per image, matching the guide's example output).
- **SCU side** (`retrieve_move`): move destination defaults to our own AE title (“most of the
  time the move destination is the requester itself”); the images arrive on a *separate*
  inbound C-STORE association, and job completion is decided by what was actually stored
  (DB reconciliation), not by the protocol's success status — the guide's “read the counts,
  not just the status” (“Success, but nothing arrived and the completed count is 0”).
- **C-STORE “one image, one C-STORE”** with per-instance statuses; our post-F13 code returns
  from the B.2-1 family (`0x0000`/`0xA7xx`/`0xA9xx`/`0xCxxx`). **`0122` (SOP class not
  supported) is unreachable by design**: we accept *all* storage contexts, so a peer can
  always negotiate a context for any SOP class it has. The guide's “the PACS won't take it”
  scenario therefore surfaces at *transfer-syntax* negotiation instead: if the peer holds
  only syntaxes we don't advertise (the video-only MPEG2/MPEG4-HD/HEVC/HTJ2K families, the
  SMPTE test syntaxes, or the withdrawn Deflated Explicit VR LE), that context is rejected
  and the send fails — configuration, as the guide says, and the first place to look.
  (Since the fixed full accept set, every still-image syntax in PS3.5 Annex A is offered.)
- **No “duplicate” status**: C-STORE has no duplicate code; the receiver's behavior is a
  design choice. Our F14 *replace/upsert* policy is exactly that documented choice.
- **Storage Commitment**: still out of scope (guide restates what it answers — “can the
  modality delete its copy?” — and what it doesn't: study completeness; our series-completion
  tracking does the job-specific part, and NEMA §F.4.2.3.4.1.5 conformance is a non-goal).

*New findings (F15–F18 — flag for follow-up tickets, none in the 7-commit series):*
- **F15 — C-MOVE reverse-direction dependency is unvalidated and undocumented (low, ops).
  “Configure the archive on the destination”: for *our* C-MOVE jobs the destination is us,
  so the remote must (a) reach our published 11112, (b) address called AE = our
  `move_destination_ae`/`config.ae_title`, and (c) present a *calling* AE that is registered
  as an active `RemoteDicomNode.incoming_ae_title` with `allow_incoming=True` — otherwise the
  return C-STORE association is rejected by our AE validation and the job ends “C-MOVE
  finished but no instances were stored”. Nothing pre-flights (b)/(c): a node can have Q/R
  enabled with `outgoing_ae_title` set but no usable `incoming_ae_title`, and the failure
  only appears at transfer time (the error message does point at the check). Suggested
  follow-up: form-level warning (or `clean()` validation) on `RemoteDicomNode` when
  `supports_c_move` is set and the node has no active incoming-AE registration; document the
  reverse-direction echo test (the guide's “test the reverse direction” — from the remote
  toward us, not just the Q/R direction our `DicomConnectionTest` covers).
- **F16 — C-STORE failure responses carry no Error Comment / Offending Element (low).**
  The guide: the response “can name the problem in Offending Element (0000,0901) and Error
  Comment (0000,0902)”. pynetdicom supports it natively — a C-STORE handler may return a
  `Dataset` with `Status` + `ErrorID`/`OffendingElement`/`ErrorComment` instead of a bare
  int (`StorageServiceClass.SCP` → `validate_status` copies the elements into the response).
  Our `handle_c_store` returns bare ints, so a peer's log shows only e.g. `0xA900` with no
  explanation. Suggested follow-up: on the `0xA900`/`0xC000`/`0xA701` paths return a Dataset
  with an `ErrorComment` naming the concrete failure (validation error, parse error, write
  error). Sender-side diagnostics only; no behavior change.
- **F17 — storage level and warning semantics are undocumented (low, docs).** We never
  return `0xB000`/`0xB006`/`0xB007`: the raw-bytes fast path stores exactly what arrived
  (all standard and private attributes — effectively **storage level 2**, which may drop
  nothing), and de-identification writes a separate copy, leaving the stored original
  untouched, so nothing is coerced at store time. That is conformant, but the guide points
  out the conformance statement is where a receiver claims its storage level and warning
  meanings — we have no such statement (for either the deployed `storescp`-equivalent or the
  integration docs). Suggested follow-up: state “storage level 2; no coercion; duplicates
  replace (F14)” in `docker_install/README.md` / the conformance section of
  `CONFIG_SETTINGS_GUIDE.md` (Phase 3 doc update).
- **F18 — series completion is heuristically tied to association close (medium, behavior).**
  The guide quotes the standard: *no meaning is attached to closing an association*, and a
  receiver “may not attach significance to which association, or what order, the images
  arrived in”. We do attach one: `finalize_series_for_ae_title()` runs on association
  release/abort (the F9 fix), finalizing the calling AE's *current* series and triggering
  the Task2 pipeline. If a modality (i) splits one series across two associations, or
  (ii) interleaves two series on one association, we can trigger the pipeline early or at
  the wrong series boundary. This is a deliberate heuristic — C-STORE has no “series
  complete” signal (Storage Commitment is out of scope) — but it should be documented as an
  assumption (“each series arrives within a single association per modality”), and/or
  hardened with a grace period (delay finalization N seconds after the last instance of the
  series, keyed on the series rather than the association). `_series_reception_state` is
  also process-local: a mid-series restart simply delays the trigger to the next
  association's close (no data loss). But note there is **no dedup guard**: an early
  finalization marks the series `fully_read` + `RULE_MATCHED` *after* firing the chain, and
  `_trigger_task2_for_series` does not check either before firing — so a series split across
  two associations would run the Task2→Task3→Task4 pipeline twice (the second run on the now
  complete set). Suggested follow-up: doc note stating the single-association-per-series
  assumption + a status guard (skip the trigger if already `RULE_MATCHED`/`fully_read`)
  and/or an optional `DICOM_SERIES_FINALIZE_GRACE_SECONDS` grace period keyed on the series
  rather than the association.

*Also noted (no finding):* pynetdicom's bundled qrscp reference handler checks
`event.is_cancelled` between C-MOVE sub-operations and yields `0xFE00` — we don't (this is
the already-deferred **F5** / §7.6 C-CANCEL ticket; the guide confirms the standard “leaves
it undefined whether the archive carries on with the remaining C-STOREs” after association 1
drops, so continuing to send is within the standard's ambiguity, but the reference behavior
is to stop). And `c_move_handler._send_file_to_destination` is dead code left over from the
pre-F1 handler rewrite (it still uses `AllStoragePresentationContexts` — the >128-context
anti-pattern F12 exists to avoid); delete it in the next touch of that file.

**SOP-class / transfer-syntax cross-check (pii.services *Back to Basics* part 7,
“SOP classes and transfer syntaxes”, <https://pii.services/basics/sop-classes-and-transfer-syntaxes/>,
2026-12-05).** The guide's central point: a conformance statement must answer *which SOP
classes, in which role (SCU/SCP), with which transfer syntaxes* — and a receiver accepts or
rejects each SOP class and each presentation context separately. The current situation in
our code, verified against `dicom_scp_service._configure_sop_classes` /
`_configure_transfer_syntaxes`, the model defaults, and pynetdicom 3.0.4 internals
(`negotiate_as_acceptor` + the `SCP_SCU_ROLES` LUT in `presentation.py`, `AE.associate` in
`ae.py`):

*SOP classes we accept (SCP role — inbound C-STORE etc. on our AE title):*
- **All storage SOP classes** — whenever `enable_c_get` or `enable_c_move` is on (the
  default), `AllStoragePresentationContexts` is added, so a receiver-side “SOP class not
  supported” (result 3) is **unreachable**: the “the PACS won't take it” scenario can only
  surface at transfer-syntax negotiation (result 4). If both are off, only six configured
  storage classes (CT, MR, RT Structure/Plan/Dose, Secondary Capture) are accepted.
- **Verification** (C-ECHO), when enabled.
- **Q/R**: Patient Root and Study Root, each with FIND/MOVE/GET (six SOP classes;
  1.2.840.10008.5.1.4.1.2.1.{1,2,3} and 1.2.840.10008.5.1.4.1.2.2.{1,2,3}).
  We do **not** support Patient/Patient-Only or Study/Patient/Compound Root — a peer
  configured for a different QR information model gets result 3 on the QR contexts.

*Transfer syntaxes we accept, per context* — the full standard set is always accepted
(fixed `SUPPORTED_TRANSFER_SYNTAXES` in `dicom_server/models.py`; the former
`DicomServerConfig` per-syntax flags were removed in migration 0027):
| Syntax | UID |
|---|---|
| Implicit VR Little Endian (mandatory fallback — see F25) | 1.2.840.10008.1.2 |
| Explicit VR Little Endian | 1.2.840.10008.1.2.1 |
| Explicit VR Big Endian (retired 2006; harmless) | 1.2.840.10008.1.2.2 |
| RLE Lossless | 1.2.840.10008.1.2.5 |
| JPEG Baseline (Process 1) — **lossy** | 1.2.840.10008.1.2.4.50 |
| JPEG Extended 2-byte (Process 14) — **lossy** | 1.2.840.10008.1.2.4.51 |
| JPEG Extended 3-byte (Process 14) — **lossy** | 1.2.840.10008.1.2.4.52 |
| JPEG Lossless legacy (Process 14) | 1.2.840.10008.1.2.4.57 |
| JPEG Lossless, 1st-Order Prediction | 1.2.840.10008.1.2.4.70 |
| JPEG-LS Lossless | 1.2.840.10008.1.2.4.80 |
| JPEG-LS Near Lossless — **lossy** | 1.2.840.10008.1.2.4.81 |
| JPEG 2000 (Lossless Only) | 1.2.840.10008.1.2.4.90 |
| JPEG 2000 Part 1 10-bit — **lossy** | 1.2.840.10008.1.2.4.91 |
| JPEG 2000 Multi-component 12-bit — **lossy** | 1.2.840.10008.1.2.4.92 |
| JPEG 2000 Multi-component (Process 14) — **lossy** | 1.2.840.10008.1.2.4.93 |
| MPEG4 AVC/H.264 High Profile Level 4.1 | 1.2.840.10008.1.2.4.102 |

*Outbound (SCU role — our C-STORE push and C-MOVE sub-operations):* the push proposes
**all transfer syntaxes** per SOP class (the AE's default `transfer_syntaxes`;
`AllStoragePresentationContexts` fallback = all storage classes × all TS). The C-MOVE
sub-operation association is currently **broken** (F21). We present pynetdicom's default
Implementation Class UID **1.2.826.0.1.3680043.9.3811.3.0.4** and version name
**PYNETDICOM_304** on every association (F26).

*Lossy image compression policy (PS3.4 B.4.3.2 requires a storage SCP to document its
0028,2110 policy):* we accept whatever the peer negotiates from the full standard set
(all JPEG / JPEG-LS / JPEG 2000 families, including the lossy variants 4.50–4.52, 4.81,
4.91–4.93); we **never** validate or reject on Lossy Image Compression (0028,2110) — it is not
in the required-attributes set — and we never coerce or re-encode at store time (raw-bytes
fast path, F17). A lossy-compressed series therefore arrives and stays exactly as sent.

*New findings (F19–F21 — F21 is a functional bug, F20 an interop hazard; see the
consolidated To-Do list, Appendix A):*
- **F19 — JPEG Lossless UID — RETRACTED before implementation (2026-12-05).** The original
  finding claimed `JPEGLosslessSV1 as JPEGLossless` registered 1.2.840.10008.1.2.4.70.1.
  Verified against the installed pydicom 3.0.2 (`pydicom/uid.py`): **`JPEGLosslessSV1` *is*
  1.2.840.10008.1.2.4.70** — the standard “JPEG Lossless, Non-hierarchical, First-Order
  Prediction” — and no 4.70.1 UID exists. The code was already registering the correct
  UID. What remained was a clarity/robustness trap (pydicom's `JPEGLossless` is the
  legacy 4.57; a future “simplify the import” would silently switch to it) plus missing
  legacy 4.57. Landed in the P0 commit: the import is now explicit and both 4.70 (standard)
  and 4.57 (legacy) are accepted when the flag is on.
- **F20 — C-GET storage-context role lock rejects plain C-STORE senders that propose
  roles (interoperability, medium).** When `enable_c_get` is on, every storage context is
  locked to `scu_role=False, scp_role=True`. pynetdicom's `SCP_SCU_ROLES` LUT then:
  C-GET-SCU proposes (SCU=0, SCP=1) → INVERTED_ROLE → we act as storage SCU ✓ (C-GET
  return path works, and a conformant C-GET-SCU *must* include role selection, so this is
  fine); **but** a storage-SCU that explicitly proposes (SCU=1, SCP=0) — dcmstow/storescu
  with role selection, some modalities — gets the context **rejected (result 1)**,
  breaking plain C-STORE to us while C-GET is enabled. The dual-role-safe setting is
  `scu_role=True, scp_role=True` (LUT: (1,0) requestor → default roles, we stay storage
  SCP; (0,1) requestor → inverted, we send C-GET C-STOREs; (1,1) → both). Change the lock
  to (True, True).
- **F21 — inbound C-MOVE (we are the archive) cannot work at all (bug, high functional).**
  pynetdicom's C-MOVE SCP opens the second association with `self.ae.associate(dest,
  ae_title=move_dest)` and *no* `request_contexts` (verified in `service_class.py::_move_scp`
  3.0.4). `AE.associate` raises `RuntimeError: At least one requested presentation context
  is required` when the AE has no requested contexts — and our SCP AE configures **zero**
  requested contexts (verified empirically against the installed 3.0.4). The exception is
  caught by pynetdicom's `attempt` wrapper, which sends a C-MOVE final with **status
  0xC515** and a *misleading* error message (“handler … yielded an invalid destination
  address”), so the peer sees a failure that looks like our handler's fault. Fix: give
  the SCP AE requested storage contexts at AE build time. `AllStoragePresentationContexts`
  has 170 items — over pynetdicom's 128-item requested-context limit — so the standard
  120-class `StoragePresentationContexts` is requested (each with the configured transfer
  syntaxes). Regression-tested with an in-process C-MOVE round-trip (client → archive →
  destination `storescp`), which also makes F3's `A801` “unknown move destination” path
  reachable for the first time.

### 4.12 Non-Docker (bare) deployment — the service must run without Docker

The standalone entry point (§4.1) has no Docker-specific dependency, so the full DICOM
service (SCP + poller) runs on bare metal / VMs / dev boxes — **the same single way as in
Docker**:

- **Run it:** `python -m dicom_server.dicom_service` (reads the same optional tuning env
  vars, same config row, same healthcheck port 11112). The web app continues to
  create/poll job rows against the same DB — the container boundary is optional, the
  job-row contract is not.
- **Supervise it (Linux production):** a `systemd` unit (or supervisord) with
  `Restart=always` gives the same supervision the container gets:
  ```ini
  [Unit]
  Description=DICOM SCP + Q/R executor
  After=network.target postgresql.service
  [Service]
  WorkingDirectory=/opt/draw-client
  # EnvironmentFile=/etc/draw-client/dicom.env   # optional tuning vars only
  ExecStart=/opt/draw-client/venv/bin/python -m dicom_server.dicom_service
  Restart=always
  [Install]
  WantedBy=multi-user.target
  ```
  (Windows/dev: `python -m dicom_server.dicom_service` in a console or Task Scheduler.)
- **Stop/start semantics outside Docker:** `systemctl restart dicom-scp` (or stop/start the
  process) — this is how decision §7.1's "user can stop/start the service" is met without an
  in-band control channel; the UI start/stop buttons are deprecated, and the read-only
  status panel (heartbeat) works identically.
- **Development:** run the same script in a terminal next to `runserver`. There is no
  in-process fallback (the `apps.py` autostart thread is removed, §4.8) — one extra
  process, but exactly the same code path as production.
- **Cutover note:** in a bare deployment there is no `dicom-scp` container to add; the
  cutover reduces to: deploy the code, create the service unit, start it, and verify exactly
  one listener on 11112 (`ss -ltnp | grep 11112`).

### 4.13 Job-row retention (Celery beat)

`DicomQueryResult.result_data` and the job rows accumulate without bound. **Decision
(§7.3): a periodic Celery beat task, not a management command** — extend the existing
`app.conf.beat_schedule` in `draw_client/celery.py`:

- New task `dicom_server.tasks.cleanup_expired_job_rows`
  (`@app.task(bind=True, ignore_result=True)`), scheduled daily (e.g. 02:30 via `crontab`,
  next to the existing `check-storage-limits-every-10-minutes` entry).
- Deletes, per model, only rows in **terminal status** (`completed`/`failed`/`partial`/
  `cancelled`) older than `DICOM_JOB_RETENTION_DAYS` (env, default **90**):
  `DicomQuery` (cascades to `DicomQueryResult`), `DicomRetrieveJob`, `DicomPushJob`,
  `DicomConnectionTest`. `pending`/`in_progress` rows are never touched by the cleanup
  (the §4.3 stale-claim logic owns those).
- Never touches `DicomServerConfig`, `RemoteDicomNode`, `DicomServiceStatus`, or the
  Patient/Study/Series/Instance tables — retention is job-history only.
- Runs on the existing celery stack (the celery-beat container already executes the
  schedule); the task is a small number of batched `delete()` calls — no per-row ORM churn.

### 4.14 Conformance statement (current situation — draft for integration docs)

Per the SOP-class/transfer-syntax guide, a storage-SCP conformance statement must answer
*which SOP classes, in which role, with which transfer syntaxes*. Published (F17) in
`docker_install/README.md` ("DICOM Conformance Statement" section) and
`dicom_server/CONFIG_SETTINGS_GUIDE.md`; it describes the current code after the P0
conformance fixes (F20/F21/F25, the lossless-JPEG import-clarity fix, and F26's stable
implementation identity) and the P1 fixes (F16 error comments, F18 series-trigger
dedup guard):

> **Application Entity:** `DRAW_SCP` (configurable via *DICOM server config*), port 11112
> (configurable), TCP, no TLS. Implementation Class UID
> **1.2.826.0.1.3680043.9.9999.1.1**, Implementation Version Name **DRAWS** — a
> stable self-defined identity (F26; the 9999 segment marks an unregistered
> self-defined UID base), so it no longer changes when pynetdicom is upgraded.
>
> **SOP classes (inbound, SCP role):**
> - *Storage SCP:* **all storage SOP classes** (CT, MR, US, DX, SC, Secondary Capture,
>   RT structures/plans/dose, structured reports, enhanced variants, … — every class in
>   pynetdicom's `AllStoragePresentationContexts`). Result 3 “abstract syntax not
>   supported” is not producible on this AE while Q/R is enabled.
> - *Verification SCP (C-ECHO):* 1.2.840.10008.1.1.
> - *Query/Retrieve SCP:* Patient Root (1.2.840.10008.5.1.4.1.2.1.{1,2,3} =
>   FIND/MOVE/GET) and Study Root (1.2.840.10008.5.1.4.1.2.2.{1,2,3} =
>   FIND/MOVE/GET). Patient-Only and Study/Patient/Compound Root models:
>   **not supported**.
> - *Query/Retrieve SCU (outbound jobs, after F27):* the QR association requests the
>   120-class standard storage set (with the configured accept transfer syntaxes) so the
>   remote C-GET-SCP can be granted the C-STORE-SCU role for C-GET sub-operations, plus
>   the node-model C-MOVE/C-GET context and all three C-FIND models (126 requested
>   contexts, under the 128 DICOM limit). C-MOVE sub-operations arrive on a separate
>   association the remote opens to us (no role inversion needed there).
>
> **Transfer syntaxes (accepted, per context):**
> | Syntax | UID | Default |
> |---|---|---|
> | Implicit VR Little Endian | 1.2.840.10008.1.2 | on (mandatory fallback; F25 keeps it on) |
> | Explicit VR Little Endian | 1.2.840.10008.1.2.1 | on |
> | JPEG Baseline (Process 1) — **lossy** | 1.2.840.10008.1.2.4.50 | on |
> | JPEG Lossless, 1st-Order Prediction | 1.2.840.10008.1.2.4.70 | on |
> | JPEG Lossless legacy (Process 14) | 1.2.840.10008.1.2.4.57 | on |
> | JPEG 2000 (Lossless Only) | 1.2.840.10008.1.2.4.90 | off |
> | RLE Lossless | 1.2.840.10008.1.2.5 | off |
> | Explicit VR Big Endian (retired) | 1.2.840.10008.1.2.2 | off |
>
> **Not supported:** JPEG Extended (Process 2/4, 1.2.840.10008.1.2.4.51), JPEG 2000
> lossy-capable (1.2.840.10008.1.2.4.91), Deflated Explicit VR Little Endian
> (1.2.840.10008.1.2.1.99). A peer whose only viable encoding is an unsupported one
> (e.g. JPEG Extended-only, lossy JPEG 2000-only) cannot send to us; the standard
> fallback (decompress to Implicit VR LE, which every sender must be able to offer) is
> the remedy.
>
> **C-STORE policy (PS3.4 B.4.3.2 storage-SCP conformance):** storage level 2 — the
> received data set is stored as received; no elements are coerced, no private or
> optional attributes are discarded; we never return B000/B006/B007 warnings. Failed
> C-STORE responses carry an Error Comment (and, for the SOP-class-mismatch case, an
> Offending Element) so the sender's log explains the refusal (F16). Duplicates
> (same SOP Instance UID) **replace** the stored instance (upsert). **Lossy Image
> Compression (0028,2110):** never validated, never rejected; lossy-compressed series
> are accepted when a lossy transfer syntax is enabled and stored as sent; lossiness is
> one-way and is not corrected or re-encoded at any point (de-identification writes a
> separate copy; the stored original is untouched). Series-completion detection is
> heuristic (association-close, F18) — we assume each series arrives within a single
> association per modality.
>
> **C-GET SCP:** supported on the same AE; the C-GET-SCU must include the SCP/SCU Role
> Selection item on the storage classes (PS3.4 requirement); after F20 the storage
> contexts are role-dual (`scu_role=True, scp_role=True`), so plain C-STORE push and
> C-GET coexist on the same AE title.
>
> **C-MOVE SCP:** supported (after F21: requested storage contexts are registered on the
> AE, so the sub-operation association to the move destination can be established). The
> move destination is resolved from the `RemoteDicomNode.incoming_ae_title` registry;
> unknown destinations get **A801**. The reverse-direction dependency (F15) applies:
> the requesting system must be reachable and registered for incoming C-STORE.
>
> **Storage Commitment (N-CREATE):** not supported (explicit non-goal).
>
> **Association acceptance policy:** calling-AE validation against the registered node
> table (unknown calling AEs rejected with A-ASSOCIATE-RJ source 1 / reason 3); the
> called AE is *not* strictly enforced by default (`require_called_aet=False`), but
> strict PS3.8 §9.1 checking is a config flag (`DicomServerConfig.require_called_aet`;
> when on, a mismatching called AE is rejected at ACSE level with reason 0x07 — takes
> effect on service restart, verify every sender's called AE with a C-ECHO first);
> maximum
> associations and PDV size per pynetdicom defaults.

### 4.15 Association logging cross-check (pii.services “Reading a DICOM Association Log”,
<https://pii.services/posts/reading-an-association-log/>, 2026-12-05)

The guide's reading procedure (find the association → AC or RJ → line up the contexts →
note identities/limits → follow each operation by Message ID and status → check the
ending) was checked against what our setup actually records. Verdict: **the DIMSE (data)
layer is logged well; the ACSE (association) layer is not.**

*What is logged today (and where):*
- **Per-operation DIMSE log (guide step 5) — good.** `DicomTransaction` DB rows carry
  transaction type, status, calling/called AE, remote IP:port, patient/study UIDs; written
  by the C-FIND/C-GET/C-MOVE handlers and the C-ECHO/C-STORE paths (via Celery, so the
  rows land regardless of which process served the association). Our own handler logs add
  per-C-STORE instance outcomes (success/validation/write failure) at INFO, including the
  “calling AE not authorized” rejection with the peer's IP.
- **Association accept/reject — partial.** `DicomTransaction` already carries an
  `ASSOCIATION` row per accepted/rejected/aborted association (status + calling AE +
  remote IP, with an `error_message` on our reject path); but pynetdicom's own
  accept/reject/abort lines reach the log only as “Accepting Association” /
  “Rejecting Association” / “Aborting Association” / “Association Released” at INFO (they
  reach `docker logs dicom-scp` / the bare-metal journal via the service's stdout), and
  the reject **result/source/reason** is *not* in pynetdicom's line — our
  `EVT_REQUESTED` handler's rejection log (calling AE + peer IP + reason) is the only
  reason text, and it only covers *our* reject path (AE validation), not pynetdicom's
  own (max-associations → source 2 reason 2, protocol version → source 2 reason 1…).
- **Ending (guide step 6) — partial.** Clean releases and aborts are logged; a **silent
  TCP close** (no release, no abort — the guide's “most often a firewall, load balancer or
  application timeout”) is *not* distinguishable at INFO: pynetdicom only logs the
  connection close at DEBUG.
- **Contexts (guide step 3) — not logged at any level.** pynetdicom never logs per-context
  negotiation results; they exist only on the `association.accepted_contexts` /
  `rejected_contexts` objects. So “which SOP classes / transfer syntaxes did this peer
  actually get” is invisible in every log we keep.
- **Storage/application aftereffects (the guide's “what the log can't tell you”)** — we do
  have the application side: the `DicomTransaction` rows plus the series/instance tables
  and the Task2→3→4 pipeline logs (`logs/rule_based_segmentation.log`, named volume
  `logs`). Joining “association ended” to “what was stored” today requires the SOP
  Instance UID as the bridge.
- **Where the logs live:** DICOM association + handler logs → dicom-scp stdout →
  `docker logs dicom-scp` (Docker) or stdout redirect / journal (bare metal); Django web
  and celery logs (including the job worker's QR execution and retention task) →
  `logs/dicom_server.log` + `logs/celery.log` on the `logs` named volume. The
  `DicomServerConfig.logging_level` DB field is **wired up but only affects our own
  `dicom_server.*` logger** (`dicom_scp_service.py` lines 78/130) — it does not touch
  pynetdicom's loggers, so the UI's “DEBUG” choice adds nothing to the association trace
  (F24).

*New findings (F22–F28 — see the consolidated To-Do list, Appendix A):*
- **F22 — no INFO-level association summary with per-context results (medium, ops).** Add
  a small `EVT_ACCEPTED` (and `EVT_REQUESTED` for our rejects) handler in the service that
  logs one structured INFO block per association: calling/called AE, peer IP:port, and
  per context: abstract syntax (name), result (accepted / abstract-syntax-not-supported /
  transfer-syntaxes-not-supported / user-rejection), chosen transfer syntax. `Association`
  exposes `accepted_contexts` / `rejected_contexts` / `socket.remote_address` / the ACSE
  result, so this is pure logging. This makes the guide's steps 1–3 possible at our default
  log level and makes future “why didn't that modality's JPEG work” debugging a grep
  instead of a DEBUG-log replay.
- **F23 — association-level audit enrichment (low).** *Correction:* `DicomTransaction` does
  cover association events — the accepted/rejected/aborted handlers already write
  `ASSOCIATION` rows (SUCCESS / REJECTED / ABORTED, with an `error_message` on our
  reject path). What is missing: (a) the ACSE **result/source/reason** triple for
  pynetdicom's own rejections (max-associations, protocol version) — today only our
  AE-validation rejection carries a reason; (b) per-context results on the row (that
  is F22's log summary; optionally also persisted). Remaining work: capture the ACSE
  reject reason into the `error_message` of the rejection row, and log (F22) the
  per-context results. Silent closes stay log-only (no DB row).
- **F24 — `logging_level` doesn't reach pynetdicom (low).** Wire the same DB field to the
  `pynetdicom` logger hierarchy (`dicom_service.py` / service startup) so the UI's level
  choice actually controls DIMSE/association verbosity (DEBUG would add pynetdicom's
  per-operation C-STORE/echo lines and the connection-close line). Keep INFO as default.
- **F25 — Implicit VR Little Endian must not be disable-able (low, conformance).** PS3.5
  §10.1: every implementation supports Implicit VR LE, and a receiver must not reject all
  of a SOP class's contexts for transfer-syntax reasons — which breaks if the operator
  turns off both `support_implicit_vr_little_endian` and
  `support_explicit_vr_little_endian` while a peer offers only implicit for a class. The
  model's `validate_storage_syntaxes()` guard only checks “at least one syntax”. Make the
  implicit flag required (remove the toggle, or `clean()` reject `False` with a clear
  message), and say so in the conformance statement.
- **F26 — implementation identity is pynetdicom's default (low, docs/identity).** We
  present pynetdicom's own Implementation Class UID (…3811.3.0.4) and version
  PYNETDICOM_304 — it changes with every pynetdicom upgrade, so a peer's log matched
  against the conformance statement goes stale. Optionally set a stable self-defined UID
  under our own enterprise root on the AE (`ae.implementation_class_uid = …`,
  `ae.implementation_version_name = 'DRAWS'`) and document that pair in §4.14.
- **F27 — outbound C-GET was structurally broken: storage contexts were *supported*,
  not *requested* (high, functional).** `query_retrieve_service.py` registered the 120
  storage classes via `AE.add_supported_context(...)` on the QR SCU's AE. Supported
  contexts only matter when *we* are the acceptor; on an outbound association only the
  **requested** set goes on the wire. The remote C-GET-SCP can only be granted the
  C-STORE-SCU role on a storage context we requested (with the role-inversion ext_neg
  the service already sends), so every outbound C-GET failed its first sub-operation
  with “No presentation context for 'CT Image Storage' … for the SCU role” and the job
  ended `0xA702`. Verified empirically against pynetdicom 3.0.4 (in-process peer +
  standalone repro) on 2026-12-05. Fix (landed): request the storage set with the
  configured accept TS, and cap the requested list at the 128-context DICOM limit by
  keeping only the node's Q/R model Move/Get contexts (1 echo + 3 find + 2 move/get +
  120 storage = 126). The node model is now passed to `DicomQueryRetrieveService(
  remote_node=…)` at all three poller call sites. Regression-tested: `QRRequestedContextsTest`
  (4 tests) + the live outbound C-GET job in `test_integration_live.py`.
- **F28 — `_handle_association_released`/`_aborted` crashed on a non-trigger result
  (medium, robustness).** `result['triggered_series']['series_uid']` assumes the
  `finalize_series_for_ae_title` outcome carries `series_uid` — true only for a fresh
  `triggered` result. A `skipped_duplicate` (F18's atomic claim already spent — e.g.
  series fully read in an earlier run) or `error` result has no key → `KeyError` in the
  released/aborted event handler on every such association close (observed in the live
  suite on 2026-12-05). Fix (landed): log defensively via `info.get('series_uid')` and
  report the trigger outcome status instead.

---

## 5. Migration / Rollout Plan

Designed so every step is reversible and the DICOM port has exactly one owner at all times.

1. **Phase 0 (this repo, no deployment change):** land all code (handler fixes, standalone
   entry point, models + migration, views, templates, compose additions commented or
   inert). Everything up to the cutover commit is behavior-preserving: old deployments
   keep their in-process SCP until the cutover image is deployed.
2. **Phase 1 (deploy new image, old topology):** image with all code is live;
   `django-web` still owns 11112 via legacy autostart; the `dicom-scp` service is **not**
   in the compose file yet (or is present but stopped). Verify web + DICOM unchanged.
3. **Phase 2 (cutover — one step, same image, same `docker compose up`):** the cutover
   commit contains **both** the `dicom-scp` service block (install example compose, since
   only it publishes 11112) **and** the `apps.py` autostart removal — so the port has
   exactly one owner from the first second: start `dicom-scp`, remove port 11112 from
   `django-web`, `docker compose up -d`. No environment variables to set. Order inside the
   compose file guarantees `migrate` (and thus the new migration) has run before
   `dicom-scp` starts. Verify:
   - C-ECHO from a workstation to host:11112.
   - Modality/PACS C-STORE push (check `dicomdata` + DB registration).
   - UI: query → retrieve (C-MOVE) → confirm instances stored and job `completed`
     with reconciled counts.
   - UI: Send Files (outbound C-STORE) to a test node.
   - `docker compose restart django-web` while a modality association is open → DICOM port
     must stay up (owned by `dicom-scp`).
4. **Phase 3 (cleanup, later release):** remove deprecated start/stop UI, update
   `docker_install/README.md` + `QUERY_RETRIEVE_SETUP.md` + `CONFIG_SETTINGS_GUIDE.md`.

**Non-Docker deployments:** the phases above describe the Docker install. A bare
deployment follows the same code path (§4.12): deploy the code, run
`python -m dicom_server.dicom_service` under a service manager (systemd unit included),
verify a single listener on 11112. Rollback is the same in reverse.

**Rollback:** remove/stop `dicom-scp`, restore `ports: 11112` on `django-web`, and
redeploy the **previous image** (its `apps.py` still autostarts the SCP in-process — no
environment variable to unset), `docker compose up -d`. No data migration is involved
(schema is purely additive: new tables + new columns).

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
  - Inbound C-MOVE to our SCP with **no matching instances** → final `0x0000` with zero
    sub-operations (regression for §4.11 F1).
  - Inbound C-MOVE with an **unknown move-destination AE** → `0xA801` (regression for
    §4.11 F2/F3).
  - Inbound C-GET with matches → instances delivered; with no match → `0x0000`
    (regression for §4.11 F4).
  - Inbound C-STORE with `trigger_processing_chain` on and a flat/timestamp/no-validate
    config → instance is still registered in the DB and series state is tracked
    (regression for §4.11 F8).
  - Aborted association (client sends A-ABORT mid-series) → the AE's in-progress series
    is finalized/triggered (regression for §4.11 F9).
  - Partial outbound C-MOVE (remote reports final `0xB000` with some failed sub-ops)
    → job reconciles to `partial`/`completed`, not `failed` (regression for §4.11 F10).
  - Outbound C-MOVE where one stored file is unreadable → that sub-operation is reported
    as failed (pynetdicom counters), not silently dropped (regression for §4.11 F11).
  - C-STORE with an unauthorized calling AE → status `0xA710` (Not Authorized), not
    `0xA700`; with a parseable-but-invalid dataset → `0xA900` (Data Set does not match
    SOP Class), not `0xC000`; with an injected storage failure (mocked `open()`/`OSError`)
    → `0xA701`, and a mocked Celery-broker failure after a successful write still returns
    `0x0000` (regression for §4.11 F13).
  - Re-send a SOP Instance that already exists (VMS failure-resend pattern) → DB rows are
    refreshed (upsert), file overwritten, series tracking/reconciliation unaffected
    (regression for §4.11 F14).
  - Association rejection via `send_reject` in `EVT_REQUESTED` for an unlisted calling AE
    and a disallowed IP (client sees `is_established == False`).
  - Fake remote SCP: C-FIND returns N studies; C-MOVE destination = our SCP → poller
    executes job, instances stored, job reconciled to `completed` with correct counts.
  - C-MOVE where the "remote" cannot reach our move destination → job `failed` with the
    actionable message (regression test for the `8cd4c16` fix).
  - Poller crash mid-job (kill process) → stale claim recovered, re-run is idempotent
    (duplicate SOP UIDs skipped).
- **Live end-to-end suite (`dicom_server/tests/test_integration_live.py`, 2026-12-05):**
  boots the *real* standalone service (`python -m dicom_server.dicom_service` as a
  subprocess, via `integration_settings.py`) against a test PostgreSQL DB, then drives it
  with external peer tools — DCMTK CLIs when `$DICOM_PEER_TOOLS_DIR` is set, otherwise
  the pynetdicom venv CLIs (`echoscu`/`storescu`/`findscu`/`getscu`/`movescu`).
  Coverage: inbound C-ECHO / C-STORE (file + DB registration) / C-FIND (study +
  patient level, via `-w` response files) / C-GET (files delivered to `-od`) / C-MOVE
  (destination fixture receives the instances); outbound via job rows + poller:
  `DicomConnectionTest` C-ECHO, `DicomQuery` C-FIND, `DicomRetrieveJob` C-GET (instances
  land in storage via the sub-operation C-STORE handler) and C-MOVE (remote moves the
  study to the live listener). Skips cleanly when PostgreSQL or the Celery broker are
  unavailable. UIDs carry a per-run digits-only suffix (letters would be sanitised to
  `_` in file/directory names by both the peer CLIs and the storage layer), and
  `tearDownClass` deletes the committed fixture rows (singleton configs, job rows,
  run-prefixed DICOM objects) so `--keepdb` re-runs stay clean for the other suites.
- **Manual E2E checklist (staging with real nodes):** C-ECHO, inbound C-STORE (VARIAN
  RTSTRUCT + CT from scanner), STUDY-level C-FIND, C-MOVE retrieve, series push, redeploy
  django-web mid-association.
- Existing test suite must stay green. (The three long-standing "baseline" failures
  were actually stale tests, fixed 2026-12-05: `test_port_validation` assumed the
  old 1024 port minimum — the model's range was deliberately widened to 1–65535 in
  `8f795ad`, before the test file was added in `38bfd74`; `test_ae_list_loads` /
  `test_ae_list_displays_titles` still asserted the old AE-titles page, which
  `allowed_ae_titles` replaced with an intentional legacy redirect to
  `remote_nodes_list`. The tests now pin the actual behavior — full suite: 206
  tests, 0 failures.)

---

## 7. Decisions (resolved 2026-12-04)

1. **UI service start/stop: deprecate entirely.** The service is "always on"; stop/start
   is an OS-level operation — `docker compose restart dicom-scp` in Docker, service-manager
   restart outside (see §4.12). The UI keeps a read-only status panel fed by the heartbeat;
   the start/stop/restart buttons and their endpoints are removed (Phase 3). *This must
   not make the service un-runnable without Docker — §4.12 covers bare deployments.*
2. **C-ECHO: queued** via `DicomConnectionTest` (§4.6) — uniform with the other job types;
   no synchronous C-ECHO path in the web view.
3. **Job-row retention: Celery beat periodic task** (no separate management command —
   reuse the existing beat wiring in `draw_client/celery.py`). Deletes terminal job rows
   older than 90 days (`DICOM_JOB_RETENTION_DAYS`, default 90) — see §4.13.
4. **`DicomPushJob`: separate model** (not a generalized `DicomTransferJob`) — less churn,
   existing UI/queries untouched.
5. **Poll defaults confirmed:** `DICOM_QR_POLL_INTERVAL=1.5`, `DICOM_QR_WORKERS=2`,
   `DICOM_JOB_STALE_SECONDS=1800`.
6. **C-CANCEL support (§4.11 F5): deferred** to a separate ticket — long C-MOVEs already
   complete despite the missing handling; low impact. Commit #1 therefore covers
   F1–F4, F6–F11, F13–F14 (F5 explicitly out of scope).

---

## 8. Implementation Order (proposed commits)

| # | Commit | Contents |
|---|---|---|
| 1 | `handlers: fix pynetdicom C-MOVE/C-GET handler contract + NEMA §F.4.2.3.4 conformance + remove IP validation` | §4.11 F1–F4, F6–F11, F13–F14 fixes with integration regressions; **remove** `require_ip_validation`/`allowed_ip_addresses` (model + migration, `_validate_remote_ip`, both call sites, form + config UI) per F7 decision. F5 (C-CANCEL) is explicitly out of scope — deferred per decision §7.6. Pre-existing issues; safe to land before any topology change |
| 2 | `models: add DicomPushJob + DicomConnectionTest + claim/heartbeat fields` | 2 new models; `claimed_at`/`worker_id` on `DicomQuery` and `DicomRetrieveJob`; heartbeat field on `DicomServiceStatus`; `DicomQuery.mark_started()`; one migration, no behavior change |
| 3 | `dicom_server: add standalone DICOM service entry point` | `dicom_server/dicom_service.py` — `django.setup()` bootstrap + SCP listener thread (death detection → non-zero exit) + poller + claim logic + per-thread DB hygiene; unit tests. Inert until composed |
| 4 | `qr views: queue query/retrieve/push/connection-test jobs` | View refactor (views create rows; services execute against existing rows, §4.10) + status endpoints; `cstore_push_service` progress hooks |
| 5 | `templates: poll job status instead of blocking` | QR templates polling (incl. `remote_nodes_list.html` test button) |
| 6 | `deploy: dicom-scp container + remove in-process autostart + cutover config` | Compose service block (both files; optional tuning env vars only), `apps.py` autostart thread **removed** (lands in the same image as the container — §4.8/§5 Phase 2), healthcheck, README updates. No entrypoint change needed (the `*` fallthrough executes arguments verbatim) |
| 7 | `celery: daily job-row retention task` | `dicom_server.tasks.cleanup_expired_job_rows` + `beat_schedule` entry in `draw_client/celery.py` (§4.13, decision §7.3); terminal-status rows only, 90-day default |

Each commit is independently mergeable and leaves the system functional with the legacy
topology (phases in §5).

---

## 9. Risks and Mitigations

| Risk | Mitigation |
|---|---|
| Port 11112 gap during cutover (autostart removed in the same image as the new container) | Both changes land in one commit / one image / one `docker compose up` (§4.8, §5 Phase 2); `depends_on` on `migrate` + healthcheck; explicit listener verification; rollback = previous image (autostart intact), no env var to unset |
| Poller silently dead while SCP alive (or vice versa) | Heartbeat in `DicomServiceStatus` shown on dashboard; command exits non-zero on listener death so container restarts; healthcheck covers the port |
| Long transfer exceeds stale-claim timeout → duplicate work | `DICOM_JOB_STALE_SECONDS` defaults high (30 min); in-flight `claimed_at` refresh (§4.3); receiver-side dedup (SOP UID check) makes re-runs safe |
| UI polling adds load on web | Polling is a single-row PK read; intervals ≥ 1 s; stop on terminal status |
| Outbound hostnames (`variantps`) unresolvable from new container | `extra_hosts` added to `dicom-scp` in §4.9; connection-test UI gives fast, specific errors |
| Migration on large existing DB | Additive new tables/columns only, no `ALTER` on big tables; standard `migrate` service path |
| Poller threads share Django's process-local DB connection | `connection.close()` per job in each worker thread (§4.1); claim SQL runs in one transaction |
| `dicom-scp` can't reach memcached/RabbitMQ at boot | `depends_on` for both in the compose block (§4.9); AE-validation cache failure would otherwise reject inbound associations |
| Pre-existing C-MOVE/C-GET handler bugs (§4.11) surface during cutover | Fixed and regression-tested in commit #1, before any topology change |

---

## Appendix A — Consolidated To-Do list (all open items, for review & implementation)

Everything below is an open item from the audits and cross-checks in this document
(§4.11 pynetdicom/NEMA/operational-guide cross-checks, §4.14 conformance, §4.15 logging).
Nothing here was part of the implemented 7-commit series + 2 follow-ups. Ordered by
priority tier; within a tier, by risk. “Source” points at the finding's home section.

### A.1 — P0: functional bugs (fix before anything else)

| ID | Item (one line) | Where | Source |
|---|---|---|---|
| **F21** | ✅ DONE (commit `16889f1`). Inbound C-MOVE cannot work: the SCP AE has zero *requested* contexts, so pynetdicom's C-MOVE sub-operation `ae.associate(dest)` raises `RuntimeError` → peer gets C515 with a misleading “invalid destination” message. Fix (done): register the 120-class standard storage set as requested contexts (170-class full set exceeds the 128 cap). Regression-tested with an in-process C-MOVE round-trip. | `dicom_server/dicom_scp_service.py` (AE build) | §4.11 (F21) |
| **F19** | *Retracted before implementation.* The original claim (4.70.1) was wrong: pydicom's `JPEGLosslessSV1` **is** the standard 1.2.840.10008.1.2.4.70, so the code was already correct. Landed the clarity/robustness part: explicit import + also accept the legacy 4.57. | `dicom_server/dicom_scp_service.py` (import) | §4.11 (F19) |
| **F27** | ✅ DONE (2026-12-05). Outbound C-GET structurally broken: the QR SCU's storage contexts were registered as *supported* (inert on an outbound association) instead of *requested*, so the remote C-GET-SCP never got the C-STORE-SCU role and every C-GET failed its first sub-operation with 0xA702. Fixed: request the 120-class storage set (configured accept TS) + keep only the node-model Move/Get contexts so the requested list stays ≤ 128 contexts (126); node model now passed to `DicomQueryRetrieveService(remote_node=…)` at the poller call sites. Tests: `QRRequestedContextsTest` (4) + live outbound C-GET job. | `dicom_server/query_retrieve_service.py`, `dicom_server/dicom_service.py` | §4.11 (F27), Appendix A |

### A.2 — P1: interop / conformance hardening

| ID | Item (one line) | Where | Source |
|---|---|---|---|
| **F20** | ✅ DONE (commit `16889f1`). C-GET storage-context role lock `scu_role=False, scp_role=True` rejects plain C-STORE senders that explicitly propose the SCU role (dcmstow `-x`, some modalities). Change to `scu_role=True, scp_role=True` (dual-role; LUT-verified). Test: C-STORE with role selection + C-GET on the same AE. | `dicom_server/dicom_scp_service.py` (`_configure_sop_classes`) | §4.11 (F20) |
| **F25** | ✅ DONE (commit `16889f1`). Implicit VR Little Endian is the mandatory fallback (PS3.5 §10.1) but is a toggle like everything else; make it non-disable-able (`clean()` guard) and state it in the conformance statement. | `dicom_server/models.py` (+ form) | §4.15 (F25) |
| **F15** | ✅ DONE (2026-12-05). C-MOVE reverse-direction dependency (remote must have an active `incoming_ae_title` registration + a route to our 11112) is now warned about and documented: inline warning in the remote-node form (C-MOVE on but incoming AE unset or "Allow Incoming C-STORE" off) + "C-MOVE reverse direction" troubleshooting section in `QUERY_RETRIEVE_SETUP.md` (incl. the reverse-side C-ECHO verification). | `templates/dicom_server/qr/remote_node_form.html`, `dicom_server/QUERY_RETRIEVE_SETUP.md` | §4.11 (F15) |
| **F18** | ✅ DONE (commit `a6f3489`; grace-seconds option not implemented — the atomic dedup guard covers the documented double-pipeline risk). Series completion heuristically tied to association close (standard: no meaning attached); split/interleaved series can trigger Task2→3→4 early, and there is **no dedup guard** (double trigger = double pipeline run). Document the single-association-per-series assumption; add a `RULE_MATCHED`/`fully_read` guard before triggering; optional `DICOM_SERIES_FINALIZE_GRACE_SECONDS`. | `dicom_server/handlers/c_store_handler.py` (`_trigger_task2_for_series`, `finalize_series_for_ae_title`) | §4.11 (F18) |
| **F28** | ✅ DONE (2026-12-05). `_handle_association_released` / `_handle_association_aborted` crashed with `KeyError: 'series_uid'` whenever `finalize_series_for_ae_title` returned a non-fresh result (`skipped_duplicate` after an F18 claim, or `error`) — the log line assumed `triggered_series` always carried `series_uid`. Fixed: defensive `.get()` + report the trigger outcome status. | `dicom_server/dicom_scp_service.py` | §4.11 (F28) |

### A.3 — P2: observability / diagnostics

| ID | Item (one line) | Where | Source |
|---|---|---|---|
| **F22** | ✅ DONE (commit `8256720`). No INFO-level association summary: per-context negotiation results (accepted / abstract-syntax-not-supported / transfer-syntaxes-not-supported) + chosen transfer syntax are invisible in every log we keep. Add `EVT_ACCEPTED`/`EVT_REQUESTED` handler logging AE pair, peer IP, per-context result + chosen TS (`association.accepted_contexts`/`rejected_contexts`). Makes the pii.services reading procedure (guide steps 1–3) possible at default level. | `dicom_server/dicom_service.py` / `dicom_scp_service.py` | §4.15 (F22) |
| **F23** | ✅ DONE (commit `8256720`). *Scope corrected:* `ASSOCIATION` rows already exist (accepted/rejected/aborted). Remaining: capture the ACSE result/source/reason into the rejection row's `error_message` for pynetdicom's own rejects (max-associations, protocol version); per-context results stay log-only (F22). | `dicom_server/dicom_scp_service.py` | §4.15 (F23) |
| **F24** | ✅ DONE (commit `8256720`). `DicomServerConfig.logging_level` only controls our own `dicom_server.*` logger — wire it to the `pynetdicom` logger hierarchy so the UI's DEBUG actually adds pynetdicom's per-operation + connection-close lines. | `dicom_server/dicom_service.py` / service startup | §4.15 (F24) |
| **F16** | ✅ DONE (commit `a6f3489`). C-STORE failure responses carry no Error Comment / Offending Element: return a status `Dataset` (`Status` + `0000,0902`/`0000,0901`) on the 0xA701 / 0xA900 / 0xC000 paths naming the concrete failure (pynetdicom supports it natively). | `dicom_server/handlers/c_store_handler.py` | §4.11 (F16) |

### A.4 — P3: documentation / conformance publication

| ID | Item (one line) | Where | Source |
|---|---|---|---|
| **F17** | ✅ DONE. Conformance statement published (commit `574578d`): the full §4.14 statement (SOP classes by role, transfer syntaxes with defaults, storage level 2 / no-coercion / no-B000, duplicate-replace, lossy-0028,2110 policy, F16 error comments, F18 single-association heuristic, no Storage Commitment, called-AE leniency) now also lives in `docker_install/README.md` ("DICOM Conformance Statement") and `dicom_server/CONFIG_SETTINGS_GUIDE.md` ("Conformance Statement"). The Phase 3 remainder landed 2026-12-05: standalone-service section in `docker_install/README.md` (compose + bare-metal/systemd, tuning vars, dependencies), `QUERY_RETRIEVE_SETUP.md` rewritten with the current job-row architecture, and the deprecated start/stop UI buttons removed from the dashboard (`service_control` URL stays read-only for old bookmarks; regression test in `test_views.py`). | docs + `templates/dicom_server/dashboard.html` | §4.11 (F17), §4.14, §5, §7 |
| **F26** | ✅ DONE (this commit). The SCP AE now sets a stable self-defined identity — Implementation Class UID `1.2.826.0.1.3680043.9.9999.1.1`, Version Name `DRAWS` (`DicomSCPService._set_implementation_identity`, tested in `test_scp_conformance.py`) — replacing pynetdicom's upgrade-volatile defaults; the pair is documented in §4.14 and both integration docs. | `dicom_server/dicom_scp_service.py` | §4.15 (F26) |
| — | ✅ DONE (2026-12-05). Outbound push now proposes the *configured accept set* per SOP class instead of pynetdicom's default four (implicit/explicit/deflated/big-endian): `_required_storage_contexts` narrows each selected context's TS to `DicomServerConfig.storage_transfer_syntaxes()` (single source of truth shared with the listener + QR service; the narrowing also fixed a silent F12 bug — pydicom 3.x renamed `stop_before_pixel_data` → `stop_before_pixels`, so SOP-class selection never worked). | `dicom_server/cstore_push_service.py`, `models.py` | §4.14 (outbound note) |

### A.5 — P4: deferred / cleanup

| ID | Item (one line) | Where | Source |
|---|---|---|---|
| **F5** | ✅ DONE (2026-12-05). C-CANCEL: the C-MOVE sub-operation loop checks the `event.is_cancelled` property (pynetdicom 3.0.4 auto-matches the cancel's MessageIDBeingRespondedTo; consumed on first read — never read it twice) and yields `(0xFE00, None)`; the framework answers the final `0xFE00` C-MOVE-RSP with honest counters. Regression: `test_cmove_cancel_mid_transfer` (live in-process C-CANCEL; note (0008,0054) is `NumberOfRemainingSuboperations`). | `dicom_server/handlers/c_move_handler.py` | §4.11 (F5, §7.6) |
| — | ✅ DONE (2026-12-05, with F5): deleted dead code `c_move_handler._send_file_to_destination` (pre-F1 rewrite leftover; still used the `AllStoragePresentationContexts` >128-context anti-pattern) and the now-unused imports. | `dicom_server/handlers/c_move_handler.py` | §4.11 (also-noted) |
| — | ✅ Decision made (2026-12-05): strict PS3.8 called-AE checking is now the `DicomServerConfig.require_called_aet` flag (UI toggle, default **off** = keep the documented lenient behavior; on = ACSE-level rejection with reason 0x07, effective on service restart). Wired in `DicomSCPService.initialize()`; regressions in `test_scp_conformance.py` (`RequireCalledAetTest`: default off, flag→AE wiring, live wrong-called-AE rejection). | `dicom_server/models.py` (0026), `dicom_scp_service.py`, `forms.py`, `config.html` | §4.11 (key decisions), §4.14 |

### A.6 — Production incidents (found in live logs, 2026-12-05)

| ID | Item (one line) | Where | Source |
|---|---|---|---|
| **F29** | ✅ DONE (2026-12-05). C-FIND abort crash: when the peer aborts/times out an association, pynetdicom's `send_c_find` yields an **empty `Dataset`** as the status (documented contract). The response loop's else-branch read `status.Status` on it → `AttributeError: 'Dataset' object has no attribute 'Status'`, which masked the real cause (the remote-side abort) in the job's `error_message`. (The pending/success branches survived only because an empty pydicom Dataset is *falsy* — `Dataset` defines `__len__` — so `status and …` short-circuited.) Fix: `getattr(status, 'Status', None)` + a clear `RuntimeError("C-FIND aborted: the peer closed the association or sent an invalid response …")` including the partial-result count; the query row now fails with that message. Regression: `CFindAbortStatusTest` (3 tests). Audited C-ECHO/C-MOVE/C-GET/push for the same pattern: all other sites are guarded (falsy `status and` checks, `_is_fatal_final_status`'s `getattr`); C-FIND was the only unguarded `.Status` access. | `dicom_server/query_retrieve_service.py` | production log (19:29:31), pynetdicom `Association.send_c_find` docs |
| **F30** | ✅ DONE (2026-12-05). Root cause of the repeated "C-FIND aborted" against the Orthanc remote: **Orthanc 1.12 rejects C-FIND from calling AEs not listed in its `DicomModalities` config (A-ABORT) unless `DicomAlwaysAllowFind: true`** — verified against the 1.12 source (`OrthancFindRequestHandler::Handle`) and reproduced with pynetdicom's own `findscu` + a bare probe (every variant aborted, C-ECHO unaffected, empty key values explicitly ignored by Orthanc). Remote-side fix: add the calling AE to `DicomModalities` (or set `DicomAlwaysAllowFind`; C-MOVE needs the analogous move check). Our-side hygiene landed with this: `_build_query_dataset` no longer stuffs ~9 empty "return-tag" attributes into C-FIND requests (no such concept exists; stricter peers need not ignore them — `CFindQueryBuilderTest`); the query-results page now renders the failed state (red badge + `error_message` + Orthanc-specific hint instead of "Found 0 results" + green badge — `test_query_results_failed_state`); troubleshooting recipe in `QUERY_RETRIEVE_SETUP.md`. | `dicom_server/query_retrieve_service.py`, `templates/dicom_server/qr/query_results.html`, `dicom_server/QUERY_RETRIEVE_SETUP.md` | production log (19:46), Orthanc 1.12 source, PS3.4 §C.2.2.2.3 |
| — | Noted (no code change): `Unknown PDU type received '0x47'…` ERROR bursts = a **non-DICOM** peer (bytes decode to ASCII, e.g. an HTTP probe) writing into port 11112; pynetdicom logs one ERROR per 6-byte chunk, aborts the (non-)association cleanly (Evt19) — harmless, but identify the prober on the production host (`tcpdump -nn -A 'tcp port 11112'` + `ss -tanp`). Separate from our own compose healthcheck (TCP-only, no payload). | — | production log (18:08:24) |

### Suggested landing order

1. **One commit (DONE):** F20 + F21 + F25 + F19-clarity (all in
   `dicom_scp_service.py`/`models.py`; together they make the conformance statement in
   §4.14 true, and F21 was the only item that blocked a whole DIMSE role). Landed with
   regression tests in `tests/test_scp_conformance.py`: lossless-JPEG C-STORE accepted on
   4.70, C-STORE-with-role-selection accepted while C-GET is on, and a C-MOVE
   round-trip to an in-process `storescp`.
2. **One commit (DONE):** F22 + F23 + F24 (association observability, small handlers +
   config wiring; tests in `tests/test_association_observability.py`).
3. **One commit (DONE):** F16 + F18 (C-STORE error comments; series-trigger guard;
   tests in `tests/test_cstore_errors_and_series_guard.py`).
4. **Docs commit (DONE):** F17 + F26 (conformance statement published to
   `docker_install/README.md` + `CONFIG_SETTINGS_GUIDE.md`; stable implementation
   identity on the SCP AE). The optional outbound-TS narrowing stays open.
5. **F5 + dead-code removal (DONE):** C-CANCEL in the C-MOVE sub-operation loop + the
   `_send_file_to_destination` dead code, one commit, with `test_cmove_cancel_mid_transfer`.
6. **F27 + F28 + live suite (DONE, 2026-12-05):** the outbound C-GET requested-context
   fix (query_retrieve_service + poller call sites), the release/abort log-line fix,
   and the `test_integration_live.py` end-to-end suite (real service subprocess +
   external peer tools, job-row paths for outbound DIMSE). Full suite: 196 tests
   (the 3 "baseline" failures at the time were fixed 2026-12-05 — see §6; final
   state: 206 tests, 0 failures).
7. **F15 + F17 remainder (DONE, 2026-12-05):** C-MOVE reverse-direction warning
   (remote-node form) + documentation (`QUERY_RETRIEVE_SETUP.md` "C-MOVE reverse
   direction", standalone-service section in `docker_install/README.md`), and the
   Phase-3 cleanup: deprecated start/stop dashboard buttons removed (read-only
   status + deploy-layer restart instructions; `service_control` URL kept for old
   bookmarks) with a dashboard regression test.
8. **Outbound-TS narrowing + `require_called_aet` (DONE, 2026-12-05):** push
   association contexts now offer the configured accept set instead of
   pynetdicom's default four (single source of truth moved to
   `DicomServerConfig.storage_transfer_syntaxes()`, shared by listener, QR
   service and push — this also surfaced a live bug: F12's SOP-class selection
   used pydicom 2.x's `stop_before_pixel_data` keyword, renamed to
   `stop_before_pixels` in pydicom 3.x, so the narrowing silently never worked);
   strict called-AE checking became a config flag (default off).

*Remaining open items:* none. Every P0–P4 item in this appendix is implemented,
retracted (F19), or decided as a config flag (require_called_aet). The one
production-incident crash (F29, C-FIND abort) was fixed 2026-12-05 with
regressions; the non-DICOM-probe noise is identified, not a code issue.
