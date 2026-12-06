"""
C-STORE handler for receiving DICOM files.
"""

import os
import logging
import time
from pathlib import Path
from datetime import datetime
from threading import Lock

from pydicom import dcmread
from pydicom.errors import InvalidDicomError
from django.utils import timezone
from django.db import transaction as db_transaction

from ..models import DicomTransaction
from dicom_handler.models import SystemConfiguration
from dicom_handler.utils.log_masking import mask_sensitive_data

logger = logging.getLogger(__name__)

def _mask_sensitive_data(data, field_name=""):
    """
    Mask sensitive data for logging purposes.
    """
    if not data:
        return "***EMPTY***"

    # For UIDs, show only first and last 4 characters
    if 'uid' in field_name.lower() and len(str(data)) > 8:
        return f"{str(data)[:4]}...{str(data)[-4:]}"

    # For file paths, show only filename
    if 'path' in field_name.lower():
        return f"***PATH***/{os.path.basename(str(data))}"

    return str(data)


# Series reception tracking for detecting series completion
# Structure: {ae_title: {'current_series_uid': str, 'instance_count': int, 'sop_uids': set, 'last_received': datetime}}
_series_reception_state = {}
_series_state_lock = Lock()


def _status_with_error(status, comment, offending_element=None):
    """F16: build a C-STORE status Dataset carrying an Error Comment.

    pynetdicom's validate_status() copies the returned Dataset's elements
    (Status / OffendingElement / ErrorComment) onto the C-STORE response, so
    the peer's log shows *why* the instance was refused, not just the status
    code. Error Comment is a short LO attribute, so keep it brief; the full
    detail stays in our own logs and the DicomTransaction row.
    """
    from pydicom import Dataset
    ds = Dataset()
    ds.Status = status
    ds.ErrorComment = str(comment)[:64]
    if offending_element is not None:
        ds.OffendingElement = offending_element
    return ds


