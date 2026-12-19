"""
DICOM Query/Retrieve Service (SCU) implementation.
Provides C-FIND, C-MOVE, and C-GET operations to query and retrieve data from remote DICOM nodes.
"""

import logging
import os
import time
import uuid
from datetime import datetime
from pathlib import Path

from pynetdicom import AE, evt, debug_logger, StoragePresentationContexts
from pynetdicom.sop_class import (
    Verification,
    PatientRootQueryRetrieveInformationModelFind,
    StudyRootQueryRetrieveInformationModelFind,
    PatientStudyOnlyQueryRetrieveInformationModelFind,
    PatientRootQueryRetrieveInformationModelMove,
    StudyRootQueryRetrieveInformationModelMove,
    PatientStudyOnlyQueryRetrieveInformationModelMove,
    PatientRootQueryRetrieveInformationModelGet,
    StudyRootQueryRetrieveInformationModelGet,
    PatientStudyOnlyQueryRetrieveInformationModelGet,
)
from pynetdicom.presentation import build_context
from pydicom.dataset import Dataset
from pydicom.uid import (
    ImplicitVRLittleEndian,
    ExplicitVRLittleEndian,
    ExplicitVRBigEndian
)

from django.utils import timezone
from django.db import transaction as db_transaction

from .models import (
    RemoteDicomNode,
    DicomQuery,
    DicomQueryResult,
    DicomRetrieveJob,
    DicomServerConfig
)

logger = logging.getLogger(__name__)


