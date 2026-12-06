---
title: Run the system check
summary: One-page health check of scheduled tasks, services, pipelines, and configuration — with filters and auto-refresh.
updated: '2026-12-06'
status: current
audience: admin-staff
------

*Goal: answer, in one screen, "what is working, what is not, and what is
misconfigured?" — for the background tasks (are they enabled, when did they
last run?), the services (worker, beat, DICOM SCP, broker, database, DRAW
API), and the configuration.*

**Prerequisites**

- A logged-in account — **Configuration → System Check** in the top menu

![System Check page](img/system-check.png)

## Reading the page

- **Overall banner** (top): green when everything passes, amber when there
  are warnings, red when any check is failing.
- **Filter chips**: *All / OK / Warning / Fail / Unknown* with live counts.
  Click one to show only those rows — sections with no matching rows
  collapse, so a *Fail* filter jumps straight to the problems.
- **Each row** shows a status dot and badge (**OK** / **WARNING** / **FAIL**
  / **UNKNOWN**) plus a plain-language detail and, where relevant, *when*
  (e.g. "3 minutes ago"). Section headers summarise issues
  (*N fail / N warn / healthy*).
- **Auto-refresh** (top-right toggle) reloads the page every 30 seconds while
  you monitor a recovery.

The page is read-only: every check only *reads* state (the one exception is a
short health probe to the DRAW API, the same request the export task makes).

## What is checked

### Periodic tasks (Celery Beat)

The seven scheduled tasks — **Chain A (DICOM export, every 10 min)**,
**Chain B (DICOM import, every 3 min)**, **Backend cleanup (6h)**,
**Gather statistics (30 min)**, **Reap stuck segmentation jobs (5 min)**,
**Storage usage refresh (10 min)**, and **Prune old job-history rows
(daily)** — each reported as:

- *scheduled?* — a beat entry exists for it (a missing entry means the task
  will **never run**; this is the usual reason an export/import pipeline
  "quietly stops");
- *enabled?* — a disabled entry shows FAIL;
- *last dispatched* — how long ago beat last sent it (warns when stale for
  the expected cadence);
- *last worker run* — the newest recorded result for that task (state,
  duration, and any error carried in the result).

### Services

| Check | How it's determined |
|---|---|
| **PostgreSQL** | direct connection test |
| **RabbitMQ (broker)** | TCP reachability of the broker URL |
| **Memcached** | TCP reachability (cache + sessions) |
| **Celery worker** | control-plane ping through the broker, cross-checked with recent task executions a worker recorded |
| **Celery beat** | how recently beat dispatched *anything* (its own database scheduler stamps each dispatch) |
| **DICOM SCP service** | the service's liveness heartbeat, cross-checked with its *enabled* flag |
| **DRAW API server** | one probe to the API's `/api/health` endpoint, plus bearer-token validity |

### Chain A / Chain B (last runs)

Each step of the export chain (read storage → match template → deidentify →
export) and the import chain (poll/retrieve RTStruct → reidentify) reports its
most recent run: state, duration, worker, and any pipeline error carried in
the task's result (a step can finish "successfully" at the Celery level while
reporting an error inside its result — the check surfaces that).

### DICOM server / segmentation / spatial overlap

Operational signals: datastore usage against the (informational) quota, last
C-STORE received and cumulative transfer errors, each remote node's last
incoming connection, possibly-stuck query/retrieve/push jobs, segmentation
job counts with stuck-job warnings, and RTStructure comparison metrics
coverage.

### Configuration

Completeness checks: DRAW API base URL and client ID set, the DICOM datastore
folder exists where this container looks for it, data-pull start date set,
the DICOM service's enabled flag, and the job-retention env var.

## Troubleshooting

**Q: A periodic task shows *Not scheduled* or *disabled*.**
A: The task is defined in code but has no (or a disabled) beat entry in the
database — beat will never dispatch it. Fix the entry in Django admin
(*Django Celery Beat → Periodic Tasks*) or restore it from deployment config;
the page will turn green on the next dispatch.

**Q: *Enabled*, but *last dispatched* keeps going stale.**
A: Beat is running but not reaching this task — check the beat container/log
and the task's schedule. If *every* task is stale, see the *Celery beat*
service row.

**Q: *Celery worker: no worker responded…*.**
A: The worker process is down (or its broker connection is broken). Restart
the worker container; a live worker answers the ping and records task
results.

**Q: Rows say *results are stored without task names*.**
A: The deployment needs `CELERY_RESULT_EXTENDED=True` in settings plus a
worker restart so results carry their task name; last-run tracking per task
then appears automatically.

**Q: *DRAW API server: unreachable / refusing connections*.**
A: Network route to the API (firewall/VPN), or the API is up but not ready
(HTTP 503 — retry in a minute). A red *DRAW API token* row means the bearer
token expired; the next transfer refreshes it automatically.

## Related

- [Configure the DICOM server](/help/how-to/configure-dicom-server/)
- [Query a remote PACS](/help/how-to/query-remote-pacs/)
- [Monitor automatic DICOM series processing](/help/how-to/monitor-series-processing/)
- [View the Log Console](/help/how-to/view-logs/)
- [Statuses and error messages](/help/reference/statuses-and-errors/)
