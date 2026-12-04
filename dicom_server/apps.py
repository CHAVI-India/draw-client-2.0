from django.apps import AppConfig
import logging

logger = logging.getLogger(__name__)


class DicomServerConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'dicom_server'

    def ready(self):
        """
        Called when Django starts up.

        The DICOM SCP no longer starts in-process: it runs as a standalone
        process (``python -m dicom_server.dicom_service``) supervised by the
        container runtime / OS. The only remaining startup work is marking
        the service status stopped when the standalone process has stopped
        sending its liveness heartbeat.
        """
        # Only run in web-server processes, not management commands / migrations
        import sys
        # Check for gunicorn in any argv element (handles 'gunicorn' and 'python -m gunicorn')
        is_gunicorn = any('gunicorn' in arg for arg in sys.argv)
        if 'runserver' not in sys.argv and not is_gunicorn:
            return

        if 'migrate' in sys.argv or 'makemigrations' in sys.argv:
            return

        # Defer database access until after startup using a thread
        import threading

        def cleanup_stale_status():
            import time
            time.sleep(1)
            try:
                from .models import DicomServiceStatus
                status = DicomServiceStatus.objects.filter(pk=1).first()
                # Heartbeat-based staleness: the standalone service writes
                # last_heartbeat_at every 30s. No heartbeat for 5+ minutes
                # means its process died (or was never started).
                if (
                    status is not None
                    and status.is_running
                    and not status.is_heartbeat_fresh
                ):
                    logger.info(
                        "Marking DICOM service stopped: no recent heartbeat "
                        "from the standalone DICOM service process"
                    )
                    status.is_running = False
                    status.active_connections = 0
                    status.save()
            except Exception as e:
                logger.warning(f"Could not check DICOM service heartbeat: {e}")

        thread = threading.Thread(target=cleanup_stale_status, daemon=True)
        thread.start()
