"""
C-STORE Push Service for sending DICOM files to remote nodes.
Provides standalone C-STORE SCU functionality for manual file transfers.
"""

import logging
import os
import re
from pathlib import Path

from pydicom import dcmread
from pynetdicom import AE, StoragePresentationContexts
from django.utils import timezone

from dicom_handler.utils.log_masking import mask_sensitive_data
from dicom_handler.utils.safe_paths import validate_stored_path

logger = logging.getLogger(__name__)


def _build_patient_id_transform(remote_node):
    """
    Build the node's optional Patient ID transform (compiled once per push).

    Returns a PatientIdTransform, or None when the node has no rule configured.
    Raises ValueError when a rule is configured but inconsistent/invalid (this
    is a configuration error, so the whole push is aborted before any
    association is opened).
    """
    from .patient_id_transform import PatientIdTransform
    pattern = (getattr(remote_node, 'patient_id_pattern', '') or '').strip()
    replacement = (getattr(remote_node, 'patient_id_replacement', '') or '').strip()
    if not pattern and not replacement:
        return None
    if not pattern:
        raise ValueError(
            f"Node '{remote_node.name}' has a Patient ID replacement configured "
            f"but no pattern."
        )
    try:
        return PatientIdTransform(pattern, replacement)
    except re.error as exc:
        raise ValueError(
            f"Node '{remote_node.name}' has an invalid Patient ID pattern: {exc}"
        )


def _sop_class_uids_for_files(file_paths):
    """
    Collect the set of SOP Class UIDs present in the given files by
    reading each file's header only (no pixel data).

    Used to request only the presentation contexts the transfer actually
    needs instead of all ~120 storage contexts (F12: storescu
    --required-contexts guidance; some peers limit accepted contexts).
    Unreadable files are skipped — they will surface as failures in the
    send loop anyway.

    NOTE: pydicom 3.x renamed the header-only keyword to
    ``stop_before_pixels`` (the old ``stop_before_pixel_data`` raises
    TypeError, which this method swallows — silently disabling the
    SOP-class narrowing and falling back to all 120 contexts).
    """
    sop_class_uids = set()
    for raw_path in file_paths:
        safe_path = validate_stored_path(raw_path)
        if not safe_path or not os.path.exists(safe_path):
            continue
        try:
            ds = dcmread(safe_path, stop_before_pixels=True)
            sop_class = getattr(ds, 'SOPClassUID', None)
            if sop_class:
                sop_class_uids.add(sop_class)
        except Exception:
            logger.debug("Could not read header of %s for context selection",
                         mask_sensitive_data(raw_path, 'file_path'), exc_info=True)
    return sop_class_uids


def _required_storage_contexts(file_paths):
    """
    Presentation contexts covering exactly the SOP classes of `file_paths`,
    narrowed to the configured transfer-syntax set.

    SOP classes: only the classes actually in the selection (F12: storescu
    --required-contexts guidance; some peers limit accepted contexts).
    Transfer syntaxes: the configured accept set
    (``DicomServerConfig.storage_transfer_syntaxes``) instead of
    pynetdicom's default four (implicit/explicit/deflated/big-endian —
    deflated and big-endian are never accepted here, and the list omits
    the JPEG/RLE syntaxes this deployment does accept). A compliant
    receiver always accepts at least Implicit or Explicit VR Little
    Endian, so the narrowing cannot break a transfer that the old list
    allowed; it only stops offering syntaxes this deployment would
    reject on the way in.

    Falls back to the full StoragePresentationContexts list (unchanged
    defaults) when no SOP class could be determined, so a malformed
    selection still behaves as before rather than failing association.
    """
    sop_class_uids = _sop_class_uids_for_files(file_paths)
    if not sop_class_uids:
        return list(StoragePresentationContexts)

    contexts = [
        context for context in StoragePresentationContexts
        if context.abstract_syntax in sop_class_uids
    ]
    if not contexts:
        return list(StoragePresentationContexts)

    # Narrow each context's offered transfer syntaxes to the configured
    # accept set. Copy the list per context (pynetdicom mutates the
    # context's transfer_syntax in place during negotiation).
    from .models import DicomServerConfig
    try:
        config = DicomServerConfig.objects.get(pk=1)
        transfer_syntaxes = config.storage_transfer_syntaxes()
    except DicomServerConfig.DoesNotExist:
        transfer_syntaxes = []
    if transfer_syntaxes:
        for context in contexts:
            context.transfer_syntax = list(transfer_syntaxes)

    return contexts


