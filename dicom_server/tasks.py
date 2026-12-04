"""
Celery tasks for DICOM server operations.
Handles async database operations to avoid blocking DICOM transfers.
"""

from celery import shared_task
from celery.schedules import crontab
from django.utils import timezone
from datetime import timedelta
import logging

logger = logging.getLogger(__name__)


@shared_task(ignore_result=True, max_retries=3, default_retry_delay=1)
def log_dicom_transaction_async(transaction_data):
    """
    Asynchronously log a DICOM transaction to the database.
    
    This task runs in a Celery worker, preventing database writes from
    blocking DICOM C-STORE operations.
    
    Args:
        transaction_data (dict): Transaction data to log
        
    Returns:
        None (ignore_result=True for performance)
    """
    try:
        from .models import DicomTransaction
        DicomTransaction.objects.create(**transaction_data)
        logger.debug(f"Logged {transaction_data.get('transaction_type')} transaction async")
    except Exception as e:
        logger.error(f"Failed to log transaction async: {str(e)}")
        # Retry on database errors
        raise


@shared_task(ignore_result=True, max_retries=3, default_retry_delay=1)
def update_service_status_async(status_updates):
    """
    Asynchronously update DICOM service status statistics.
    
    Args:
        status_updates (dict): Status fields to update
            - total_files_received: int
            - total_bytes_received: int
            - total_errors: int
            - last_file_received_at: datetime
    """
    try:
        from .models import DicomServiceStatus
        from django.db.models import F
        
        status = DicomServiceStatus.objects.get(pk=1)
        
        # Use F() expressions for atomic updates
        if 'total_files_received' in status_updates:
            status.total_files_received = F('total_files_received') + status_updates['total_files_received']
        
        if 'total_bytes_received' in status_updates:
            status.total_bytes_received = F('total_bytes_received') + status_updates['total_bytes_received']
        
        if 'total_errors' in status_updates:
            status.total_errors = F('total_errors') + status_updates['total_errors']
        
        if 'last_file_received_at' in status_updates:
            status.last_file_received_at = status_updates['last_file_received_at']
        
        status.save()
        logger.debug("Updated service status async")
        
    except Exception as e:
        logger.error(f"Failed to update service status async: {str(e)}")
        raise


@shared_task(ignore_result=True, max_retries=3, default_retry_delay=1)
def update_storage_cache_async(file_size):
    """
    Asynchronously update storage cache in DicomServerConfig.
    
    Args:
        file_size (int): Size of file in bytes to add to cache
    """
    try:
        from .models import DicomServerConfig
        from django.db.models import F
        
        DicomServerConfig.objects.filter(pk=1).update(
            cached_storage_usage_bytes=F('cached_storage_usage_bytes') + file_size
        )
        logger.debug(f"Updated storage cache async: +{file_size} bytes")
        
    except Exception as e:
        logger.error(f"Failed to update storage cache async: {str(e)}")
        raise


@shared_task(ignore_result=True, max_retries=3, default_retry_delay=1)
def update_remote_node_connection_async(node_id):
    """
    Asynchronously update the last incoming connection timestamp for a RemoteDicomNode.
    This prevents blocking C-STORE operations with synchronous database writes.
    
    Args:
        node_id (int): ID of the RemoteDicomNode to update
    """
    try:
        from .models import RemoteDicomNode
        
        RemoteDicomNode.objects.filter(pk=node_id).update(
            last_incoming_connection=timezone.now()
        )
        logger.debug(f"Updated last incoming connection for node {node_id}")
        
    except Exception as e:
        logger.error(f"Failed to update remote node connection async: {str(e)}")
        raise