def handle_c_store(service, event):
    """
    Handle C-STORE request - receive and store DICOM file.
    
    PERFORMANCE OPTIMIZED:
    - Uses event.encoded_dataset() to write raw bytes directly to file
    - Avoids expensive decode/re-encode cycle
    - Only decodes dataset when validation or metadata extraction is required
    
    Args:
        service: DicomSCPService instance
        event: C-STORE event from pynetdicom
    
    Returns:
        int: DICOM status code (0x0000 for success)
    """
    start_time = time.time()
    logger.info(f"[TIMING] C-STORE handler started at {time.time()}")
    
    calling_ae = event.assoc.requestor.ae_title
    remote_ip = event.assoc.requestor.address
    
    try:
        # Use cached config from service to avoid DB query on every file
        # The service config is refreshed periodically by the service itself
        t1 = time.time()
        fresh_config = service.config
        logger.info(f"[TIMING] Got config in {(time.time() - t1)*1000:.2f}ms")
        
        # Validate calling AE if required
        t2 = time.time()
        ae_valid = service._validate_calling_ae(calling_ae)
        logger.info(f"[TIMING] AE validation took {(time.time() - t2)*1000:.2f}ms")
        if not ae_valid:
            logger.warning(f"C-STORE rejected: Calling AE '{calling_ae}' not authorized (from {remote_ip})")
            service._log_transaction(
                'C-STORE',
                'REJECTED',
                event,
                error_message=f"Calling AE '{calling_ae}' not authorized"
            )
            return _status_with_error(0xA710, "Calling AE title not recognized")
        
        # OPTIMIZATION: Only decode dataset if validation or metadata extraction is needed
        # This avoids the expensive decode operation when not required
        t4 = time.time()
        ds = None
        patient_id = None
        study_uid = None
        series_uid = None
        sop_instance_uid = None
        sop_class_uid = None
        
        # Check if we need to decode the dataset
        needs_decoding = (
            fresh_config.validate_dicom_on_receive or
            fresh_config.storage_structure != 'flat' or
            fresh_config.file_naming_convention != 'timestamp'
        )
        
        if needs_decoding:
            # Decode dataset only when necessary
            logger.info(f"[TIMING] Needs decoding check took {(time.time() - t4)*1000:.2f}ms")
            t5 = time.time()
            
            # CRITICAL FIX: Access event.encoded_dataset() first to trigger efficient byte reception
            # Then decode from bytes, which is much faster than event.dataset property
            from pydicom import dcmread
            from io import BytesIO
            
            encoded_data = event.encoded_dataset()
            logger.info(f"[TIMING] Received encoded data ({len(encoded_data)} bytes) in {(time.time() - t5)*1000:.2f}ms")
            
            t5b = time.time()
            ds = dcmread(BytesIO(encoded_data), force=True)
            ds.file_meta = event.file_meta
            logger.info(f"[TIMING] Dataset decode from bytes took {(time.time() - t5b)*1000:.2f}ms")
            logger.info(f"[TIMING] About to start DICOM validation")
            
            # Validate DICOM if required (use fresh config)
            t5a = time.time()
            if fresh_config.validate_dicom_on_receive:
                missing = _validate_dicom_dataset(ds)
                if missing:
                    logger.error(
                        f"C-STORE rejected from {calling_ae} ({remote_ip}): "
                        f"invalid DICOM dataset — missing required tag(s): "
                        f"{', '.join(missing)}"
                    )
                    if fresh_config.reject_invalid_dicom:
                        service._log_transaction(
                            'C-STORE',
                            'REJECTED',
                            event,
                            error_message="Invalid DICOM dataset"
                        )
                        # Update error count asynchronously to avoid blocking
                        from ..tasks import update_service_status_async
                        update_service_status_async.delay({'total_errors': 1})
                        # Per NEMA §F.4.2.3.4.1.4 Table F.4.2-31: the dataset
                        # parsed but is not a valid instance of the SOP Class.
                        return _status_with_error(
                            0xA900,
                            "Data Set does not match SOP Class",
                            offending_element=(0x0008, 0x0016),
                        )
            logger.info(f"[TIMING] DICOM validation took {(time.time() - t5a)*1000:.2f}ms")
            
            # Extract DICOM metadata
            t5b = time.time()
            patient_id = getattr(ds, 'PatientID', None)
            study_uid = getattr(ds, 'StudyInstanceUID', None)
            series_uid = getattr(ds, 'SeriesInstanceUID', None)
            sop_instance_uid = getattr(ds, 'SOPInstanceUID', None)
            sop_class_uid = getattr(ds, 'SOPClassUID', None)
            logger.info(f"[TIMING] Metadata extraction took {(time.time() - t5b)*1000:.2f}ms")
        else:
            logger.info(f"[TIMING] Skipped decoding (took {(time.time() - t4)*1000:.2f}ms to check)")
        
        # NOTE: Storage limit enforcement was removed on purpose. The datastore
        # is typically a multi-terabyte network share and the max_storage_size_gb
        # quota is informational only - C-STORE must NEVER reject instances
        # because of it (previously returned 0xA700 "Refused: Out of Resources",
        # which peers report as "insufficient resources on remote node").

        # Determine storage path (pass ds which may be None)
        t7 = time.time()
        storage_path = _get_storage_path(service, ds, fresh_config)
        os.makedirs(storage_path, exist_ok=True)
        logger.info(f"[TIMING] Get storage path took {(time.time() - t7)*1000:.2f}ms")
        
        # Determine filename (pass ds which may be None)
        t8 = time.time()
        filename = _get_filename(service, ds, fresh_config)
        file_path = os.path.join(storage_path, filename)
        logger.info(f"[TIMING] Get filename took {(time.time() - t8)*1000:.2f}ms")

        # Defense in depth: ensure the resolved path stays inside the storage root
        if not _path_within(file_path, storage_path):
            logger.error(
                f"C-STORE rejected: resolved file path escapes storage root "
                f"(uid fields contained path separators)"
            )
            service._log_transaction(
                'C-STORE',
                'REJECTED',
                event,
                patient_id=patient_id,
                study_instance_uid=study_uid,
                series_instance_uid=series_uid,
                sop_instance_uid=sop_instance_uid,
                sop_class_uid=sop_class_uid,
                error_message="Invalid storage path components"
            )
            return _status_with_error(0xA710, "Invalid storage path (path escape)")
        
        # OPTIMIZATION: Write raw encoded dataset directly to file
        # This is MUCH faster than ds.save_as() as it skips decode/re-encode
        t9 = time.time()
        try:
            with open(file_path, 'wb') as f:
                # Write preamble, prefix, file meta information and raw dataset
                f.write(event.encoded_dataset())
        except OSError as e:
            # Storage failure (disk full, permission, I/O): the instance could
            # not be stored. Per NEMA §F.4.2.3.4.1.4 the SCP must report a
            # storage failure — not "cannot understand" — so peers know the
            # DATA is fine and should re-send.
            logger.error(f"C-STORE storage failed: {str(e)}")
            service._log_transaction(
                'C-STORE',
                'FAILURE',
                event,
                error_message=f"Storage failure: {str(e)}"
            )
            from ..tasks import update_service_status_async
            update_service_status_async.delay({'total_errors': 1})
            return _status_with_error(0xA701, f"Storage failure: {str(e)[:30]}")
        logger.info(f"[TIMING] File write took {(time.time() - t9)*1000:.2f}ms")
        
        file_size = os.path.getsize(file_path)
        
        # Calculate transfer speed
        duration = time.time() - start_time
        transfer_speed_mbps = (file_size / (1024 * 1024)) / duration if duration > 0 else 0
        
        # Log the transaction (use fresh config)
        if fresh_config.log_received_files:
            logger.info(f"C-STORE: Received {mask_sensitive_data(filename, 'file_path')} from {calling_ae} ({file_size} bytes)")
        
        service._log_transaction(
            'C-STORE',
            'SUCCESS',
            event,
            patient_id=patient_id,
            study_instance_uid=study_uid,
            series_instance_uid=series_uid,
            sop_instance_uid=sop_instance_uid,
            sop_class_uid=sop_class_uid,
            file_path=file_path,
            file_size_bytes=file_size,
            transfer_syntax=str(event.context.transfer_syntax),
            duration_seconds=duration,
            transfer_speed_mbps=transfer_speed_mbps
        )
        
        # Update service statistics asynchronously (non-blocking)
        # NOTE: these post-write updates must NEVER change the C-STORE status:
        # the file is already stored and acknowledged, so a broker/cache error
        # here must not make the modality believe the instance was lost
        # (a re-send would only create a duplicate).
        from ..tasks import update_service_status_async, update_storage_cache_async

        try:
            update_service_status_async.delay({
                'total_files_received': 1,
                'total_bytes_received': file_size,
                'last_file_received_at': timezone.now()
            })
        except Exception as e:
            logger.error(f"C-STORE: could not queue service-status update: {e}")
        
        # Incrementally update storage cache asynchronously (non-blocking)
        # Statistics only - used by the dashboard, never gates reception.
        try:
            update_storage_cache_async.delay(file_size)
        except Exception as e:
            logger.error(f"C-STORE: could not queue storage-cache update: {e}")
        
        # Trigger DICOM Handler integration for immediate processing.
        # DB registration / series tracking must NOT depend on the fast-path
        # decode decision above: when the dataset was not decoded (flat +
        # timestamp + validation off), re-read the file we just wrote so the
        # instance is still registered and series completion is still tracked.
        if ds is not None:
            _trigger_dicom_handler_integration(service, file_path, ds, calling_ae)
        elif fresh_config.trigger_processing_chain:
            try:
                # Local import: `dcmread` is function-local when the decode
                # branch above runs, so re-import it here.
                from pydicom import dcmread as _dcmread
                ds = _dcmread(file_path)
            except Exception as e:
                logger.error(f"C-STORE: file written but could not be re-read for "
                             f"DB registration: {e}")
            else:
                _trigger_dicom_handler_integration(service, file_path, ds, calling_ae)
        else:
            logger.debug("[C-STORE] Skipping immediate processing trigger - processing chain disabled")
        
        return 0x0000  # Success
        
    except InvalidDicomError as e:
        logger.error(f"C-STORE failed: Invalid DICOM - {str(e)} — {calling_ae} ({remote_ip})")
        try:
            service._log_transaction(
                'C-STORE',
                'FAILURE',
                event,
                error_message=f"Invalid DICOM: {str(e)}"
            )
        except Exception as log_err:  # noqa: BLE001 - log-and-continue by design
            logger.error(f"C-STORE: could not record FAILURE transaction: {log_err}")
        from ..tasks import update_service_status_async
        try:
            update_service_status_async.delay({'total_errors': 1})
        except Exception as log_err:  # noqa: BLE001 - best-effort counter
            logger.error(f"C-STORE: could not update error counter: {log_err}")
        return _status_with_error(0xC000, "Cannot understand (unparseable data set)")
        
    except Exception as e:
        logger.error(
            f"C-STORE failed: {str(e)} — {calling_ae} ({remote_ip})",
            exc_info=True,
        )
        # The failure-recording path must not itself blow up: if the
        # transaction log is unavailable we still owe the peer a response.
        try:
            service._log_transaction(
                'C-STORE',
                'FAILURE',
                event,
                error_message=str(e)
            )
        except Exception as log_err:  # noqa: BLE001 - log-and-continue by design
            logger.error(f"C-STORE: could not record FAILURE transaction: {log_err}")
        # Update error count asynchronously to avoid blocking (the error
        # counter is best-effort — a broker failure must not crash the
        # failure path itself, F13).
        from ..tasks import update_service_status_async
        try:
            update_service_status_async.delay({'total_errors': 1})
        except Exception as log_err:  # noqa: BLE001 - best-effort counter
            logger.error(f"C-STORE: could not update error counter: {log_err}")
        # Anything reaching here is an infrastructure/storage failure (the
        # storage error paths return earlier), not a data problem.
        return _status_with_error(0xA701, "Unable to perform operation (internal error)")


