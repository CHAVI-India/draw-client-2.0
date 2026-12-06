"""
Standalone DICOM service process.

Single foreground process that owns:

* the inbound DICOM SCP listener (C-STORE, server-side C-MOVE/C-GET,
  C-ECHO) — the only process that binds the configured port, and
* the outbound Query/Retrieve job poller (C-FIND, C-MOVE, C-GET,
  C-ECHO connection tests, C-STORE push) — claiming job rows with
  ``SELECT ... FOR UPDATE SKIP LOCKED`` and running them on a small pool
  of worker threads.

Run anywhere (Docker container, systemd unit, dev terminal):

    python -m dicom_server.dicom_service

The process exits non-zero if the SCP listener fails to start or dies,
so a supervisor (Docker restart policy / systemd) restarts it. The web
application is never a required participant: without it the SCP still
accepts C-STORE (it tolerates the status row being absent) and the
poller still executes any job rows that exist.

Environment (all optional):

    DICOM_QR_POLL_INTERVAL   poller idle sleep in seconds (default 1.5)
    DICOM_QR_WORKERS         concurrent job worker threads (default 2)
    DICOM_JOB_STALE_SECONDS  stale-claim timeout (default 1800)
"""

import os

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'draw_client.settings')

import django

django.setup()

import logging
import signal
import socket
import sys
import threading
import time
from datetime import timedelta

from django.db import connection, transaction
from django.utils import timezone

from dicom_server.dicom_scp_service import get_service_instance
from dicom_server.models import (
    DicomConnectionTest,
    DicomPushJob,
    DicomQuery,
    DicomRetrieveJob,
    DicomServerConfig,
    DicomServiceStatus,
)
from dicom_server.query_retrieve_service import DicomQueryRetrieveService

logger = logging.getLogger(__name__)

POLL_INTERVAL = float(os.getenv('DICOM_QR_POLL_INTERVAL', '1.5'))
WORKERS = int(os.getenv('DICOM_QR_WORKERS', '2'))
STALE_SECONDS = int(os.getenv('DICOM_JOB_STALE_SECONDS', '1800'))
HEARTBEAT_INTERVAL = int(os.getenv('DICOM_HEARTBEAT_SECONDS', '30'))
CLAIM_REFRESH_INTERVAL = int(os.getenv('DICOM_CLAIM_REFRESH_SECONDS', '60'))
CONFIG_CHECK_INTERVAL = 15  # seconds
READY_TIMEOUT = 15  # seconds to wait for the port after start


def _worker_id():
    """Stable identifier for this thread (hostname:pid:thread-id)."""
    return f"{socket.gethostname()}:{os.getpid()}:{threading.get_ident()}"


# ---------------------------------------------------------------------------
# SCP listener supervision
# ---------------------------------------------------------------------------

class ScpListener:
    """Wraps DicomSCPService: start readiness, death detection, config sync."""

    def __init__(self):
        self.service = get_service_instance()
        self.config_signature = None
        self.enabled = False  # current config state (service_enabled)

    def _config(self):
        try:
            return DicomServerConfig.objects.get(pk=1)
        except DicomServerConfig.DoesNotExist:
            return None

    def _signature(self, cfg):
        """Identity of the settings that require a listener restart."""
        return (cfg.ae_title, cfg.host, cfg.port)

    def start(self):
        """Start the listener and wait until the port accepts connections."""
        ok = self.service.start()
        if not ok:
            return False

        cfg = self._config()
        host = cfg.host if cfg and cfg.host not in ('0.0.0.0', '::') else '127.0.0.1'
        port = cfg.port if cfg else None
        if port is None:
            return self.alive()

        deadline = time.time() + READY_TIMEOUT
        while time.time() < deadline:
            try:
                with socket.create_connection((host, port), timeout=2):
                    self.config_signature = self._signature(cfg)
                    logger.info(
                        f"DICOM SCP listener ready on {cfg.host}:{port} "
                        f"(AE title: {cfg.ae_title})"
                    )
                    return True
            except OSError:
                time.sleep(0.25)
        return False

    def alive(self):
        thread = self.service.server_thread
        return bool(self.service.is_running and thread is not None and thread.is_alive())

    def stop(self):
        try:
            self.service.stop()
        except Exception:
            logger.exception("Error stopping DICOM SCP listener")

    def boot(self):
        """Start-up: honour the config and start the listener if enabled."""
        self.sync_with_config()
        if self.enabled and not self.alive():
            return False
        if not self.enabled:
            logger.warning(
                "service_enabled is off in config — running without a SCP "
                "listener (poller stays active; enabling it in config will "
                "start the listener)"
            )
        return True

    def sync_with_config(self):
        """
        Watch the config row:
        * service_enabled off  -> stop the listener (poller keeps running)
        * AE title / host / port changed -> restart the listener
        """
        cfg = self._config()
        if cfg is None:
            return

        self.enabled = cfg.service_enabled
        signature = self._signature(cfg)
        if not self.enabled:
            # Record the signature so the periodic sync does not mistake the
            # deliberately-stopped listener for a config drift and keep
            # attempting to (re)start it while the service is disabled.
            self.config_signature = signature
            if self.alive():
                logger.warning("service_enabled is off in config — stopping SCP listener")
                self.stop()
            return

        if self.alive() and signature != self.config_signature:
            logger.warning(
                "SCP configuration changed (AE title/host/port) — restarting listener"
            )
            self.service.restart()
            if self.start():
                self.config_signature = signature
            else:
                logger.critical("SCP listener failed to restart with new configuration")
        elif not self.alive():
            if self.config_signature is None:
                # First sync (boot): a stopped listener is expected state,
                # not config drift — start it quietly.
                if not self.start():
                    logger.critical("SCP listener failed to start")
            else:
                # Listener died after a previous (re)start: try once.
                logger.warning("SCP listener not alive — attempting to (re)start")
                if self.start():
                    self.config_signature = signature
                else:
                    logger.critical("SCP listener failed to (re)start")