class DicomQueryRetrieveService:
    """
    DICOM Query/Retrieve Service Class User (SCU) implementation.
    Provides methods to query and retrieve DICOM data from remote nodes.
    """
    
    def __init__(self, remote_node=None):
        """Initialize the Query/Retrieve service.

        The Application Entity is created lazily on first use so that a
        long-lived service instance (poller) never carries a stale AE,
        and construction is skipped entirely when the service is only
        used for its non-network helpers.

        ``remote_node`` (a RemoteDicomNode, usually the job's node) is used
        to size the presentation-context list: the Move/Get contexts are
        limited to the node's Query/Retrieve Information Model so the
        requested list stays under the 128-context DICOM limit once the
        120 storage contexts are included (F27).
        """
        self._ae = None
        self._remote_node = remote_node
    
    @property
    def ae(self):
        """Lazily-built Application Entity (one per process/instance)."""
        if self._ae is None:
            self._initialize_ae()
        return self._ae
    
    def _initialize_ae(self):
        """Initialize the Application Entity for SCU operations."""
        try:
            # Get our local AE title from config
            config = DicomServerConfig.objects.get(pk=1)
            ae_title = config.ae_title
            connection_timeout = config.connection_timeout
        except DicomServerConfig.DoesNotExist:
            ae_title = 'DRAW_SCU'
            connection_timeout = 15
            logger.warning("DicomServerConfig not found, using default AE title: DRAW_SCU")
        
        self._ae = AE(ae_title=ae_title)
        # pynetdicom 3.x defaults connection_timeout to None (no TCP connect
        # timeout). Cap it so an unreachable remote node fails fast rather
        # than hanging an outbound Q/R job indefinitely.
        self._ae.connection_timeout = connection_timeout
        
        # Define transfer syntaxes to use for all presentation contexts
        # Use standard uncompressed transfer syntaxes for Q/R operations
        transfer_syntaxes = [
            ImplicitVRLittleEndian,
            ExplicitVRLittleEndian,
            ExplicitVRBigEndian
        ]
        
        # Add presentation context for C-ECHO (Verification)
        self.ae.add_requested_context(Verification, transfer_syntaxes)
        
        # Add presentation contexts for C-FIND (all models: the query level
        # is chosen per job).
        self.ae.add_requested_context(PatientRootQueryRetrieveInformationModelFind, transfer_syntaxes)
        self.ae.add_requested_context(StudyRootQueryRetrieveInformationModelFind, transfer_syntaxes)
        self.ae.add_requested_context(PatientStudyOnlyQueryRetrieveInformationModelFind, transfer_syntaxes)
        
        # Move/Get contexts: only the node's Query/Retrieve Information
        # Model (the UI exposes study / patient / patient-study per node).
        # Without the node we fall back to the Study Root model — still
        # well under the 128-context limit once storage contexts are added.
        model = getattr(self._remote_node, 'query_retrieve_model', '') or 'study'
        move_class, get_class = self._node_retrieve_classes(model)
        self.ae.add_requested_context(move_class, transfer_syntaxes)
        self.ae.add_requested_context(get_class, transfer_syntaxes)
        
        # F27: C-GET delivers instances via C-STORE sub-operations on the
        # SAME association, and the remote C-GET-SCP only has the SCU role
        # for a storage context that we *requested* on this association.
        # (The old code registered them as *supported* contexts — inert on
        # an outbound association, so every outbound C-GET failed with
        # A702 "no context for the SCU role" at the first sub-operation.)
        # pynetdicom's requested-context limit is 128: 1 (echo) + 3 (find)
        # + 2 (move/get for the node model) + 120 (storage) = 126.
        storage_ts = self._configured_storage_transfer_syntaxes()
        if storage_ts:
            self.ae.transfer_syntaxes = storage_ts
        for context in StoragePresentationContexts:
            self.ae.add_requested_context(context.abstract_syntax)
        
        logger.info(f"Query/Retrieve service initialized with AE title: {ae_title} "
                    f"({len(self.ae.requested_contexts)} requested contexts)")
    
    @staticmethod
    def _node_retrieve_classes(model):
        """Move/Get abstract syntaxes for a node's Q/R information model."""
        classes = {
            'patient': (PatientRootQueryRetrieveInformationModelMove,
                        PatientRootQueryRetrieveInformationModelGet),
            'patient_study': (PatientStudyOnlyQueryRetrieveInformationModelMove,
                              PatientStudyOnlyQueryRetrieveInformationModelGet),
        }
        return classes.get(model,
                           (StudyRootQueryRetrieveInformationModelMove,
                            StudyRootQueryRetrieveInformationModelGet))
    
    @staticmethod
    def _configured_storage_transfer_syntaxes():
        """Storage transfer syntaxes from the DICOM server config.

        Delegates to DicomServerConfig.storage_transfer_syntaxes — the single
        source of truth shared with the listener (supported contexts) and
        outbound C-STORE push.
        """
        try:
            config = DicomServerConfig.objects.get(pk=1)
        except DicomServerConfig.DoesNotExist:
            return []
        return config.storage_transfer_syntaxes()
    
    def _handle_cstore_subop(self, event):
        """
        EVT_C_STORE handler for C-GET sub-operations.
        
        During C-GET, the remote SCP sends C-STORE requests over the same
        association. This handler writes each received instance to the
        configured storage directory and registers it in the database.
        """
        try:
            ds = event.dataset
            ds.file_meta = event.file_meta
            
            from .handlers.c_store_handler import (
                _get_storage_path, _get_filename, _process_cstore_file_to_database,
            )
            
            try:
                storage_path = _get_storage_path(None, ds)
            except Exception:
                from dicom_handler.models import SystemConfiguration
                storage_path = SystemConfiguration.load().folder_configuration or os.getcwd()
            
            os.makedirs(storage_path, exist_ok=True)
            
            try:
                filename = _get_filename(None, ds)
            except Exception:
                sop_uid = getattr(ds, 'SOPInstanceUID', f"instance_{int(time.time()*1000)}")
                filename = f"{sop_uid}.dcm"
            
            file_path = os.path.join(storage_path, filename)
            ds.save_as(file_path, enforce_file_format=True)
            
            calling_ae = event.assoc.requestor.ae_title
            result = _process_cstore_file_to_database(file_path, ds, ae_title=calling_ae)
            logger.info(
                f"[C-GET] Stored sub-operation result "
                f"(registration: {result.get('status', 'unknown')})"
            )
            return 0x0000
        except Exception as e:
            logger.error(f"[C-GET] Failed to store received instance: {e}", exc_info=True)
            return 0xC210  # Cannot understand / out of resources

    
    def test_connection(self, remote_node, node_test=None):
        """
        Test connection to a remote DICOM node using C-ECHO.
        
        Args:
            remote_node: RemoteDicomNode instance
            node_test: optional DicomConnectionTest row to fill with the
                result (job-row contract: the web view creates the row and
                the DICOM service poller executes the test)
        
        Returns:
            tuple: (success: bool, message: str)
        """
        success, message = self._perform_echo(remote_node)
        
        if node_test is not None:
            node_test.status = 'success' if success else 'failed'
            node_test.message = message
            node_test.checked_at = timezone.now()
            node_test.save()
        
        return success, message
    
    def _perform_echo(self, remote_node):
        """Run a C-ECHO against remote_node. Returns (success, message)."""
        try:
            # Check if node supports outgoing operations (Q/R)
            if not remote_node.outgoing_ae_title:
                # Node only supports incoming connections (C-STORE only)
                logger.info(f"Node {remote_node.name} is configured for incoming connections only (no Q/R support)")
                return False, "This node is configured for incoming connections only. Connection test requires Query/Retrieve capabilities."
            
            logger.info(f"Testing connection to {remote_node.name} ({remote_node.host}:{remote_node.port})")
            
            # Create association
            assoc = self.ae.associate(
                remote_node.host,
                remote_node.port,
                ae_title=remote_node.outgoing_ae_title,
                max_pdu=remote_node.max_pdu_size
            )
            
            if assoc.is_established:
                # Send C-ECHO
                status = assoc.send_c_echo()
                assoc.release()
                
                if status and status.Status == 0x0000:
                    remote_node.update_last_connection()
                    logger.info(f"Connection test successful: {remote_node.name}")
                    return True, "Connection successful"
                else:
                    logger.warning(f"C-ECHO failed for {remote_node.name}")
                    return False, "C-ECHO failed"
            else:
                logger.error(f"Failed to establish association with {remote_node.name}")
                return False, "Failed to establish association"
                
        except Exception:
            logger.error(f"Connection test failed for {remote_node.name}", exc_info=True)
            return False, "Connection test failed"
    
    def query(self, remote_node, query_level, query_params, user=None, query_obj=None):
        """
        Perform C-FIND query on a remote DICOM node.
        
        Args:
            remote_node: RemoteDicomNode instance
            query_level: Query level ('PATIENT', 'STUDY', 'SERIES', 'IMAGE')
            query_params: Dictionary of DICOM tags to query
            user: User who initiated the query (optional)
            query_obj: optional pre-created DicomQuery row to execute against
                (job-row contract: the web view creates the row and the DICOM
                service poller executes it)
        
        Returns:
            DicomQuery instance
        """
        # Create query record (unless a pre-created row was provided)
        if query_obj is None:
            query_obj = DicomQuery.objects.create(
                query_id=uuid.uuid4(),
                remote_node=remote_node,
                query_level=query_level,
                query_parameters=query_params,
                initiated_by=user,
                status='pending'
            )
        
        try:
            logger.info(f"Starting C-FIND query {query_obj.query_id} on {remote_node.name}")
            query_obj.status = 'in_progress'
            query_obj.save()
            
            start_time = time.time()
            
            # Build query dataset
            ds = self._build_query_dataset(query_level, query_params)
            
            # Select appropriate SOP class based on remote node's model
            sop_class = self._get_find_sop_class(remote_node.query_retrieve_model)
            
            # Perform query
            results = []
            assoc = self.ae.associate(
                remote_node.host,
                remote_node.port,
                ae_title=remote_node.outgoing_ae_title,
                max_pdu=remote_node.max_pdu_size
            )
            
            if assoc.is_established:
                responses = assoc.send_c_find(ds, sop_class)
                
                for status, identifier in responses:
                    # pynetdicom yields an *empty* Dataset as the status when
                    # the peer timed out, aborted the association, or sent an
                    # invalid response (see Association.send_c_find docs).
                    # An empty Dataset is falsy (Dataset defines __len__) and
                    # has no Status element — surface that as a clear failure
                    # instead of crashing on `status.Status` (the 2026-12-05
                    # "'Dataset' object has no attribute 'Status'" crash).
                    status_code = getattr(status, 'Status', None) if status is not None else None
                    if status_code is None:
                        raise RuntimeError(
                            "C-FIND aborted: the peer closed the association "
                            "or sent an invalid response (pynetdicom yielded "
                            f"no status; {len(results)} result(s) received before the abort)"
                        )
                    if status_code in (0xFF00, 0xFF01):  # Pending
                        if identifier:
                            results.append(identifier)
                            self._save_query_result(query_obj, identifier, query_level)
                    elif status_code == 0x0000:  # Success
                        logger.info(f"Query completed successfully: {len(results)} results")
                    else:
                        logger.warning(f"Query returned status: 0x{status_code:04X}")
                
                assoc.release()
                remote_node.update_last_connection()
            else:
                raise Exception("Failed to establish association")
            
            # Mark query as completed
            duration = time.time() - start_time
            query_obj.mark_completed(len(results), duration)
            
            logger.info(f"Query {query_obj.query_id} completed: {len(results)} results in {duration:.2f}s")
            return query_obj
            
        except Exception as e:
            logger.error(f"Query {query_obj.query_id} failed: {str(e)}")
            query_obj.mark_failed(str(e))
            raise
    
    def retrieve_move(self, remote_node, study_uid, series_uid=None, user=None, job=None):
        """
        Retrieve DICOM data using C-MOVE.
        
        Args:
            remote_node: RemoteDicomNode instance
            study_uid: Study Instance UID to retrieve
            series_uid: Series Instance UID (optional, for series-level retrieve)
            user: User who initiated the retrieve (optional)
            job: optional pre-created DicomRetrieveJob row to execute against
                (job-row contract: the web view creates the row and the DICOM
                service poller executes it)
        
        Returns:
            DicomRetrieveJob instance
        """
        # Determine retrieve level
        if series_uid:
            retrieve_level = 'SERIES'
        else:
            retrieve_level = 'STUDY'
        
        # Create retrieve job (unless a pre-created row was provided)
        if job is None:
            job = DicomRetrieveJob.objects.create(
                job_id=uuid.uuid4(),
                remote_node=remote_node,
                retrieve_method='C-MOVE',
                retrieve_level=retrieve_level,
                study_instance_uid=study_uid,
                series_instance_uid=series_uid or '',
                initiated_by=user,
                status='pending'
            )
        
        try:
            logger.info(f"Starting C-MOVE retrieve job {job.job_id}")
            job.mark_started()
            
            # Build move dataset
            ds = Dataset()
            ds.QueryRetrieveLevel = retrieve_level
            ds.StudyInstanceUID = study_uid
            if series_uid:
                ds.SeriesInstanceUID = series_uid
            
            # Get move destination AE title
            move_dest = remote_node.move_destination_ae
            if not move_dest:
                try:
                    config = DicomServerConfig.objects.get(pk=1)
                    move_dest = config.ae_title
                except DicomServerConfig.DoesNotExist:
                    move_dest = 'DRAW_SCP'
            
            # Select appropriate SOP class
            sop_class = self._get_move_sop_class(remote_node.query_retrieve_model)
            
            # Perform C-MOVE
            assoc = self.ae.associate(
                remote_node.host,
                remote_node.port,
                ae_title=remote_node.outgoing_ae_title,
                max_pdu=remote_node.max_pdu_size
            )
            
            final_status = None
            if assoc.is_established:
                responses = assoc.send_c_move(ds, move_dest, sop_class)

                for status, identifier in responses:
                    if status:
                        final_status = status
                        # Update progress based on status
                        if hasattr(status, 'NumberOfRemainingSuboperations'):
                            remaining = status.NumberOfRemainingSuboperations
                            completed = status.NumberOfCompletedSuboperations
                            failed = status.NumberOfFailedSuboperations

                            total = remaining + completed + failed
                            if job.total_instances == 0:
                                job.total_instances = total

                            job.completed_instances = completed
                            job.failed_instances = failed
                            job.save()

                        if status.Status == 0x0000:  # Success
                            logger.info(f"C-MOVE completed successfully")
                            break

                assoc.release()
                remote_node.update_last_connection()
            else:
                raise Exception("Failed to establish association")

            # A C-MOVE "success" only means the remote finished attempting the
            # move - instances are delivered on a SEPARATE inbound C-STORE
            # association. Reconcile the job against what was actually stored.
            stored = _count_stored_instances_for_study(study_uid, since=job.started_at)

            # A fatal final C-MOVE status means the remote refused/errored the
            # whole operation (destination unreachable, all sub-operations
            # failed, ...). Warnings (0xBxxx, e.g. some sub-ops failed) and
            # cancels (0xFE00) are NOT fatal - let reconciliation below decide
            # completed vs partial vs failed from what actually arrived.
            if _is_fatal_final_status(final_status):
                reason = getattr(final_status, 'FailureReason', None)
                detail = f" (failure reason 0x{reason:04X})" if reason is not None else ""
                job.mark_failed(
                    f"C-MOVE rejected by remote node: status "
                    f"0x{final_status.Status:04X}{detail} "
                    f"({stored} instances stored)"
                )
                return job

            if stored < 0:
                # Reconciliation unavailable - fall back to protocol counters.
                job.mark_completed()
            elif stored == 0:
                # Protocol finished but nothing arrived - the inbound C-STORE
                # leg failed (destination unreachable, AE not authorized, ...
                # or the remote cancelled/warned before sending anything).
                job.mark_failed(
                    "C-MOVE finished but no instances were stored. "
                    "Check that the remote node can reach this server's DICOM "
                    "port and that its AE title is allowed for incoming "
                    "connections (move destination: "
                    f"{move_dest})."
                )
            else:
                job.mark_completed(completed=stored, total=stored)

            logger.info(f"Retrieve job {job.job_id} finished: {stored} instances stored")
            return job
            
        except Exception as e:
            logger.error(f"Retrieve job {job.job_id} failed: {str(e)}")
            job.mark_failed(str(e))
            raise
    
    def retrieve_get(self, remote_node, study_uid, series_uid=None, user=None, job=None):
        """
        Retrieve DICOM data using C-GET.
        
        Args:
            remote_node: RemoteDicomNode instance
            study_uid: Study Instance UID to retrieve
            series_uid: Series Instance UID (optional, for series-level retrieve)
            user: User who initiated the retrieve (optional)
            job: optional pre-created DicomRetrieveJob row to execute against
                (job-row contract: the web view creates the row and the DICOM
                service poller executes it)
        
        Returns:
            DicomRetrieveJob instance
        """
        # Determine retrieve level
        if series_uid:
            retrieve_level = 'SERIES'
        else:
            retrieve_level = 'STUDY'
        
        # Create retrieve job (unless a pre-created row was provided)
        if job is None:
            job = DicomRetrieveJob.objects.create(
                job_id=uuid.uuid4(),
                remote_node=remote_node,
                retrieve_method='C-GET',
                retrieve_level=retrieve_level,
                study_instance_uid=study_uid,
                series_instance_uid=series_uid or '',
                initiated_by=user,
                status='pending'
            )
        
        try:
            logger.info(f"Starting C-GET retrieve job {job.job_id}")
            job.mark_started()
            
            # Build get dataset
            ds = Dataset()
            ds.QueryRetrieveLevel = retrieve_level
            ds.StudyInstanceUID = study_uid
            if series_uid:
                ds.SeriesInstanceUID = series_uid
            
            # Select appropriate SOP class
            sop_class = self._get_get_sop_class(remote_node.query_retrieve_model)
            
            # C-GET delivers instances via C-STORE sub-operations on the same
            # association with reversed roles (we are the Storage SCP). We must
            # therefore propose the storage presentation contexts ourselves and
            # attach SCP/SCU Role Selection items saying we take the SCP role.
            from pynetdicom import build_role
            from pynetdicom.presentation import build_context
            
            transfer_syntaxes = [
                ImplicitVRLittleEndian,
                ExplicitVRLittleEndian,
                ExplicitVRBigEndian
            ]
            
            contexts = [build_context(sop_class, transfer_syntaxes)]
            roles = []
            for cx in StoragePresentationContexts:
                contexts.append(build_context(cx.abstract_syntax, transfer_syntaxes))
                roles.append(build_role(cx.abstract_syntax, scp_role=True))
            
            # Perform C-GET
            assoc = self.ae.associate(
                remote_node.host,
                remote_node.port,
                ae_title=remote_node.outgoing_ae_title,
                max_pdu=remote_node.max_pdu_size,
                contexts=contexts,
                ext_neg=roles,
                evt_handlers=[(evt.EVT_C_STORE, self._handle_cstore_subop)],
            )
            
            final_status = None
            if assoc.is_established:
                responses = assoc.send_c_get(ds, sop_class)
                
                for status, identifier in responses:
                    if status:
                        final_status = status
                        # Update progress
                        if hasattr(status, 'NumberOfRemainingSuboperations'):
                            remaining = status.NumberOfRemainingSuboperations
                            completed = status.NumberOfCompletedSuboperations
                            failed = status.NumberOfFailedSuboperations
                            
                            total = remaining + completed + failed
                            if job.total_instances == 0:
                                job.total_instances = total
                            
                            job.completed_instances = completed
                            job.failed_instances = failed
                            job.save()
                        
                        if status.Status == 0x0000:  # Success
                            logger.info(f"C-GET completed successfully")
                            break
                
                assoc.release()
                remote_node.update_last_connection()
            else:
                raise Exception("Failed to establish association")
            
            # C-GET sub-operations are C-STOREs on this same association, so
            # reconcile against what actually reached the database. Warnings
            # (0xBxxx) and cancels (0xFE00) are not fatal - see
            # _is_fatal_final_status.
            stored = _count_stored_instances_for_study(study_uid, since=job.started_at)
            
            if _is_fatal_final_status(final_status):
                reason = getattr(final_status, 'FailureReason', None)
                detail = f" (failure reason 0x{reason:04X})" if reason is not None else ""
                job.mark_failed(
                    f"C-GET failed: status 0x{final_status.Status:04X}{detail} "
                    f"({stored} instances stored)"
                )
                return job
            
            if stored < 0:
                # Reconciliation unavailable - fall back to protocol counters.
                job.mark_completed()
            elif stored == 0:
                job.mark_failed(
                    "C-GET finished but no instances were stored."
                )
            else:
                job.mark_completed(completed=stored, total=stored)
            
            logger.info(f"Retrieve job {job.job_id} finished: {stored} instances stored")
            return job
            
        except Exception as e:
            logger.error(f"Retrieve job {job.job_id} failed: {str(e)}")
            job.mark_failed(str(e))
            raise
    
    # Helper Methods
    
    # Attributes to request in every C-FIND, per query level (PS3.4 C.4.2.2).
    # An attribute present in the request with NO value is a universal match
    # (it never restricts matching), and peers are supposed to return it in
    # the response when present. Some peers — most notably the DCMTK-based
    # Q/R SCPs (dcmqrscp / dcm4chee, self-id "OFFIS_DCMTK_xxx") — return
    # ONLY the attributes present in the request identifier, so without
    # these the match responses arrive stripped of PatientID/PatientName/
    # UIDs and the query UI shows "Unknown" (verified live 2026-12-06:
    # bare request -> 3 generic attrs; request with empty-valued attrs ->
    # full match data). Peers like Orthanc ignore empty constraints and
    # return their indexed attributes regardless, so including them is
    # safe everywhere. (F30 removed these believing C-FIND has no return-tag
    # concept — that broke DCMTK peers; restored with this rationale.)
    _FIND_RETURN_ATTRIBUTES = {
        'PATIENT': ('PatientID', 'PatientName', 'PatientBirthDate', 'PatientSex'),
        'STUDY': ('PatientID', 'PatientName', 'StudyInstanceUID', 'StudyDate',
                  'StudyTime', 'StudyDescription', 'AccessionNumber',
                  'ModalitiesInStudy', 'NumberOfStudyRelatedSeries',
                  'NumberOfStudyRelatedInstances'),
        'SERIES': ('StudyInstanceUID', 'SeriesInstanceUID', 'Modality',
                   'SeriesNumber', 'SeriesDescription',
                   'NumberOfSeriesRelatedInstances'),
        'IMAGE': ('StudyInstanceUID', 'SeriesInstanceUID', 'SOPInstanceUID',
                  'InstanceNumber'),
    }
    
    def _build_query_dataset(self, query_level, query_params):
        """Build DICOM dataset for C-FIND query.

        Contains the query level, the attributes the user actually set
        (with their values), and — as empty-valued universal matches — the
        standard attributes for the level we want back in the response
        (see ``_FIND_RETURN_ATTRIBUTES``). The empty-valued attributes are
        required for interop with DCMTK-based Q/R SCPs, which return only
        what was requested; they are harmless for peers that ignore them.
        """
        ds = Dataset()
        ds.QueryRetrieveLevel = query_level
        
        # Add query parameters (only the attributes the user actually set)
        for tag, value in query_params.items():
            if value not in (None, ''):
                setattr(ds, tag, value)
        
        # Request the standard attributes for this level so peers include
        # them in the match responses (empty value = universal match).
        for attr in self._FIND_RETURN_ATTRIBUTES.get(query_level, ()):
            if getattr(ds, attr, None) in (None, ''):
                setattr(ds, attr, '')
        
        return ds
    
    def _save_query_result(self, query_obj, identifier, query_level):
        """Save a query result to the database."""
        try:
            # Extract common fields
            result_data = {
                'patient_id': getattr(identifier, 'PatientID', ''),
                'patient_name': str(getattr(identifier, 'PatientName', '')),
                'study_instance_uid': getattr(identifier, 'StudyInstanceUID', ''),
                'series_instance_uid': getattr(identifier, 'SeriesInstanceUID', ''),
                'modality': getattr(identifier, 'Modality', ''),
            }
            
            # Parse study date
            study_date = getattr(identifier, 'StudyDate', None)
            if study_date:
                try:
                    result_data['study_date'] = datetime.strptime(study_date, '%Y%m%d').date()
                except:
                    pass
            
            # Get descriptions
            result_data['study_description'] = getattr(identifier, 'StudyDescription', '')
            result_data['series_description'] = getattr(identifier, 'SeriesDescription', '')
            
            # Get number of instances
            num_instances = getattr(identifier, 'NumberOfSeriesRelatedInstances', None)
            if not num_instances:
                num_instances = getattr(identifier, 'NumberOfStudyRelatedInstances', None)
            if num_instances:
                try:
                    result_data['number_of_instances'] = int(num_instances)
                except:
                    pass
            
            # Convert dataset to JSON
            result_json = {}
            for elem in identifier:
                try:
                    result_json[elem.keyword] = str(elem.value)
                except:
                    pass
            
            # Create result record
            DicomQueryResult.objects.create(
                query=query_obj,
                result_data=result_json,
                **result_data
            )
            
        except Exception as e:
            logger.error(f"Failed to save query result: {str(e)}")
    
    def _get_find_sop_class(self, model):
        """Get appropriate C-FIND SOP class based on query/retrieve model."""
        if model == 'patient':
            return PatientRootQueryRetrieveInformationModelFind
        elif model == 'study':
            return StudyRootQueryRetrieveInformationModelFind
        elif model == 'patient_study':
            return PatientStudyOnlyQueryRetrieveInformationModelFind
        else:
            return StudyRootQueryRetrieveInformationModelFind
    
    def _get_move_sop_class(self, model):
        """Get appropriate C-MOVE SOP class based on query/retrieve model."""
        if model == 'patient':
            return PatientRootQueryRetrieveInformationModelMove
        elif model == 'study':
            return StudyRootQueryRetrieveInformationModelMove
        elif model == 'patient_study':
            return PatientStudyOnlyQueryRetrieveInformationModelMove
        else:
            return StudyRootQueryRetrieveInformationModelMove
    
    def _get_get_sop_class(self, model):
        """Get appropriate C-GET SOP class based on query/retrieve model."""
        if model == 'patient':
            return PatientRootQueryRetrieveInformationModelGet
        elif model == 'study':
            return StudyRootQueryRetrieveInformationModelGet
        else:
            return StudyRootQueryRetrieveInformationModelGet


