"""
C-MOVE handler for DICOM retrieve operations.
Allows remote systems to retrieve DICOM files from this SCP.
"""

import ipaddress
import logging
import os
import socket
from pathlib import Path

from pydicom import dcmread

from dicom_handler.utils.log_masking import mask_sensitive_data

logger = logging.getLogger(__name__)


def handle_c_move(service, event):
    """
    Handle C-MOVE request - retrieve DICOM files and send to destination.
    
    C-MOVE retrieves files from this SCP and sends them to a third-party destination.
    The destination AE must be configured and reachable.

    pynetdicom C-MOVE handler contract (verified against pynetdicom 3.0.4
    service_class._process_c_move_rq and the bundled qrscp reference handler):
      * first yield must be the move destination: (host, port), (host, port, kwargs)
        or (None, None) — pynetdicom then responds 0xA801 itself.
      * second yield is the number of sub-operations; pynetdicom responds 0x0000
        with zero counters when it is 0 (it never opens the destination
        association in that case).
      * subsequent yields are (status, dataset) sub-operation pairs; a failed
        sub-operation must still be yielded (e.g. 0xC521) so the framework's
        counters stay honest.
    
    Args:
        service: DicomSCPService instance
        event: C-MOVE event from pynetdicom
    
    Yields:
        tuple: (status, identifier) for each sub-operation
    """
    calling_ae = event.assoc.requestor.ae_title
    remote_ip = event.assoc.requestor.address
    
    logger.info(f"C-MOVE request from {calling_ae} ({remote_ip})")
    
    # Get the query dataset
    query_ds = event.identifier
    
    # Get the destination AE title (where to send the files)
    move_destination = event.move_destination
    
    # Resolve the destination configuration FIRST (per the reference handler):
    # an unknown/missing move destination is answered 0xA801 by pynetdicom
    # itself once we yield (None, None).
    dest_config = None
    if move_destination:
        dest_config = _get_destination_config(service, move_destination)
    
    if not dest_config:
        reason = "No destination AE specified" if not move_destination \
            else f"Destination AE '{move_destination}' not configured"
        logger.error(f"C-MOVE rejected: {reason}")
        service._log_transaction(
            'C-MOVE',
            'REJECTED',
            event,
            error_message=reason
        )
        # First yield (None, None) -> pynetdicom responds 0xA801
        # (Refused: Move Destination unknown) itself.
        yield (None, None)
        return
    
    # The C-MOVE Move Destination parameter carries only an AE title, never
    # an address. In multi-workstation setups (e.g. Varian DCIE) the C-STORE
    # listener is on the workstation that sent THIS C-MOVE, not on the node's
    # static configured host — prefer the requestor's address when it is a
    # usable remote IP, otherwise fall back to the configured host.
    dest_config['host'] = _resolve_push_host(dest_config, remote_ip)
    
    try:
        # Determine query level
        query_level = getattr(query_ds, 'QueryRetrieveLevel', 'STUDY')
        
        logger.debug(f"C-MOVE query level: {query_level}, destination: {move_destination}")
        
        # Search for matching DICOM files
        matches = _search_dicom_storage(service, query_ds, query_level)
        
        # First yield must be the destination — even when there is nothing to
        # move (pynetdicom responds 0x0000 with zero counters for a sub-op
        # count of 0 and never opens the destination association).
        # Use StoragePresentationContexts (not All) to stay under the 128
        # context limit for the outbound association.
        from pynetdicom import StoragePresentationContexts
        
        # pynetdicom caps sub-operations at 65535 (US field) and responds
        # 0xC516 if the count exceeds it — clamp defensively.
        num_sub_operations = min(len(matches), 65535)
        if len(matches) > 65535:
            logger.warning(
                f"C-MOVE: {len(matches)} matches exceed the 65535 sub-operation "
                f"limit; capping the transfer"
            )
        matches = matches[:num_sub_operations]
        
        if num_sub_operations == 0:
            logger.info("C-MOVE: No matches found")
            service._log_transaction(
                'C-MOVE',
                'SUCCESS',
                event,
                patient_id=getattr(query_ds, 'PatientID', None),
                study_instance_uid=getattr(query_ds, 'StudyInstanceUID', None),
                series_instance_uid=getattr(query_ds, 'SeriesInstanceUID', None)
            )
            yield (dest_config['host'], dest_config['port'], {
                'contexts': StoragePresentationContexts,
                'ae_title': dest_config['ae_title']
            })
            yield 0
            return
        
        logger.info(f"Yielding destination: {dest_config['host']}:{dest_config['port']} (AE: {dest_config['ae_title']})")
        logger.info(f"Our AE Title for C-STORE: {service.config.ae_title}")
        
        # First yield: destination address, port, and kwargs for the outbound
        # association (pynetdicom creates the association itself)
        yield (dest_config['host'], dest_config['port'], {
            'contexts': StoragePresentationContexts,
            'ae_title': dest_config['ae_title']  # Called AE title (destination)
        })
        
        # Second yield: number of sub-operations (total files to send)
        yield num_sub_operations
        
        # Yield (status, dataset) pairs for pynetdicom to send via C-STORE
        success_count = 0
        failure_count = 0
        
        for file_path in matches:
            # F5: honor C-CANCEL (PS3.4 C.4.2.4.3). event.is_cancelled is a
            # property that returns True once pynetdicom has recorded a
            # C-CANCEL whose Message ID Being Responded To matches this
            # C-MOVE's Message ID (it consumes the cancel on first read).
            # When the peer cancels mid-transfer we stop the sub-operation
            # stream and yield 0xFE00; the framework then responds with the
            # final C-MOVE-RSP (Status 0xFE00, honest completed/failed/
            # remaining counters).
            if event.is_cancelled:
                delivered = success_count + failure_count
                logger.warning(
                    f"C-CANCEL received from {calling_ae}; stopping C-MOVE "
                    f"({delivered}/{len(matches)} sub-operations delivered)"
                )
                service._log_transaction(
                    'C-MOVE',
                    'ABORTED',
                    event,
                    patient_id=getattr(query_ds, 'PatientID', None),
                    study_instance_uid=getattr(query_ds, 'StudyInstanceUID', None),
                    series_instance_uid=getattr(query_ds, 'SeriesInstanceUID', None),
                    error_message=f"C-CANCEL received after {delivered} sub-operations"
                )
                yield (0xFE00, None)
                return

            try:
                # Read the DICOM file; pynetdicom sends it via C-STORE
                ds = dcmread(file_path)
            except Exception as e:
                # The sub-operation must still be yielded as FAILED so the
                # framework's remaining/failed counters stay accurate (a bare
                # `continue` would make the final response under-report).
                logger.error(f"Error reading file {mask_sensitive_data(file_path, 'file_path')}: {str(e)}")
                failure_count += 1
                yield (0xC521, None)  # Error: cannot transfer this instance
                continue
            
            # Yield the dataset - pynetdicom will send it via C-STORE and
            # track the actual sub-operation result itself.
            yield (0xFF00, ds)  # Pending with dataset
            success_count += 1
        
        # Log the transaction
        final_status = 'SUCCESS' if failure_count == 0 else 'FAILURE'
        service._log_transaction(
            'C-MOVE',
            final_status,
            event,
            patient_id=getattr(query_ds, 'PatientID', None),
            study_instance_uid=getattr(query_ds, 'StudyInstanceUID', None),
            series_instance_uid=getattr(query_ds, 'SeriesInstanceUID', None)
        )
        
        logger.info(f"C-MOVE completed: {success_count} success, {failure_count} failures")
        
    except Exception as e:
        logger.error(
            f"C-MOVE failed: {str(e)} — {calling_ae} ({remote_ip})",
            exc_info=True,
        )
        # Failure-recording must not itself blow up (the peer still owes
        # a final status response).
        try:
            service._log_transaction(
                'C-MOVE',
                'FAILURE',
                event,
                error_message=str(e)
            )
            service.service_status.total_errors += 1
            service.service_status.save()
        except Exception as log_err:  # noqa: BLE001 - log-and-continue by design
            logger.error(f"C-MOVE: could not record FAILURE state: {log_err}")
        # A failure at this point means a sub-operation that was declared but
        # not transferred; pynetdicom counts it in the final response.
        yield (0xC511, None)  # Error: handler exception