@shared_task(ignore_result=True)
def check_storage_limits_periodic():
    """
    Periodic task to refresh cached storage usage statistics.
    Runs every 10 minutes to avoid expensive filesystem scans elsewhere.

    NOTE: Storage-limit ENFORCEMENT has been removed. The datastore is
    typically a multi-terabyte network share and max_storage_size_gb is
    an informational quota only: C-STORE never rejects files based on it
    (the old 0xA700 "Refused: Out of Resources" rejection caused peers to
    report "insufficient resources on remote node").

    This task now only:
    1. Scans the storage directory to calculate total usage
    2. Updates cached_storage_usage_bytes (dashboard statistics)
    3. Clears the legacy storage_limit_exceeded flag
    """
    try:
        from .models import DicomServerConfig
        from .storage_cleanup import get_storage_usage
        from dicom_handler.models import SystemConfiguration
        
        logger.info("[STORAGE CHECK] Starting periodic storage usage refresh...")
        
        # Get configuration
        config = DicomServerConfig.objects.get(pk=1)
        system_config = SystemConfiguration.objects.get(pk=1)
        storage_path = system_config.folder_configuration
        
        if not storage_path:
            logger.warning("[STORAGE CHECK] No storage path configured, skipping check")
            return
        
        # Perform filesystem scan
        import time
        start_time = time.time()
        usage = get_storage_usage(storage_path)
        scan_duration = time.time() - start_time
        
        current_usage_gb = usage['total_gb']
        max_storage_gb = config.max_storage_size_gb
        
        logger.info(
            f"[STORAGE CHECK] Completed in {scan_duration:.2f}s: "
            f"{usage['total_files']} files, {current_usage_gb}GB "
            f"(informational quota: {max_storage_gb}GB)"
        )
        
        # Update cached values (statistics for the dashboard only)
        config.cached_storage_usage_bytes = usage['total_bytes']
        config.cached_storage_last_updated = timezone.now()
        
        # Clear legacy enforcement flag (kept for backwards compatibility,
        # but nothing reads it during C-STORE anymore)
        config.storage_limit_exceeded = False
        
        config.save()
        logger.info("[STORAGE CHECK] Storage usage cache refreshed")
        
    except Exception as e:
        logger.error(f"[STORAGE CHECK] Failed: {str(e)}", exc_info=True)
        raise


# Job-history retention (plan §4.13). Terminal-status job rows accumulate
# without bound (query results, retrieve jobs, push jobs, connection tests);
# this beat task prunes them daily. Only terminal rows are touched — the
# poller's stale-claim logic owns pending/in_progress rows.
@shared_task(ignore_result=True)
def cleanup_expired_job_rows():
    """
    Delete job-history rows in terminal status older than the retention
    window (DICOM_JOB_RETENTION_DAYS, default 90).

    Batched per-model deletes (no per-row ORM churn). Never touches
    DicomServerConfig, RemoteDicomNode, DicomServiceStatus, or the
    Patient/Study/Series/Instance tables.
    """
    import os
    from .models import (
        DicomConnectionTest,
        DicomPushJob,
        DicomQuery,
        DicomRetrieveJob,
    )

    try:
        retention_days = int(os.getenv('DICOM_JOB_RETENTION_DAYS', '90'))
    except ValueError:
        logger.warning('Invalid DICOM_JOB_RETENTION_DAYS; using 90')
        retention_days = 90

    cutoff = timezone.now() - timedelta(days=retention_days)

    # Terminal status per model (only these are eligible for deletion).
    terminal = {
        DicomQuery: ['completed', 'failed', 'cancelled'],
        DicomRetrieveJob: ['completed', 'partial', 'failed', 'cancelled'],
        DicomPushJob: ['completed', 'partial', 'failed'],
        DicomConnectionTest: ['success', 'failed'],
    }

    deleted = {}
    for model, statuses in terminal.items():
        qs = model.objects.filter(status__in=statuses)
        # Older-than on the model's created/started timestamp.
        if hasattr(model, 'completed_at'):
            qs = qs.filter(completed_at__lt=cutoff, completed_at__isnull=False)
        elif hasattr(model, 'checked_at'):
            qs = qs.filter(checked_at__lt=cutoff, checked_at__isnull=False)
        else:
            qs = qs.filter(initiated_at__lt=cutoff)
        deleted[model.__name__] = qs.delete()[0]

    logger.info(
        f"[JOB RETENTION] Pruned terminal job rows older than "
        f"{retention_days} days: {deleted}"
    )
    return deleted