def _is_fatal_final_status(final_status):
    """Whether a final C-MOVE/C-GET status means the remote refused/errored the
    whole operation.

    Only true failure codes (0x01xx-0xA9xx, 0xCxxx) are fatal. The
    legitimate *final* statuses that are NOT treated as rejection:
      * 0x0000 - success (handled by the caller before reconciliation)
      * 0xBxxx - warning, e.g. 0xB000/0xB001 "sub-operations complete, one or
        more failed" (partial success) or 0xB007 "sub-op count error"
      * 0xFE00 - cancelled
    Those flow on to the stored-instance reconciliation, which decides
    completed vs partial vs failed based on what actually arrived.
    """
    if final_status is None:
        return False
    s = getattr(final_status, 'Status', None)
    if s is None:
        return False
    return (0x0100 <= s < 0xB000) or (0xC000 <= s < 0xF000)


def _count_stored_instances_for_study(study_uid, since=None):
    """
    Count instances actually stored for a study (reconciliation after a
    C-MOVE/C-GET). C-MOVE delivers instances on a separate inbound C-STORE
    association, so the only trustworthy completion metric is what the SCP
    actually persisted.

    Args:
        study_uid: Study Instance UID to count
        since: Only count series created at/after this datetime

    Returns:
        int: instance count, or -1 if the count could not be determined
    """
    try:
        from dicom_handler.models import DICOMSeries
        qs = DICOMSeries.objects.filter(study__study_instance_uid=study_uid)
        if since:
            qs = qs.filter(created_at__gte=since)
        count = sum(s.instance_count or 0 for s in qs)
        if count > 0:
            return count
        # DB registration only covers CT/MR/PT modalities - fall back to the
        # C-STORE audit log so other modalities (RTSTRUCT, SC, ...) also count.
        from .models import DicomTransaction
        tx_qs = DicomTransaction.objects.filter(
            transaction_type='C-STORE',
            status='SUCCESS',
            study_instance_uid=study_uid,
        )
        if since:
            tx_qs = tx_qs.filter(timestamp__gte=since)
        return tx_qs.count()
    except Exception as e:
        logger.warning(f"Could not reconcile stored instances for study {study_uid}: {e}")
        return -1  # unknown - caller treats non-zero as "something arrived"


# Singleton instance
_service_instance = None


def get_qr_service_instance():
    """Get the singleton Query/Retrieve service instance."""
    global _service_instance
    if _service_instance is None:
        _service_instance = DicomQueryRetrieveService()
    return _service_instance