def send_dicom_files_to_node(remote_node, file_paths, calling_ae_title=None, job=None):
    """
    Send DICOM files to a remote node via C-STORE.
    
    Args:
        remote_node: RemoteDicomNode instance
        file_paths: List of file paths to send
        calling_ae_title: Optional AE title to use (defaults to server config)
        job: optional DicomPushJob row to report progress on (job-row
            contract: the web view creates the row and the DICOM service
            poller executes the push and updates the row per file)
    
    Returns:
        dict: Results with success/failure counts and details
    """
    from .models import DicomServerConfig, DicomTransaction
    
    results = {
        'success': False,
        'total_files': len(file_paths),
        'sent_count': 0,
        'failed_count': 0,
        'details': [],
        'error_message': None
    }
    
    def _report(sent=0, failed=0):
        """Push per-file progress onto the job row (never fatal)."""
        if job is not None and (sent or failed):
            try:
                job.update_progress(sent=sent, failed=failed)
            except Exception:
                logger.warning("Could not update push job progress", exc_info=True)
    
    def _finalize():
        """Finalize the job row from the accumulated results."""
        if job is None:
            return
        try:
            if results['sent_count'] == 0 and results['failed_count'] == 0 and results['error_message']:
                job.mark_failed(results['error_message'])
            else:
                job.mark_completed()
                if results['error_message'] and job.error_message != results['error_message']:
                    job.error_message = results['error_message']
                    job.save(update_fields=['error_message'])
        except Exception:
            logger.warning("Could not finalize push job row", exc_info=True)
    
    if job is not None:
        try:
            job.total_files = len(file_paths)
            job.save(update_fields=['total_files'])
        except Exception:
            logger.warning("Could not set push job total_files", exc_info=True)
    
    try:
        # Validate remote node configuration
        if not remote_node.host or not remote_node.port:
            results['error_message'] = "Remote node missing host or port configuration"
            _finalize()
            return results
        
        if not remote_node.incoming_ae_title:
            results['error_message'] = "Remote node missing AE title configuration"
            _finalize()
            return results
        
        # Optional per-node Patient ID normalization: every instance C-STOREd
        # to this node is sent with PatientID rewritten (in memory only — the
        # local files on disk are never modified). Instances whose Patient ID
        # does not match the pattern are not sent.
        try:
            pid_transform = _build_patient_id_transform(remote_node)
        except ValueError as exc:
            results['error_message'] = str(exc)
            logger.error(str(exc))
            _finalize()
            return results
        if pid_transform is not None:
            logger.info(
                f"Patient ID normalization active for {remote_node.name}: "
                f"pattern '{pid_transform.pattern}' -> '{pid_transform.replacement}'"
            )
        
        # Get our AE title
        if not calling_ae_title:
            try:
                config = DicomServerConfig.objects.get(pk=1)
                calling_ae_title = config.ae_title
            except DicomServerConfig.DoesNotExist:
                calling_ae_title = "DRAW_SCU"
        
        logger.info(f"Initiating C-STORE push to {remote_node.name} ({remote_node.incoming_ae_title}@{remote_node.host}:{remote_node.port})")
        logger.info(f"Sending {len(file_paths)} files as {calling_ae_title}")
        
        # Create Application Entity for sending.
        # Request only the presentation contexts required by the selected
        # files' SOP classes instead of all ~120 storage contexts (F12).
        ae = AE(ae_title=calling_ae_title)
        ae.requested_contexts = _required_storage_contexts(file_paths)
        
        # Set network timeout from remote node configuration (default 30 seconds)
        ae.network_timeout = remote_node.timeout if hasattr(remote_node, 'timeout') and remote_node.timeout else 30
        ae.acse_timeout = remote_node.timeout if hasattr(remote_node, 'timeout') and remote_node.timeout else 30
        ae.dimse_timeout = remote_node.timeout if hasattr(remote_node, 'timeout') and remote_node.timeout else 30
        # No TCP connect timeout by default in pynetdicom -> fail fast on
        # unreachable destinations instead of hanging the push indefinitely.
        ae.connection_timeout = 15
        
        logger.debug(f"Using timeout: {ae.network_timeout} seconds for {remote_node.name}")
        
        # Associate with destination
        assoc = ae.associate(
            remote_node.host,
            remote_node.port,
            ae_title=remote_node.incoming_ae_title
        )
        
        if not assoc.is_established:
            results['error_message'] = f"Failed to establish association with {remote_node.name}"
            logger.error(results['error_message'])
            _finalize()
            return results
        
        logger.info(f"Association established with {remote_node.name}")
        
        # Send each file
        for raw_file_path in file_paths:
            file_path = validate_stored_path(raw_file_path)
            file_result = {
                'file_path': file_path,
                'success': False,
                'error': None
            }
            if not file_path:
                file_result['error'] = "Invalid file path"
                results['failed_count'] += 1
                results['details'].append(file_result)
                _report(failed=1)
                continue
            
            try:
                if not os.path.exists(file_path):
                    file_result['error'] = "File not found"
                    results['failed_count'] += 1
                    results['details'].append(file_result)
                    _report(failed=1)
                    continue
                
                # Read DICOM file
                ds = dcmread(file_path)
                
                # Apply the node's Patient ID normalization, if configured.
                # In-memory only: the on-disk file keeps its original ID, so
                # local references and re-exports are unaffected.
                if pid_transform is not None:
                    from .patient_id_transform import PatientIdTransformError
                    try:
                        old_pid, new_pid = pid_transform.apply_to_dataset(ds)
                        logger.info(
                            f"Patient ID normalized for C-STORE to {remote_node.name}: "
                            f"'{old_pid}' -> '{new_pid}'"
                        )
                    except PatientIdTransformError as exc:
                        file_result['error'] = str(exc)
                        results['failed_count'] += 1
                        results['details'].append(file_result)
                        logger.warning(
                            f"Not sending {mask_sensitive_data(file_path, 'file_path')} "
                            f"to {remote_node.name}: {exc}"
                        )
                        _report(failed=1)
                        continue
                
                # Send via C-STORE
                status = assoc.send_c_store(ds)
                
                if status and status.Status == 0x0000:
                    file_result['success'] = True
                    results['sent_count'] += 1
                    logger.debug(f"Successfully sent: {mask_sensitive_data(file_path, 'file_path')}")
                    _report(sent=1)
                    
                    # Log transaction
                    _log_cstore_transaction(
                        calling_ae_title,
                        remote_node,
                        ds,
                        file_path,
                        'SUCCESS'
                    )
                else:
                    status_code = status.Status if status else 'Unknown'
                    file_result['error'] = f"C-STORE failed with status: {status_code}"
                    results['failed_count'] += 1
                    logger.warning(f"Failed to send {mask_sensitive_data(file_path, 'file_path')}: {file_result['error']}")
                    _report(failed=1)
                    
                    # Log failed transaction
                    _log_cstore_transaction(
                        calling_ae_title,
                        remote_node,
                        ds,
                        file_path,
                        'FAILURE',
                        error_message=file_result['error']
                    )
                    
            except Exception:
                file_result['error'] = 'File transfer failed'
                results['failed_count'] += 1
                logger.error("Error sending DICOM file in C-STORE push", exc_info=True)
                _report(failed=1)
            
            results['details'].append(file_result)
        
        # Release association
        assoc.release()
        logger.info(f"Association released. Sent {results['sent_count']}/{results['total_files']} files")
        
        # Consider success only if ALL files were sent successfully
        # This ensures proper failover if any file fails during transfer
        results['success'] = results['sent_count'] == results['total_files'] and results['failed_count'] == 0
        
        # Update remote node last successful connection timestamp only on complete success
        if results['success']:
            remote_node.last_successful_connection = timezone.now()
            remote_node.save(update_fields=['last_successful_connection'])
        
    except Exception:
        results['error_message'] = 'C-STORE push failed'
        logger.error("C-STORE push failed", exc_info=True)
    
    _finalize()
    
    return results