def _validate_dicom_dataset(ds):
    """
    Validate DICOM dataset has required tags.
    Returns the list of missing required tag names (empty list = valid).
    """
    required_tags = ['PatientID', 'StudyInstanceUID', 'SeriesInstanceUID', 'SOPInstanceUID']
    return [tag for tag in required_tags if not hasattr(ds, tag)]


def _get_storage_path(service, ds, fresh_config=None):
    """
    Determine storage path based on configuration.
    
    Args:
        service: DicomSCPService instance
        ds: DICOM dataset (may be None if not decoded)
        fresh_config: Fresh configuration (optional, will fetch if not provided)
    """
    # Get base path from SystemConfiguration and fresh config for structure
    try:
        from ..models import DicomServerConfig
        system_config = SystemConfiguration.objects.get(pk=1)
        if fresh_config is None:
            fresh_config = DicomServerConfig.objects.get(pk=1)
        base_path = system_config.folder_configuration
    except:
        base_path = '/app/datastore'  # Fallback
        if fresh_config is None:
            fresh_config = service.config  # Fallback to cached
    
    structure = fresh_config.storage_structure
    
    if structure == 'flat':
        return base_path
    
    elif structure == 'patient':
        patient_id = getattr(ds, 'PatientID', 'UNKNOWN') if ds else 'UNKNOWN'
        # Sanitize patient ID for filesystem
        patient_id = _sanitize_for_filesystem(patient_id)
        return os.path.join(base_path, patient_id)
    
    elif structure == 'study':
        study_uid = getattr(ds, 'StudyInstanceUID', 'UNKNOWN') if ds else 'UNKNOWN'
        return os.path.join(base_path, _sanitize_dicom_uid(study_uid))
    
    elif structure == 'series':
        patient_id = getattr(ds, 'PatientID', 'UNKNOWN') if ds else 'UNKNOWN'
        study_uid = getattr(ds, 'StudyInstanceUID', 'UNKNOWN') if ds else 'UNKNOWN'
        series_uid = getattr(ds, 'SeriesInstanceUID', 'UNKNOWN') if ds else 'UNKNOWN'
        
        patient_id = _sanitize_for_filesystem(patient_id)
        
        return os.path.join(
            base_path,
            patient_id,
            _sanitize_dicom_uid(study_uid),
            _sanitize_dicom_uid(series_uid)
        )
    
    elif structure == 'date':
        now = datetime.now()
        return os.path.join(base_path, now.strftime('%Y'), now.strftime('%m'), now.strftime('%d'))
    
    else:
        return base_path