# ---------------------------------------------------------------------------
# Job poller
# ---------------------------------------------------------------------------

# Models the poller claims, in round-robin order (connection tests first —
# they are short and keep the UI responsive; longest jobs last).
JOB_MODELS = [DicomConnectionTest, DicomQuery, DicomRetrieveJob, DicomPushJob]

# Per-model ordering field for "oldest pending first".
_MODEL_ORDER_FIELD = {
    DicomConnectionTest: 'created_at',
    DicomQuery: 'initiated_at',
    DicomRetrieveJob: 'initiated_at',
    DicomPushJob: 'initiated_at',
}


def claim_next_pending(model, worker_id):
    """
    Claim the oldest pending row of `model` atomically (SKIP LOCKED).

    Returns the claimed row (status set to in_progress with claim fields)
    or None. Safe to call concurrently from multiple worker threads.
    """
    order_field = _MODEL_ORDER_FIELD[model]
    with transaction.atomic():
        row = (
            model.objects
            .select_for_update(skip_locked=True)
            .filter(status='pending')
            .order_by(order_field)
            .first()
        )
        if row is None:
            return None

        now = timezone.now()
        row.status = 'in_progress'
        row.claimed_at = now
        row.worker_id = worker_id
        if hasattr(row, 'started_at'):
            row.started_at = now
        row.save()
        logger.info("Claimed %s %s (worker %s)", model.__name__, row.pk, worker_id)
        return row


def recover_stale_claims():
    """
    Re-queue (or fail) jobs whose worker went silent past the stale threshold.

    Reads (C-FIND) and retrieves (C-MOVE/C-GET) are re-queued as pending —
    re-running them is safe. Pushes are failed with a clear message because
    a partially-sent C-STORE transfer must be re-initiated deliberately.
    Connection tests are failed (they are short-lived).
    """
    cutoff = timezone.now() - timedelta(seconds=STALE_SECONDS)

    for row in DicomQuery.objects.filter(status='in_progress', claimed_at__lt=cutoff):
        row.status = 'pending'
        row.claimed_at = None
        row.worker_id = ''
        row.save(update_fields=['status', 'claimed_at', 'worker_id'])
        logger.warning("Re-queued stale DicomQuery %s", row.pk)

    for row in DicomRetrieveJob.objects.filter(status='in_progress', claimed_at__lt=cutoff):
        row.status = 'pending'
        row.claimed_at = None
        row.worker_id = ''
        row.save(update_fields=['status', 'claimed_at', 'worker_id'])
        logger.warning("Re-queued stale DicomRetrieveJob %s", row.pk)

    for row in DicomPushJob.objects.filter(status='in_progress', claimed_at__lt=cutoff):
        row.mark_failed(
            "worker lost mid-transfer (stale claim); the transfer may be "
            "partial — review the destination and re-run if needed"
        )
        logger.warning("Failed stale DicomPushJob %s", row.pk)

    for row in DicomConnectionTest.objects.filter(
        status='in_progress', created_at__lt=cutoff
    ):
        row.status = 'failed'
        row.message = "timed out before the service could run the test"
        row.checked_at = timezone.now()
        row.save(update_fields=['status', 'message', 'checked_at'])