def send_files_to_node(remote_node, file_paths, calling_ae_title=None, job=None):
    """
    Alias for send_dicom_files_to_node for consistency.
    
    Args:
        remote_node: RemoteDicomNode instance
        file_paths: List of file paths to send
        calling_ae_title: Optional AE title to use
        job: optional DicomPushJob row to report progress on
    
    Returns:
        dict: Results with success/failure counts
    """
    return send_dicom_files_to_node(remote_node, file_paths, calling_ae_title, job=job)


def send_series_to_node(remote_node, series_instance_uids, calling_ae_title=None, job=None):
    """
    Send entire DICOM series to a remote node.
    
    Args:
        remote_node: RemoteDicomNode instance
        series_instance_uids: List of series instance UIDs to send
        calling_ae_title: Optional AE title to use
    
    Returns:
        dict: Results with success/failure counts
    """
    from dicom_handler.models import DICOMInstance, RTStructureFileImport
    
    file_paths = []
    
    # Collect file paths from DICOMInstance
    for series_uid in series_instance_uids:
        instances = DICOMInstance.objects.filter(
            series_instance_uid__series_instance_uid=series_uid
        )
        
        for instance in instances:
            safe_path = validate_stored_path(instance.instance_path)
            if safe_path and os.path.exists(safe_path):
                file_paths.append(safe_path)
        
        # Also include RT Structure files if they exist
        rt_structs = RTStructureFileImport.objects.filter(
            deidentified_series_instance_uid__series_instance_uid=series_uid,
            reidentified_rt_structure_file_path__isnull=False
        )
        
        for rt_struct in rt_structs:
            safe_path = validate_stored_path(rt_struct.reidentified_rt_structure_file_path)
            if safe_path and os.path.exists(safe_path):
                file_paths.append(safe_path)
    
    if not file_paths:
        if job is not None:
            try:
                job.mark_failed('No files found for specified series')
            except Exception:
                logger.warning("Could not finalize push job row", exc_info=True)
        return {
            'success': False,
            'total_files': 0,
            'sent_count': 0,
            'failed_count': 0,
            'details': [],
            'error_message': 'No files found for specified series'
        }
    
    return send_dicom_files_to_node(remote_node, file_paths, calling_ae_title, job=job)