def _get_filename(service, ds, fresh_config=None):
    """
    Determine filename based on configuration.
    
    Args:
        service: DicomSCPService instance
        ds: DICOM dataset (may be None if not decoded)
        fresh_config: Fresh configuration (optional, will fetch if not provided)
    """
    # Get fresh config for naming convention
    try:
        from ..models import DicomServerConfig
        if fresh_config is None:
            fresh_config = DicomServerConfig.objects.get(pk=1)
        naming = fresh_config.file_naming_convention
    except:
        naming = service.config.file_naming_convention if service.config else 'timestamp'
    
    if naming == 'sop_uid' and ds:
        sop_uid = getattr(ds, 'SOPInstanceUID', None)
        if sop_uid:
            return f"{_sanitize_dicom_uid(sop_uid)}.dcm"
    
    elif naming == 'instance_number' and ds:
        instance_number = getattr(ds, 'InstanceNumber', None)
        if instance_number:
            return f"{instance_number:04d}.dcm"
    
    elif naming == 'timestamp':
        timestamp = datetime.now().strftime('%Y%m%d_%H%M%S_%f')
        return f"{timestamp}.dcm"
    
    elif naming == 'sequential':
        # Generate sequential number based on existing files
        # This is a simple implementation - could be improved
        timestamp = datetime.now().strftime('%Y%m%d_%H%M%S_%f')
        return f"{timestamp}.dcm"
    
    # Default fallback
    if ds:
        sop_uid = getattr(ds, 'SOPInstanceUID', datetime.now().strftime('%Y%m%d_%H%M%S_%f'))
    else:
        sop_uid = datetime.now().strftime('%Y%m%d_%H%M%S_%f')
    return f"{_sanitize_dicom_uid(sop_uid)}.dcm"


def _sanitize_for_filesystem(value):
    """
    Sanitize string for use in filesystem paths.
    Replaces special characters with underscores.
    """
    import re
    # Replace any non-alphanumeric characters (except dash and underscore) with underscore
    sanitized = re.sub(r'[^a-zA-Z0-9_\-]', '_', str(value))
    # Remove multiple consecutive underscores
    sanitized = re.sub(r'_+', '_', sanitized)
    # Strip leading/trailing underscores
    sanitized = sanitized.strip('_')
    return sanitized if sanitized else 'UNKNOWN'


def _sanitize_dicom_uid(value):
    """
    Sanitize a DICOM UID for use as a single filesystem path component.

    Valid DICOM UIDs contain only digits and dots, so those are preserved
    (a '..' segment or any path separator is impossible). Values containing
    anything else fall back to the stricter underscore-based sanitizer.
    """
    s = str(value or '').strip()
    if (
        s
        and len(s) <= 256
        and all(c.isdigit() or c == '.' for c in s)
        and '..' not in s
        and s not in ('.',)
    ):
        return s
    return _sanitize_for_filesystem(s)


