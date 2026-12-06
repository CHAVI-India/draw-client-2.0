"""
C-GET handler for DICOM retrieve operations.
Allows remote systems to retrieve DICOM files from this SCP over the same association.
"""

import logging
import os
from pathlib import Path

from pydicom import dcmread
from pydicom.dataset import Dataset

from dicom_handler.utils.log_masking import mask_sensitive_data

logger = logging.getLogger(__name__)


def handle_c_get(service, event):
    """
    Handle C-GET request - retrieve DICOM files and send over same association.
    
    C-GET retrieves files from this SCP and sends them back to the requesting SCU
    over the same association (unlike C-MOVE which sends to a third party).
    
    Args:
        service: DicomSCPService instance
        event: C-GET event from pynetdicom
    
    Yields:
        tuple: (status, identifier) for each sub-operation
    """
    calling_ae = event.assoc.requestor.ae_title
    remote_ip = event.assoc.requestor.address
    
    logger.info(f"C-GET request from {calling_ae} ({remote_ip})")
    
    # Get the query dataset
    query_ds = event.identifier
    
    try:
        # Determine query level
        query_level = getattr(query_ds, 'QueryRetrieveLevel', 'STUDY')
        
        logger.debug(f"C-GET query level: {query_level}")
        
        # Search for matching DICOM files
        matches = _search_dicom_storage(service, query_ds, query_level)
        
        if not matches:
            logger.info("C-GET: No matches found")
            service._log_transaction(
                'C-GET',
                'SUCCESS',
                event,
                patient_id=getattr(query_ds, 'PatientID', None),
                study_instance_uid=getattr(query_ds, 'StudyInstanceUID', None),
                series_instance_uid=getattr(query_ds, 'SeriesInstanceUID', None)
            )
            # First yield is the number of sub-operations (0 for no matches)
            yield 0
            return
        
        # First yield: number of sub-operations (total files to send)
        num_sub_operations = len(matches)
        yield num_sub_operations
        
        # Send files back to requestor. pynetdicom performs and tracks each
        # C-STORE sub-operation itself — the handler only supplies the
        # datasets, and every declared sub-operation must receive exactly one
        # (status, dataset) yield so the framework's counters stay honest.
        sent_count = 0
        failed_count = 0
        
        for file_path in matches:
            try:
                # Read the DICOM file
                ds = dcmread(file_path)
            except Exception as e:
                logger.error(f"Error reading file {mask_sensitive_data(file_path, 'file_path')}: {str(e)}")
                failed_count += 1
                # Yield a failure status for this sub-operation
                yield (0xC000, None)  # Error: cannot understand/transfer
                continue
                
            # Check if the requestor accepts this SOP Class and Transfer Syntax
            # Get the accepted presentation contexts from the association
            sop_class_uid = ds.SOPClassUID
            current_transfer_syntax = ds.file_meta.TransferSyntaxUID if hasattr(ds, 'file_meta') else None
            
            # Find an accepted presentation context for this SOP Class
            accepted_contexts = [cx for cx in event.assoc.accepted_contexts 
                               if cx.abstract_syntax == sop_class_uid]
            
            if not accepted_contexts:
                logger.warning(f"No accepted context for SOP Class {sop_class_uid}, failing sub-operation for file {mask_sensitive_data(file_path, 'file_path')}")
                failed_count += 1
                yield (0xC000, None)  # Error: cannot transfer in this association
                continue
            
            # Get the first accepted transfer syntax for this SOP Class
            accepted_transfer_syntax = accepted_contexts[0].transfer_syntax[0]
            
            # If the file's transfer syntax doesn't match, convert it
            if current_transfer_syntax and current_transfer_syntax != accepted_transfer_syntax:
                logger.debug(f"Converting from {current_transfer_syntax} to {accepted_transfer_syntax}")
                # Check if the dataset is compressed and needs decompression
                try:
                    # Only decompress if the current transfer syntax is compressed
                    compressed_syntaxes = [
                        '1.2.840.10008.1.2.4.50',  # JPEG Baseline
                        '1.2.840.10008.1.2.4.51',  # JPEG Extended
                        '1.2.840.10008.1.2.4.57',  # JPEG Lossless
                        '1.2.840.10008.1.2.4.70',  # JPEG Lossless SV1
                        '1.2.840.10008.1.2.4.90',  # JPEG 2000 Lossless
                        '1.2.840.10008.1.2.4.91',  # JPEG 2000
                        '1.2.840.10008.1.2.5',     # RLE Lossless
                    ]
                    if current_transfer_syntax in compressed_syntaxes:
                        ds.decompress()
                        logger.debug(f"Decompressed dataset from {current_transfer_syntax}")
                except Exception as e:
                    logger.debug(f"Decompression not needed or failed: {str(e)}")
                
                # Update the transfer syntax in file_meta
                if hasattr(ds, 'file_meta'):
                    ds.file_meta.TransferSyntaxUID = accepted_transfer_syntax
            
            # Send the dataset back to the requestor — the pynetdicom
            # framework handles the C-STORE sub-operation and its result.
            yield (0xFF00, ds)  # Pending with dataset
            sent_count += 1
            
        # Log the transaction
        final_status = 'SUCCESS' if failed_count == 0 else 'FAILURE'
        service._log_transaction(
            'C-GET',
            final_status,
            event,
            patient_id=getattr(query_ds, 'PatientID', None),
            study_instance_uid=getattr(query_ds, 'StudyInstanceUID', None),
            series_instance_uid=getattr(query_ds, 'SeriesInstanceUID', None)
        )
        
        logger.info(f"C-GET completed: {sent_count} sent, {failed_count} failed")
        
        # Final success status
        yield (0x0000, None)
        
    except Exception as e:
        logger.error(
            f"C-GET failed: {str(e)} — {calling_ae} ({remote_ip})",
            exc_info=True,
        )
        # Failure-recording must not itself blow up (the peer still owes
        # a final status response).
        try:
            service._log_transaction(
                'C-GET',
                'FAILURE',
                event,
                error_message=str(e)
            )
            service.service_status.total_errors += 1
            service.service_status.save()
        except Exception as log_err:  # noqa: BLE001 - log-and-continue by design
            logger.error(f"C-GET: could not record FAILURE state: {log_err}")
        yield (0xC000, None)  # Error: Cannot understand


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
        
        logger.info(f"C-GET found {len(matches)} matching files from database at {query_level} level ({len(queryset)} instances + {len(rt_queryset)} RT Structures)")
        return matches
        
    except Exception as e:
        logger.error(f"Error querying database for C-GET: {str(e)}")
        return []