def _search_dicom_storage(service, query_ds, query_level):
    """
    Search DICOM storage using database models and return file paths.
    Uses DICOMInstance model for accurate file tracking with SOP Instance UIDs.
    Also includes RT Structure Set files from RTStructureFileImport model.
    Supports PATIENT, STUDY, SERIES, and IMAGE query levels.
    
    Returns:
        list: List of file paths matching the query
    """
    from dicom_handler.models import DICOMInstance, DICOMSeries, RTStructureFileImport
    
    matches = []
    
    # Get max_query_results from service config
    max_results = 10000  # Default fallback
    try:
        if hasattr(service, 'config') and service.config:
            max_results = service.config.max_query_results
    except Exception as e:
        logger.warning(f"Could not get max_query_results from config, using default: {e}")
    
    # Extract query parameters
    patient_id = getattr(query_ds, 'PatientID', None)
    study_uid = getattr(query_ds, 'StudyInstanceUID', None)
    series_uid = getattr(query_ds, 'SeriesInstanceUID', None)
    sop_instance_uid = getattr(query_ds, 'SOPInstanceUID', None)
    
    try:
        # Query database for matching instances using DICOMInstance model
        # This provides accurate SOP Instance UID tracking
        queryset = DICOMInstance.objects.select_related(
            'series_instance_uid__study__patient'
        ).all()
        
        # Apply filters based on query parameters and query level
        if patient_id:
            queryset = queryset.filter(
                series_instance_uid__study__patient__patient_id__iexact=patient_id
            )
        
        if study_uid:
            queryset = queryset.filter(
                series_instance_uid__study__study_instance_uid__iexact=study_uid
            )
        
        if series_uid:
            queryset = queryset.filter(
                series_instance_uid__series_instance_uid__iexact=series_uid
            )
        
        if sop_instance_uid:
            queryset = queryset.filter(sop_instance_uid__iexact=sop_instance_uid)
        
        # Limit results based on query level to prevent overwhelming the system
        queryset = queryset[:max_results]
        
        # Collect file paths from instances
        for instance in queryset:
            if instance.instance_path and os.path.exists(instance.instance_path):
                matches.append(instance.instance_path)
            else:
                logger.warning(f"File not found for SOP Instance UID: {instance.sop_instance_uid}")
        
        # Also query RT Structure files using database relationships
        rt_queryset = RTStructureFileImport.objects.select_related(
            'deidentified_series_instance_uid__study__patient'
        ).filter(reidentified_rt_structure_file_path__isnull=False)
        
        # Apply filters to RT Structure files
        # Use the deidentified_series_instance_uid relationship to access patient/study data
        # but match against reidentified UIDs for series/SOP instance
        
        if patient_id:
            # Filter by patient_id through the series relationship
            rt_queryset = rt_queryset.filter(
                deidentified_series_instance_uid__study__patient__patient_id__iexact=patient_id
            )
        
        if study_uid:
            # Use reidentified study UID for filtering
            rt_queryset = rt_queryset.filter(
                reidentified_rt_structure_file_study_instance_uid__iexact=study_uid
            )
        
        if series_uid:
            # Use reidentified series UID for filtering
            rt_queryset = rt_queryset.filter(
                reidentified_rt_structure_file_series_instance_uid__iexact=series_uid
            )
        
        if sop_instance_uid:
            # Use reidentified SOP instance UID for filtering
            rt_queryset = rt_queryset.filter(
                reidentified_rt_structure_file_sop_instance_uid__iexact=sop_instance_uid
            )
        
        # Limit RT Structure results
        rt_queryset = rt_queryset[:max_results]
        
        # Collect file paths from RT Structure files
        for rt_struct in rt_queryset:
            if rt_struct.reidentified_rt_structure_file_path and os.path.exists(rt_struct.reidentified_rt_structure_file_path):
                matches.append(rt_struct.reidentified_rt_structure_file_path)
            else:
                logger.warning(f"RT Structure file not found for SOP Instance UID: {rt_struct.reidentified_rt_structure_file_sop_instance_uid}")
        
        logger.info(f"C-MOVE found {len(matches)} matching files from database at {query_level} level ({len(queryset)} instances + {len(rt_queryset)} RT Structures)")
        return matches
        
    except Exception as e:
        logger.error(f"Error querying database for C-MOVE: {str(e)}")
        return []