def _path_within(child_path, parent_path):
    """
    Return True if the normalized child_path is contained within parent_path.
    """
    try:
        parent = os.path.realpath(parent_path)
        child = os.path.realpath(child_path)
        return child == parent or child.startswith(parent + os.sep)
    except Exception:
        return False


def _track_series_reception_and_trigger(ae_title, series_uid, sop_uid, file_path):
    """
    Track series reception and trigger Task2 when a series is complete.
    
    Machines send series sequentially - when we receive a new Series UID for an AE Title,
    the previous series is complete and we can trigger Task2 immediately.
    
    Args:
        ae_title: The calling AE Title
        series_uid: Current series instance UID
        sop_uid: SOP Instance UID of the received file
        file_path: Path to the saved DICOM file
    
    Returns:
        dict: Result with information about any triggered series
    """
    global _series_reception_state, _series_state_lock
    
    triggered_series = None
    
    with _series_state_lock:
        ae_state = _series_reception_state.get(ae_title, {})
        current_series = ae_state.get('current_series_uid')
        
        # If this is a NEW series for this AE Title, the previous one is complete
        if current_series and current_series != series_uid:
            # Previous series is complete - trigger Task2
            logger.info(f"[C-STORE] Series change detected for AE '{ae_title}': "
                       f"'{current_series[:8]}...' -> '{series_uid[:8]}...'")
            triggered_series = _trigger_task2_for_series(ae_title, current_series)
        
        # Update tracking state for current series
        if current_series != series_uid:
            # New series started
            ae_state = {
                'current_series_uid': series_uid,
                'instance_count': 1,
                'sop_uids': {sop_uid},
                'last_received': timezone.now(),
                'file_paths': [file_path]
            }
        else:
            # Continuing same series
            ae_state['instance_count'] += 1
            ae_state['sop_uids'].add(sop_uid)
            ae_state['last_received'] = timezone.now()
            ae_state['file_paths'].append(file_path)
        
        _series_reception_state[ae_title] = ae_state
        
        logger.info(f"[C-STORE] AE '{ae_title}' tracking series '{series_uid[:8]}...': "
                   f"{ae_state['instance_count']} instances received")
    
    return {
        'current_series': series_uid,
        'instance_count': ae_state['instance_count'],
        'triggered_series': triggered_series
    }


def _trigger_task2_for_series(ae_title, series_uid):
    """
    Trigger the processing chain for a completed series.
    
    Marks the series as fully read and triggers Task2->Task3->Task4 chain
    for autosegmentation, deidentification, and export.
    
    Args:
        ae_title: The calling AE Title
        series_uid: The completed series instance UID
    
    Returns:
        dict: Trigger result with chain ID
    """
    try:
        from celery import chain
        from dicom_handler.models import DICOMSeries, ProcessingStatus
        from dicom_handler.tasks import (
            task2_match_autosegmentation_template_celery,
            task3_deidentify_series_celery,
            task4_export_series_to_api_celery
        )
        
        # Find the series in database
        try:
            series = DICOMSeries.objects.get(series_instance_uid=series_uid)
        except DICOMSeries.DoesNotExist:
            logger.warning(f"[C-STORE] Cannot trigger chain: Series '{series_uid[:8]}...' not found in database")
            return {'status': 'error', 'reason': 'series_not_found'}

        # F18 dedup guard. Series completion is a *heuristic*: C-STORE has no
        # "series complete" signal, so we trigger on association close. A
        # series split across two associations (or two series interleaved on
        # one) can finalize more than once, and the Task2->Task3->Task4 chain
        # has no dedup of its own. An already-triggered series must not be
        # fired a second time.
        #
        # Claim the series atomically: only the first caller can flip
        # series_files_fully_read False -> True. If the conditional update
        # affects zero rows, another association already triggered this series
        # (closing the TOCTOU window a plain check-then-set would leave).
        claimed = DICOMSeries.objects.filter(
            pk=series.pk,
            series_files_fully_read=False,
        ).update(series_files_fully_read=True)
        if not claimed:
            logger.info(
                f"[C-STORE] Series '{series_uid[:8]}...' already triggered "
                f"(fully_read was already set); skipping duplicate chain trigger."
            )
            return {'status': 'skipped_duplicate', 'reason': 'already_triggered'}

        # Mark status to prevent Task1 reprocessing (the fully_read flag above
        # is the dedup key; this is the semantic state).
        series.series_files_fully_read = True
        series.series_processsing_status = ProcessingStatus.RULE_MATCHED  # Chain triggered, not UNPROCESSED
        series.save()
        
        logger.info(f"[C-STORE] Series '{series_uid[:8]}...' marked as complete ({series.instance_count} instances). "
                   f"Triggering processing chain (Task2→Task3→Task4).")
        
        # Prepare series data for Task2 in the format it expects
        # Task2 expects: {"status": "success", "series_data": [...]}
        task_input = {
            "status": "success",
            'series_data': [{
                'series_instance_uid': series_uid,
                'series_root_path': series.series_root_path,
                'study_instance_uid': series.study.study_instance_uid,
                'patient_id': series.study.patient.patient_id,
                'modality': series.study.study_modality,
                'instance_count': series.instance_count,
                'first_instance_path': series.dicominstance_set.first().instance_path if series.dicominstance_set.exists() else None
            }]
        }
        
        # Create the Celery chain: Task2 -> Task3 -> Task4
        task_chain = chain(
            task2_match_autosegmentation_template_celery.s(task_input),
            task3_deidentify_series_celery.s(),
            task4_export_series_to_api_celery.s()
        )
        
        # Execute the chain
        async_result = task_chain.apply_async()
        
        logger.info(f"[C-STORE] Processing chain triggered for series '{series_uid[:8]}...' with chain_id: {async_result.id}")
        
        return {
            'status': 'triggered',
            'series_uid': series_uid,
            'chain_id': async_result.id,
            'instance_count': series.instance_count
        }
        
    except Exception as e:
        logger.error(f"[C-STORE] Error triggering chain for series '{series_uid[:8]}...': {str(e)}")
        return {'status': 'error', 'message': str(e)}