def _refresh_claim_loop(row, stop_event):
    """Heartbeat: refresh claimed_at while a job runs (liveness marker)."""
    while not stop_event.wait(CLAIM_REFRESH_INTERVAL):
        try:
            type(row).objects.filter(
                pk=row.pk, status='in_progress'
            ).update(claimed_at=timezone.now())
        except Exception:
            logger.warning("Claim refresh failed for %s %s", type(row).__name__, row.pk)


def _run_connection_test(row, worker_id):
    # Fresh service instance per job -> fresh AE (no stale state across
    # hours of poller life; config may have changed since the last job).
    qr = DicomQueryRetrieveService(remote_node=row.node)
    qr.test_connection(row.node, node_test=row)


def _run_query(row, worker_id):
    qr = DicomQueryRetrieveService(remote_node=row.remote_node)
    try:
        qr.query(
            remote_node=row.remote_node,
            query_level=row.query_level,
            query_params=row.query_parameters,
            user=row.initiated_by,
            query_obj=row,
        )
    except Exception:
        # query() marks the row failed itself and re-raises
        raise


def _run_retrieve(row, worker_id):
    qr = DicomQueryRetrieveService(remote_node=row.remote_node)
    if row.retrieve_method == 'C-MOVE':
        qr.retrieve_move(
            remote_node=row.remote_node,
            study_uid=row.study_instance_uid,
            series_uid=row.series_instance_uid or None,
            user=row.initiated_by,
            job=row,
        )
    else:
        qr.retrieve_get(
            remote_node=row.remote_node,
            study_uid=row.study_instance_uid,
            series_uid=row.series_instance_uid or None,
            user=row.initiated_by,
            job=row,
        )

    # Mark the originating query result as retrieved once the job reaches a
    # terminal success state (the query-results page badges + bulk-select
    # dedup rely on this flag; it was previously never set).
    try:
        from django.utils import timezone
        from .models import DicomQueryResult
        row.refresh_from_db()
        if row.status in ('completed', 'partial') and row.query_result_id:
            DicomQueryResult.objects.filter(pk=row.query_result_id).update(
                retrieved=True, retrieved_at=timezone.now())
    except Exception:  # noqa: BLE001 - badge is best-effort
        logger.exception("Could not mark query result retrieved (job %s)", row.pk)


def _run_push(row, worker_id):
    from dicom_server import cstore_push_service

    if row.selected_file_paths:
        cstore_push_service.send_files_to_node(
            row.remote_node, row.selected_file_paths, job=row
        )
    elif row.series_uids:
        cstore_push_service.send_series_to_node(
            row.remote_node, row.series_uids, job=row
        )
    else:
        row.mark_failed("push job has no files or series to send")
        return

    # The push service leaves the row 'in_progress' on success (it only
    # finalizes on failure paths via mark_failed); close it out here.
    try:
        row.refresh_from_db()
        if row.status == 'in_progress':
            row.mark_completed()
    except Exception:
        logger.exception("Could not finalize push job %s", row.pk)


def _execute(row, worker_id):
    """Run one claimed job with a claim-liveness heartbeat alongside it."""
    stop_refresh = threading.Event()
    refresher = threading.Thread(
        target=_refresh_claim_loop,
        args=(row, stop_refresh),
        daemon=True,
    )
    refresher.start()
    try:
        if isinstance(row, DicomConnectionTest):
            _run_connection_test(row, worker_id)
        elif isinstance(row, DicomQuery):
            _run_query(row, worker_id)
        elif isinstance(row, DicomRetrieveJob):
            _run_retrieve(row, worker_id)
        elif isinstance(row, DicomPushJob):
            _run_push(row, worker_id)
        else:  # pragma: no cover
            logger.warning("Unknown job model: %s", type(row).__name__)
    except Exception:
        logger.exception("Error executing %s %s", type(row).__name__, row.pk)
    finally:
        stop_refresh.set()
        refresher.join(timeout=1)