def _resolve_push_host(dest_config, requestor_address):
    """
    Determine the host to push C-STORE sub-operations to for a C-MOVE.
    
    The C-MOVE Move Destination only identifies the destination by AE title;
    the address must be resolved by the SCP. For multi-workstation systems
    (e.g. Varian DCIE) each workstation runs its own C-STORE listener, so the
    correct target is the workstation that sent the C-MOVE — the source address
    of the C-MOVE association. The statically configured node host is kept as
    the fallback for single-host setups (where it usually equals the requestor
    address anyway) and when the requestor address is not a usable remote IP
    (e.g. the association reached us through a proxy/SNAT gateway, where the
    source address is the gateway rather than the true originator).
    
    Args:
        dest_config: dict with 'host'/'port' from the node configuration
        requestor_address: source IP (str) of the C-MOVE association
    
    Returns:
        str: host to push to
    """
    configured = str(dest_config['host'])
    raw = str(requestor_address or '').strip()
    
    if not raw or raw.lower() == configured.lower():
        return configured
    
    try:
        ip = ipaddress.ip_address(raw)
    except ValueError:
        logger.warning(
            f"C-MOVE: requestor address '{raw}' is not a valid IP; "
            f"pushing to configured host {configured}"
        )
        return configured
    
    # Non-routable or local addresses mean the true workstation address is not
    # visible (loopback, 0.0.0.0, 169.254/16 link-local, multicast).
    if ip.is_loopback or ip.is_unspecified or ip.is_multicast or ip.is_link_local:
        logger.warning(
            f"C-MOVE: requestor address {raw} is not a usable remote address "
            f"(possibly NAT/proxied); pushing to configured host {configured}"
        )
        return configured
    
    # If this address is one of our own (connection originated inside our own
    # network/host), pushing back to it cannot be the intended destination.
    local_ip = _local_source_ip(raw, dest_config['port'])
    if local_ip and local_ip == raw:
        logger.warning(
            f"C-MOVE: requestor address {raw} is our own address; "
            f"pushing to configured host {configured}"
        )
        return configured
    
    logger.info(
        f"C-MOVE: pushing to C-MOVE originator {raw}:{dest_config['port']} "
        f"(configured node host {configured} overridden)"
    )
    return raw