def finalize_series_for_ae_title(ae_title):
    """
    Finalize any pending series for an AE Title when association closes.
    
    Called when a C-STORE association is released to ensure the last series
    is marked as complete and Task2 is triggered.

    Assumption (documented per the F18 audit): each series arrives within a
    single association per modality. C-STORE defines no series-complete
    signal (Storage Commitment is out of scope), so association close/abort
    is the only practical boundary. The _trigger_task2_for_series dedup
    guard keeps this safe against double finalization when that assumption
    is violated.
    
    Args:
        ae_title: The calling AE Title whose association is closing
    
    Returns:
        dict: Finalization result with triggered series info
    """
    global _series_reception_state, _series_state_lock
    
    triggered_series = None
    
    with _series_state_lock:
        ae_state = _series_reception_state.get(ae_title)
        if ae_state:
            current_series = ae_state.get('current_series_uid')
            if current_series:
                logger.info(f"[C-STORE] Association closed for AE '{ae_title}', "
                           f"finalizing series '{current_series[:8]}...'")
                triggered_series = _trigger_task2_for_series(ae_title, current_series)
            
            # Clear the AE state
            del _series_reception_state[ae_title]
    
    return {
        'status': 'finalized',
        'ae_title': ae_title,
        'triggered_series': triggered_series
    }