def _log_cstore_transaction(calling_ae, remote_node, dataset, file_path, status, error_message=None):
    """
    Log C-STORE transaction to database.
    """
    from .models import DicomTransaction
    import socket
    
    try:
        file_size = None
        safe_path = validate_stored_path(file_path)
        if safe_path and os.path.exists(safe_path):
            file_size = os.path.getsize(safe_path)
        
        # Convert hostname to IP address if needed
        remote_ip = remote_node.host
        if remote_ip == 'localhost':
            remote_ip = '127.0.0.1'
        elif not remote_ip.replace('.', '').isdigit():
            # Try to resolve hostname to IP
            try:
                remote_ip = socket.gethostbyname(remote_ip)
            except socket.gaierror:
                # If resolution fails, use a placeholder
                remote_ip = '0.0.0.0'
        
        DicomTransaction.objects.create(
            transaction_type='C-STORE',
            status=status,
            calling_ae_title=calling_ae,
            called_ae_title=remote_node.incoming_ae_title,
            remote_ip=remote_ip,
            remote_port=remote_node.port,
            patient_id=getattr(dataset, 'PatientID', None),
            study_instance_uid=getattr(dataset, 'StudyInstanceUID', None),
            series_instance_uid=getattr(dataset, 'SeriesInstanceUID', None),
            sop_instance_uid=getattr(dataset, 'SOPInstanceUID', None),
            sop_class_uid=getattr(dataset, 'SOPClassUID', None),
            file_path=file_path,
            file_size_bytes=file_size,
            error_message=error_message
        )
    except Exception as e:
        logger.error(f"Failed to log C-STORE transaction: {str(e)}")


def test_cstore_connection(remote_node, calling_ae_title=None):
    """
    Test C-STORE connection to a remote node using C-ECHO.
    
    Args:
        remote_node: RemoteDicomNode instance
        calling_ae_title: Optional AE title to use
    
    Returns:
        dict: Test results
    """
    from .models import DicomServerConfig
    from pynetdicom.sop_class import VerificationSOPClass
    
    result = {
        'success': False,
        'message': None
    }
    
    try:
        # Validate configuration
        if not remote_node.host or not remote_node.port:
            result['message'] = "Remote node missing host or port configuration"
            return result
        
        if not remote_node.incoming_ae_title:
            result['message'] = "Remote node missing AE title configuration"
            return result
        
        # Get our AE title
        if not calling_ae_title:
            try:
                config = DicomServerConfig.objects.get(pk=1)
                calling_ae_title = config.ae_title
            except DicomServerConfig.DoesNotExist:
                calling_ae_title = "DRAW_SCU"
        
        # Create AE and add verification context
        ae = AE(ae_title=calling_ae_title)
        ae.add_requested_context(VerificationSOPClass)
        
        # Set network timeout from remote node configuration (default 30 seconds)
        ae.network_timeout = remote_node.timeout if hasattr(remote_node, 'timeout') and remote_node.timeout else 30
        ae.acse_timeout = remote_node.timeout if hasattr(remote_node, 'timeout') and remote_node.timeout else 30
        ae.dimse_timeout = remote_node.timeout if hasattr(remote_node, 'timeout') and remote_node.timeout else 30
        # No TCP connect timeout by default in pynetdicom -> fail fast on
        # unreachable destinations instead of hanging the push indefinitely.
        ae.connection_timeout = 15
        
        # Attempt association
        assoc = ae.associate(
            remote_node.host,
            remote_node.port,
            ae_title=remote_node.incoming_ae_title
        )
        
        if assoc.is_established:
            # Send C-ECHO
            status = assoc.send_c_echo()
            assoc.release()
            
            if status and status.Status == 0x0000:
                result['success'] = True
                result['message'] = f"Successfully connected to {remote_node.name}"
                
                # Update last successful connection
                remote_node.last_successful_connection = timezone.now()
                remote_node.save(update_fields=['last_successful_connection'])
            else:
                result['message'] = f"C-ECHO failed with status: {status.Status if status else 'Unknown'}"
        else:
            result['message'] = f"Failed to establish association with {remote_node.name}"
            
    except Exception:
        result['message'] = 'Connection test failed'
        logger.error("C-STORE connection test error", exc_info=True)
    
    return result