def _local_source_ip(dest_ip, dest_port):
    """
    Return the local IP this host would use to reach dest_ip:dest_port,
    or None if no route exists. Uses a UDP connect (no packets are sent).
    """
    family = socket.AF_INET6 if ':' in str(dest_ip) else socket.AF_INET
    sock = socket.socket(family, socket.SOCK_DGRAM)
    try:
        sock.connect((str(dest_ip), int(dest_port)))
        return sock.getsockname()[0]
    except OSError:
        return None
    finally:
        sock.close()


def _get_destination_config(service, ae_title):
    """
    Get destination AE configuration from database using RemoteDicomNode model.
    
    Returns:
        dict: Destination configuration or None
    """
    try:
        from ..models import RemoteDicomNode
        
        # Look for a RemoteDicomNode with matching incoming_ae_title (for receiving C-STORE)
        # The destination should be configured to receive files from us
        dest = RemoteDicomNode.objects.filter(
            incoming_ae_title=ae_title,
            allow_incoming=True,
            is_active=True
        ).first()
        
        if dest and dest.host and dest.port:
            return {
                'ae_title': dest.incoming_ae_title,
                'host': dest.host,
                'port': dest.port
            }
        
        logger.warning(f"Destination AE '{ae_title}' not found, not active, or missing host/port configuration")
        return None
        
    except Exception as e:
        logger.error(f"Error getting destination config: {str(e)}")
        return None