def _process_cstore_file_to_database(file_path, ds, ae_title=None):
    """
    Process a C-Store DICOM file and create database records.
    
    This function creates database records (Patient, Study, Series, Instance) for
    the incoming DICOM file. When a series change is detected (new Series UID from
    the same AE Title), it triggers Task2 for the completed series.
    
    Args:
        file_path: Path to the saved DICOM file
        ds: DICOM dataset (already decoded by handle_c_store)
        ae_title: The calling AE Title (for series tracking)
    
    Returns:
        dict: Processing result with series information
    """
    try:
        from datetime import datetime
        from django.db import transaction
        from dicom_handler.models import (
            SystemConfiguration, Patient, DICOMStudy, DICOMSeries,
            DICOMInstance, ProcessingStatus
        )
        
        logger.info(f"[C-STORE] Starting database registration for file: {_mask_sensitive_data(file_path, 'file_path')}")
        
        # Validate required tags
        required_tags = ['PatientID', 'StudyInstanceUID', 'SeriesInstanceUID', 'SOPInstanceUID', 'Modality']
        for tag in required_tags:
            if not hasattr(ds, tag):
                logger.warning(f"[C-STORE] Missing required tag {tag}, skipping processing chain trigger")
                return {"status": "skipped", "reason": f"missing_tag_{tag}"}
        
        # RT Structure Sets get their own registration path so they are
        # discoverable for downstream processing (e.g. rule-based segmentation).
        modality = ds.Modality
        if modality == 'RTSTRUCT' or str(getattr(ds, 'SOPClassUID', '')) == '1.2.840.10008.5.1.4.1.1.481.3':
            from rule_based_segmentation.utils.rtstruct_registry import register_rtstruct_file
            record = register_rtstruct_file(file_path, ds)
            return {
                "status": "registered",
                "reason": "rtstruct",
                "rtstructure_file_id": record.id,
            }

        # Only process CT/MR/PT modalities (same as task1)
        if modality not in ['CT', 'MR', 'PT']:
            logger.info(f"[C-STORE] Skipping modality {modality} - not CT/MR/PT")
            return {"status": "skipped", "reason": "unsupported_modality"}
        
        # Check if file is a Secondary Capture image based on SOP Class UID (same as task1)
        system_config = SystemConfiguration.get_singleton()
        if system_config and system_config.exclude_secondary_capture:
            from dicom_handler.export_services.task1_read_dicom_from_storage import SECONDARY_CAPTURE_SOP_CLASS_UIDS
            sop_class_uid = getattr(ds, 'SOPClassUID', None)
            if sop_class_uid and str(sop_class_uid) in SECONDARY_CAPTURE_SOP_CLASS_UIDS:
                logger.info(f"[C-STORE] Skipping secondary capture image (SOP Class UID: {sop_class_uid})")
                return {"status": "skipped", "reason": "secondary_capture"}
        
        # Extract metadata
        patient_id = getattr(ds, 'PatientID', '')
        patient_name = str(getattr(ds, 'PatientName', ''))
        patient_gender = getattr(ds, 'PatientSex', '')
        patient_birth_date = getattr(ds, 'PatientBirthDate', None)
        
        study_instance_uid = getattr(ds, 'StudyInstanceUID', '')
        study_date = getattr(ds, 'StudyDate', None)
        study_time = getattr(ds, 'StudyTime', None)
        study_description = getattr(ds, 'StudyDescription', '')
        study_protocol = getattr(ds, 'ProtocolName', '')
        accession_number = getattr(ds, 'AccessionNumber', '')
        study_id = getattr(ds, 'StudyID', '')
        
        series_instance_uid = getattr(ds, 'SeriesInstanceUID', '')
        series_date = getattr(ds, 'SeriesDate', None)
        series_description = getattr(ds, 'SeriesDescription', '')
        station_name = getattr(ds, 'StationName', '')
        frame_of_reference_uid = getattr(ds, 'FrameOfReferenceUID', '')
        sop_instance_uid = getattr(ds, 'SOPInstanceUID', '')
        
        # Track series reception and trigger Task2 if previous series is complete
        tracking_result = None
        if ae_title:
            tracking_result = _track_series_reception_and_trigger(
                ae_title, series_instance_uid, sop_instance_uid, file_path
            )
        
        # Get series root path
        series_root_path = os.path.dirname(file_path)
        
        # Convert dates
        if patient_birth_date:
            try:
                patient_birth_date = datetime.strptime(str(patient_birth_date), '%Y%m%d').date()
            except:
                patient_birth_date = None
        
        if study_date:
            try:
                study_date = datetime.strptime(str(study_date), '%Y%m%d').date()
            except:
                study_date = None
        
        study_time_parsed = None
        if study_time:
            try:
                time_str = str(study_time)
                if '.' in time_str:
                    time_str = time_str.split('.')[0]
                time_str = time_str.ljust(6, '0')
                study_time_parsed = datetime.strptime(time_str[:6], '%H%M%S').time()
            except:
                study_time_parsed = None
        
        if series_date:
            try:
                series_date = datetime.strptime(str(series_date), '%Y%m%d').date()
            except:
                series_date = None
        
        # Create database records within transaction
        with transaction.atomic():
            # Get or create patient
            patient, _ = Patient.objects.get_or_create(
                patient_id=patient_id,
                defaults={
                    'patient_name': patient_name,
                    'patient_gender': patient_gender,
                    'patient_date_of_birth': patient_birth_date
                }
            )
            
            # Get or create study
            study, _ = DICOMStudy.objects.get_or_create(
                patient=patient,
                study_instance_uid=study_instance_uid,
                defaults={
                    'study_date': study_date,
                    'study_time': study_time_parsed,
                    'study_description': study_description,
                    'study_protocol': study_protocol,
                    'study_modality': modality,
                    'accession_number': accession_number,
                    'study_id': study_id
                }
            )
            
            # Get or create series
            series, created = DICOMSeries.objects.get_or_create(
                study=study,
                series_instance_uid=series_instance_uid,
                defaults={
                    'series_root_path': series_root_path,
                    'frame_of_reference_uid': frame_of_reference_uid,
                    'series_description': series_description,
                    'series_date': series_date,
                    'station_name': station_name,
                    'series_processsing_status': ProcessingStatus.UNPROCESSED,
                    'instance_count': 0,
                    'series_files_fully_read': False
                }
            )
            
            # Replace policy for duplicate SOP Instance UIDs (NEMA PS3.2
            # §F.4.2.3.4.1.4, Table F.4.2-31 note): SCUs such as the VMS
            # Dicom Filter re-send entire studies/series after a failure, so a
            # re-send must REPLACE the existing instance — keeping the DB row
            # in sync with the (possibly new) file on disk — instead of being
            # silently skipped.
            existing = DICOMInstance.objects.filter(
                sop_instance_uid=sop_instance_uid
            ).first()
            if existing and existing.series_instance_uid_id == series.id \
                    and existing.instance_path == file_path:
                logger.info(f"[C-STORE] Instance {sop_instance_uid[:8]}... re-sent unchanged, nothing to update")
            elif existing:
                logger.info(f"[C-STORE] Instance {sop_instance_uid[:8]}... re-sent, replacing existing DB row")
                existing.delete()
                DICOMInstance.objects.create(
                    series_instance_uid=series,
                    sop_instance_uid=sop_instance_uid,
                    instance_path=file_path
                )
            else:
                # Create instance
                DICOMInstance.objects.create(
                    series_instance_uid=series,
                    sop_instance_uid=sop_instance_uid,
                    instance_path=file_path
                )
            
            # Update instance count
            series.instance_count = DICOMInstance.objects.filter(series_instance_uid=series).count()
            series.save()
            
            logger.info(f"[C-STORE] Created/updated series {series_instance_uid[:8]}... with {series.instance_count} instances")
        
        # Track series reception state (triggers Task2 when series changes)
        if tracking_result and tracking_result.get('triggered_series'):
            triggered = tracking_result['triggered_series']
            # F28 class: 'series_uid' exists only in the success result;
            # the F18 dedup guard's skipped_duplicate / error shapes do not
            # carry it (this exact KeyError fired on the 2026-12-05 Orthanc
            # C-MOVE — every duplicate-finalized series logged an ERROR).
            if triggered.get('status') == 'triggered' and triggered.get('series_uid'):
                logger.info(f"[C-STORE] Previous series '{triggered['series_uid'][:8]}...' was completed and Task2 triggered")
            else:
                logger.info(f"[C-STORE] Previous series completion recorded as '{triggered.get('status')}' — no new chain started")
        
        return {
            "status": "success",
            "series_uid": series_instance_uid,
            "instance_count": series.instance_count,
            "note": "DB records created. Task2 triggered when series changes."
        }
        
    except Exception as e:
        logger.error(
            f"[C-STORE] Error in immediate processing (AE '{ae_title}'): {str(e)}",
            exc_info=True,
        )
        return {"status": "error", "message": str(e)}