class JobWorker(threading.Thread):
    """One poller thread: claim the next pending job, run it, release DB."""

    def __init__(self, index, stop_event):
        super().__init__(name=f"dicom-job-worker-{index}", daemon=True)
        self.index = index
        self.stop_event = stop_event
        self.worker_id = _worker_id()

    def run(self):
        while not self.stop_event.is_set():
            row = None
            # Round-robin across job models (each worker starts at a
            # different offset) so no job type starves the others.
            for offset in range(len(JOB_MODELS)):
                model = JOB_MODELS[(self.index + offset) % len(JOB_MODELS)]
                try:
                    row = claim_next_pending(model, self.worker_id)
                except Exception:
                    logger.exception("Claim failed for %s", model.__name__)
                    row = None
                if row is not None:
                    break
            if row is None:
                self.stop_event.wait(POLL_INTERVAL)
                continue

            try:
                _execute(row, self.worker_id)
            finally:
                # Per-thread DB hygiene: drop this thread's connection so
                # the per-thread pool never grows and no half-open
                # connection is reused after a long job.
                connection.close()


def _heartbeat_loop(stop_event):
    """Refresh DicomServiceStatus liveness fields (dashboard + stale check)."""
    while not stop_event.wait(HEARTBEAT_INTERVAL):
        try:
            DicomServiceStatus.objects.filter(pk=1).update(
                last_heartbeat_at=timezone.now()
            )
        except Exception:
            logger.exception("Heartbeat write failed")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def _shutdown_status():
    try:
        DicomServiceStatus.objects.filter(pk=1).update(
            is_running=False,
            service_stopped_at=timezone.now(),
            active_connections=0,
        )
    except Exception:
        logger.exception("Could not write shutdown status")


def main():
    logging.basicConfig(
        level=logging.INFO,
        format='%(asctime)s %(levelname)s %(name)s: %(message)s',
    )

    stop_event = threading.Event()

    def _handle_signal(signum, _frame):
        logger.info("Received %s — shutting down", signum)
        stop_event.set()

    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)

    # Mark this process as the service owner (status row is optional).
    try:
        status, _ = DicomServiceStatus.objects.get_or_create(pk=1)
        status.is_running = True
        status.process_id = os.getpid()
        status.service_started_at = timezone.now()
        status.last_heartbeat_at = timezone.now()
        status.save()
    except Exception:
        logger.exception("Could not write startup status (continuing)")

    logger.info(
        "Starting DICOM service (pid %s): %s poller worker(s), poll %.1fs, "
        "stale-claim %ss", os.getpid(), WORKERS, POLL_INTERVAL, STALE_SECONDS
    )

    # Re-queue / fail claims left behind by a dead worker (e.g. a crash or
    # a previous process that was OOM-killed without cleanup).
    recover_stale_claims()

    listener = ScpListener()
    try:
        ready = listener.boot()
    except Exception:
        logger.exception("Failed to boot the DICOM SCP listener")
        ready = False
    if not ready:
        logger.critical(
            "DICOM SCP listener failed to start (port in use or bad config). "
            "Exiting non-zero so the supervisor restarts this process."
        )
        _shutdown_status()
        sys.exit(1)

    workers = [JobWorker(i, stop_event) for i in range(WORKERS)]
    for worker in workers:
        worker.start()

    heartbeat = threading.Thread(
        target=_heartbeat_loop, args=(stop_event,), daemon=True
    )
    heartbeat.start()

    last_stale_check = time.time()
    last_config_check = 0.0
    while not stop_event.is_set():
        # Only a *crashed* listener is fatal: when the config has the
        # service disabled, a stopped listener is the expected state and
        # the process stays up (poller active) until it is re-enabled.
        if listener.enabled and not listener.alive():
            logger.critical(
                "SCP listener thread died — exiting non-zero so the "
                "supervisor restarts this process."
            )
            break
        now = time.time()
        if now - last_config_check >= CONFIG_CHECK_INTERVAL:
            try:
                listener.sync_with_config()
            except Exception:
                logger.exception("Config sync failed")
            last_config_check = now
        if now - last_stale_check >= 60:
            try:
                recover_stale_claims()
            except Exception:
                logger.exception("Stale-claim recovery failed")
            last_stale_check = now
        stop_event.wait(2)

    # Clean shutdown
    listener.stop()
    for worker in workers:
        worker.join(timeout=10)
    heartbeat.join(timeout=5)
    _shutdown_status()
    logger.info("DICOM service stopped")


if __name__ == '__main__':
    main()