def _trigger_dicom_handler_integration(service, file_path, ds, ae_title=None):
    """
    Trigger integration with DICOM Handler processing chain.
    
    For C-Store requests, tracks series reception by AE Title and triggers Task2
    when a series change is detected (indicating the previous series is complete).
    This avoids the 10-minute delay for sequential series transfers.
    """
    try:
        # Get fresh config for handler integration settings
        from ..models import DicomServerConfig
        fresh_config = DicomServerConfig.objects.get(pk=1)
        
        if fresh_config.copy_to_handler_folder:
            # Copy file to DICOM Handler folder
            from dicom_handler.models import SystemConfiguration
            system_config = SystemConfiguration.objects.get(pk=1)
            handler_folder = system_config.folder_configuration
            
            if handler_folder and os.path.exists(handler_folder):
                import shutil
                
                # Recreate directory structure in handler folder
                patient_id = getattr(ds, 'PatientID', 'UNKNOWN')
                study_uid = getattr(ds, 'StudyInstanceUID', 'UNKNOWN')
                series_uid = getattr(ds, 'SeriesInstanceUID', 'UNKNOWN')
                
                patient_id = _sanitize_for_filesystem(patient_id)
                
                dest_dir = os.path.join(
                    handler_folder,
                    patient_id,
                    _sanitize_dicom_uid(study_uid),
                    _sanitize_dicom_uid(series_uid)
                )
                
                if not _path_within(dest_dir, handler_folder):
                    logger.error(
                        "Skipping handler folder copy: resolved destination "
                        "escapes configured handler folder"
                    )
                    dest_dir = None
                
                if dest_dir:
                    os.makedirs(dest_dir, exist_ok=True)
                    
                    filename = os.path.basename(file_path)
                    dest_path = os.path.join(dest_dir, filename)
                    
                    # Skip copy if source and destination are the same file
                    if os.path.abspath(file_path) == os.path.abspath(dest_path):
                        logger.debug(f"File already in handler folder, skipping copy: {_mask_sensitive_data(dest_path, 'file_path')}")
                    else:
                        shutil.copy2(file_path, dest_path)
                        logger.info(f"Copied DICOM file to handler folder: {_mask_sensitive_data(dest_path, 'file_path')}")
        
        if fresh_config.trigger_processing_chain:
            # For C-Store requests, immediately process and track series
            # Task2 is triggered when series change is detected (avoids 10-min delay)
            _process_cstore_file_to_database(file_path, ds, ae_title)
            
    except Exception as e:
        logger.error(f"Failed to trigger DICOM Handler integration: {str(e)}")
