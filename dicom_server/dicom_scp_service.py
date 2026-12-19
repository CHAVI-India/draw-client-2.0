"""
DICOM SCP (Service Class Provider) implementation using pynetdicom.
This module handles incoming DICOM connections and operations.
"""

import os
import logging
import threading
import time
from datetime import datetime
from pathlib import Path

from pynetdicom import AE, evt, StoragePresentationContexts, AllStoragePresentationContexts
from pynetdicom.sop_class import (
    Verification,
    CTImageStorage,
    MRImageStorage,
    RTStructureSetStorage,
    RTPlanStorage,
    RTDoseStorage,
    SecondaryCaptureImageStorage,
    PatientRootQueryRetrieveInformationModelFind,
    StudyRootQueryRetrieveInformationModelFind,
    PatientRootQueryRetrieveInformationModelMove,
    StudyRootQueryRetrieveInformationModelMove,
    PatientRootQueryRetrieveInformationModelGet,
    StudyRootQueryRetrieveInformationModelGet,
)
from pydicom import dcmread

from django.utils import timezone
from django.db import transaction as db_transaction

from .models import DicomServerConfig, RemoteDicomNode, DicomTransaction, DicomServiceStatus

logger = logging.getLogger(__name__)


class DicomSCPService:
    """
    DICOM SCP Service implementation using pynetdicom.
    Handles all DICOM operations including C-STORE, C-ECHO, C-FIND, C-MOVE, C-GET.
    """
    
    def __init__(self):
        self.ae = None
        self.server_thread = None
        self._is_running = False
        self.config = None
        self.service_status = None
        self._config_last_updated = None
        
    def initialize(self):
        """
        Initialize the DICOM SCP service with configuration from database.
        """
        try:
            from dicom_handler.models import SystemConfiguration
            
            self.config = DicomServerConfig.objects.get(pk=1)
            self.service_status, created = DicomServiceStatus.objects.get_or_create(pk=1)
            
            # Override storage path with SystemConfiguration folder_configuration
            system_config = SystemConfiguration.objects.get(pk=1)
            if system_config.folder_configuration:
                self.config.storage_root_path = system_config.folder_configuration
            
            # Set logging level (our own logger and pynetdicom's hierarchy —
            # F24: the DB field previously only affected the dicom_server.*
            # logger, so the UI's DEBUG choice added nothing to the
            # association trace)
            log_level = getattr(logging, self.config.logging_level, logging.INFO)
            logger.setLevel(log_level)
            logging.getLogger('pynetdicom').setLevel(log_level)
            
            # Create Application Entity
            self.ae = AE(ae_title=self.config.ae_title)

            # F26: stable implementation identity (see _set_implementation_identity)
            self._set_implementation_identity()

            # Configure supported SOP classes
            self._configure_sop_classes()
            
            # Configure transfer syntaxes
            self._configure_transfer_syntaxes()
            
            # Configure requested contexts (needed for C-MOVE sub-operations)
            self._configure_requested_contexts()
            
            # Set network parameters
            self.ae.maximum_pdu_size = self.config.max_pdu_size
            self.ae.network_timeout = self.config.network_timeout
            self.ae.acse_timeout = self.config.acse_timeout
            self.ae.dimse_timeout = self.config.dimse_timeout
            # pynetdicom 3.x defaults connection_timeout to None (no TCP
            # connect timeout). Without this, a C-MOVE push to an
            # unreachable destination hangs the handler thread forever and
            # the mover never gets any C-MOVE response. With it, the push
            # fails fast and pynetdicom answers 0xA801.
            self.ae.connection_timeout = self.config.connection_timeout
            self.ae.maximum_associations = self.config.max_associations
            
            # Strict PS3.8 §9.1 called-AE checking (config flag, default
            # off). When on, pynetdicom rejects at ACSE level any
            # A-ASSOCIATE-RQ whose called AE Title does not exactly match
            # this AE's title (reason 0x07, case-sensitive) — catches
            # misconfigured senders and probes early; when off, the
            # association is accepted and the C-STORE-level calling-AE
            # validation (require_calling_ae_validation) still gates the
            # data plane.
            self.ae.require_called_aet = bool(self.config.require_called_aet)
            
            self._config_last_updated = self.config.updated_at
            logger.info(f"DICOM SCP initialized: {self.config.ae_title} on {self.config.host}:{self.config.port}")
            return True
            
        except Exception:
            logger.exception("Failed to initialize DICOM SCP")
            return False
    
    def refresh_config(self, force=False):
        """
        Refresh configuration from database if it has been updated.
        This allows hot-reloading of certain settings without service restart.
        
        Args:
            force: If True, refresh regardless of update timestamp
            
        Returns:
            bool: True if config was refreshed, False otherwise
        """
        try:
            # Check if config has been updated in database
            latest_config = DicomServerConfig.objects.get(pk=1)
            
            if force or (self._config_last_updated and latest_config.updated_at > self._config_last_updated):
                logger.info("Configuration has been updated, refreshing...")
                self.config = latest_config
                self._config_last_updated = latest_config.updated_at
                
                # Update logging levels
                log_level = getattr(logging, self.config.logging_level, logging.INFO)
                logger.setLevel(log_level)
                logging.getLogger('pynetdicom').setLevel(log_level)
                
                logger.info("Configuration refreshed successfully")
                return True
            
            return False
            
        except Exception:
            logger.exception("Failed to refresh configuration")
            return False
    
    def get_fresh_config(self):
        """
        Get fresh configuration from database.
        Use this for critical settings that need to be always up-to-date.
        
        Returns:
            DicomServerConfig: Fresh configuration object from database
        """
        try:
            return DicomServerConfig.objects.get(pk=1)
        except Exception:
            logger.exception("Failed to get fresh config (falling back to cached config)")
            return self.config  # Fallback to cached config
    
    # F26: stable implementation identity (PS3.5 Annex U). pynetdicom's
    # defaults (1.2.826.0.1.3680043.9.3811.3.0.4 / PYNETDICOM_304) change with
    # every pynetdicom upgrade, so a peer's log matched against the
    # conformance statement (plan S4.14) would go stale. The 9999 segment
    # marks a self-defined (unregistered) UID base.
    IMPLEMENTATION_CLASS_UID = '1.2.826.0.1.3680043.9.9999.1.1'
    IMPLEMENTATION_VERSION_NAME = 'DRAWS'

    def _set_implementation_identity(self):
        self.ae.implementation_class_uid = self.IMPLEMENTATION_CLASS_UID
        self.ae.implementation_version_name = self.IMPLEMENTATION_VERSION_NAME

    def _configure_sop_classes(self):
        """
        Configure supported SOP classes based on configuration.
        """
        # Verification SOP Class (C-ECHO)
        if self.config.enable_c_echo:
            self.ae.add_supported_context(Verification)
        
        # Storage SOP Classes - Add ALL storage contexts for C-GET/C-MOVE compatibility
        # This ensures the SCP can send back any type of DICOM file during retrieve operations
        if self.config.enable_c_get or self.config.enable_c_move:
            # Add all storage presentation contexts to support any DICOM file type
            for context in AllStoragePresentationContexts:
                self.ae.add_supported_context(context.abstract_syntax)
            
            # For C-GET: Enable SCP/SCU role negotiation on storage contexts
            # C-GET requires the server to act as Storage SCU to send files back
            # on the same association (unlike C-MOVE which creates a new association)
            if self.config.enable_c_get:
                for cx in self.ae.supported_contexts:
                    # Only set roles for storage contexts, not QR contexts
                    if cx.abstract_syntax not in [
                        PatientRootQueryRetrieveInformationModelFind,
                        StudyRootQueryRetrieveInformationModelFind,
                        PatientRootQueryRetrieveInformationModelMove,
                        StudyRootQueryRetrieveInformationModelMove,
                        PatientRootQueryRetrieveInformationModelGet,
                        StudyRootQueryRetrieveInformationModelGet,
                        Verification
                    ]:
                        # Dual-role lock (F20). Verified against pynetdicom's
                        # SCP_SCU_ROLES LUT (presentation.py):
                        #  - a C-GET-SCU proposes (SCU=0, SCP=1) -> inverted
                        #    roles: it receives, we act as storage SCU and
                        #    send the C-STOREs on the association;
                        #  - a plain storage SCU that explicitly proposes
                        #    (SCU=1, SCP=0) keeps the default roles: we stay
                        #    storage SCP, so C-STORE push still works while
                        #    C-GET is enabled.
                        # The previous lock (scu_role=False, scp_role=True)
                        # rejected the second case (context result 1),
                        # breaking C-STORE from senders that include SCP/SCU
                        # Role Selection (e.g. dcmstow with -x) whenever
                        # C-GET was enabled.
                        cx.scp_role = True
                        cx.scu_role = True
        else:
            # If not using C-GET/C-MOVE, only add specific storage contexts based on config
            if self.config.support_ct_image_storage:
                self.ae.add_supported_context(CTImageStorage)
                
            if self.config.support_mr_image_storage:
                self.ae.add_supported_context(MRImageStorage)
                
            if self.config.support_rt_structure_storage:
                self.ae.add_supported_context(RTStructureSetStorage)
                
            if self.config.support_rt_plan_storage:
                self.ae.add_supported_context(RTPlanStorage)
                
            if self.config.support_rt_dose_storage:
                self.ae.add_supported_context(RTDoseStorage)
                
            if self.config.support_secondary_capture:
                self.ae.add_supported_context(SecondaryCaptureImageStorage)
        
        # Query/Retrieve SOP Classes
        if self.config.enable_c_find:
            self.ae.add_supported_context(PatientRootQueryRetrieveInformationModelFind)
            self.ae.add_supported_context(StudyRootQueryRetrieveInformationModelFind)
        
        if self.config.enable_c_move:
            self.ae.add_supported_context(PatientRootQueryRetrieveInformationModelMove)
            self.ae.add_supported_context(StudyRootQueryRetrieveInformationModelMove)
        
        if self.config.enable_c_get:
            self.ae.add_supported_context(PatientRootQueryRetrieveInformationModelGet)
            self.ae.add_supported_context(StudyRootQueryRetrieveInformationModelGet)
    
    def _configure_transfer_syntaxes(self):
        """
        Configure supported transfer syntaxes based on configuration.
        """
        # Single source of truth: DicomServerConfig.storage_transfer_syntaxes
        # (also used by the QR service and outbound C-STORE push).
        transfer_syntaxes = self.config.storage_transfer_syntaxes()
        
        # Apply transfer syntaxes to all supported contexts
        if transfer_syntaxes:
            for context in self.ae.supported_contexts:
                context.transfer_syntax = transfer_syntaxes
        
        return transfer_syntaxes
    
    def _configure_requested_contexts(self):
        """
        Register *requested* presentation contexts on this AE (F21).
        
        pynetdicom's C-MOVE SCP opens the second (sub-operation) association
        to the move destination with ``ae.associate(host, port, ...)`` and no
        explicit request contexts — it uses the AE's ``requested_contexts``.
        With an empty list ``AE.associate`` raises RuntimeError and every
        inbound C-MOVE fails with a C515 final response and a misleading
        "handler yielded an invalid destination" error (verified against
        pynetdicom 3.0.4: service_class._move_scp -> ae.associate).
        
        The sub-operation association carries C-STOREs, so we request
        storage contexts. When the full storage set is supported (Q/R
        enabled), the standard 120-class storage set is requested —
        AllStoragePresentationContexts has 170 items, over pynetdicom's
        128-item requested-context limit. Transfer syntaxes are the
        configured accept set (see _configure_transfer_syntaxes).
        """
        if not self.config.enable_c_move:
            return
        
        transfer_syntaxes = self._configure_transfer_syntaxes()
        if transfer_syntaxes:
            self.ae.transfer_syntaxes = transfer_syntaxes
        
        for context in StoragePresentationContexts:
            self.ae.add_requested_context(context.abstract_syntax)
        
        logger.info(
            f"Registered {len(self.ae.requested_contexts)} requested storage "
            f"context(s) for C-MOVE sub-operation associations"
        )
    
    def start(self):
        """
        Start the DICOM SCP service.
        """
        # Stuck-state guard: _is_running is a boolean shared with the worker
        # thread (which clears it on fatal errors). If the thread died between
        # setting it False and the caller noticing, the flag can be True while
        # nothing is actually listening — without this reset, start() would
        # return False forever and the supervisor would never recover.
        if self._is_running and not (
            self.server_thread is not None and self.server_thread.is_alive()
        ):
            logger.warning(
                "DICOM SCP service flagged running but the listener thread is "
                "dead — resetting state and (re)starting"
            )
            self._is_running = False

        if self._is_running:
            logger.warning("DICOM SCP service is already running")
            return False
        
        if not self.initialize():
            logger.error("Failed to initialize DICOM SCP service")
            return False
        
        try:
            # Create storage directory if it doesn't exist
            os.makedirs(self.config.storage_root_path, exist_ok=True)
            
            # Set up event handlers
            handlers = self._get_event_handlers()
            
            # Start the server in a separate thread
            self.server_thread = threading.Thread(
                target=self._run_server,
                args=(handlers,),
                daemon=True
            )
            self.server_thread.start()
            
            # Update service status
            self._is_running = True
            self.service_status.is_running = True
            self.service_status.service_started_at = timezone.now()
            self.service_status.process_id = os.getpid()
            self.service_status.save()
            
            # Update config last_service_start without triggering updated_at
            DicomServerConfig.objects.filter(pk=1).update(
                last_service_start=timezone.now()
            )
            
            # Note: the socket bind happens inside the worker thread (pynetdicom
            # start_server), so this line means "spawn + bookkeeping done" —
            # not "port listening". The supervisor process's readiness probe
            # (dicom_service.ScpListener) is what confirms the port accepts
            # connections; a bind failure surfaces as "DICOM SCP server error".
            logger.info(
                f"DICOM SCP service started on {self.config.host}:{self.config.port} "
                f"(listener thread spawned; awaiting readiness confirmation)"
            )
            return True
            
        except Exception:
            logger.exception("Failed to start DICOM SCP service")
            self._is_running = False
            # If the worker thread was already spawned before the failure
            # (e.g. a status-row write raised), it may already be binding or
            # bound the port. Stop it so we do not leave an orphaned listener
            # contradicting _is_running=False, and so the next start() attempt
            # is not defeated by our own "Address already in use".
            if self.server_thread is not None:
                logger.warning(
                    "DICOM SCP start failed after the listener thread was "
                    "spawned — stopping the orphaned thread"
                )
                try:
                    if self.ae:
                        self.ae.shutdown()
                    if self.server_thread.is_alive():
                        self.server_thread.join(timeout=5)
                except Exception:
                    logger.exception(
                        "Could not fully stop the orphaned DICOM SCP listener thread"
                    )
            return False
    
    def stop(self):
        """
        Stop the DICOM SCP service.
        """
        if not self._is_running:
            logger.warning("DICOM SCP service is not running")
            return False
        
        try:
            self._is_running = False
            
            # Shutdown the AE (in its own try: a failure here must not skip the
            # thread join and the status bookkeeping below)
            if self.ae:
                try:
                    self.ae.shutdown()
                except Exception:
                    logger.exception("AE shutdown failed during service stop")
            
            # Wait for server thread to finish
            if self.server_thread and self.server_thread.is_alive():
                self.server_thread.join(timeout=5)
                if self.server_thread.is_alive():
                    # If we exited under SIGTERM here, the OS will reap the
                    # process, but the port may stay held for a moment — the
                    # next boot's "Address already in use" (if any) is likely
                    # this, not an external conflict.
                    logger.warning(
                        "DICOM SCP listener thread still alive after 5s join "
                        "timeout — shutdown continuing; the port may remain "
                        "held briefly"
                    )
            
            # Update service status
            self.service_status.is_running = False
            self.service_status.service_stopped_at = timezone.now()
            self.service_status.active_connections = 0
            self.service_status.save()
            
            # Update config
            self.config.last_service_stop = timezone.now()
            self.config.save()
            
            logger.info("DICOM SCP service stopped")
            return True
            
        except Exception:
            logger.exception("Failed to stop DICOM SCP service")
            return False
    
    def restart(self):
        """
        Restart the DICOM SCP service.
        Reloads configuration from database before restarting.
        """
        logger.info("Restarting DICOM SCP service...")
        if not self.stop():
            logger.error(
                "Stop phase of restart failed — the old listener may still be "
                "holding the port; the bind below may fail with 'Address "
                "already in use'"
            )
        # Give the OS time to release the port after the (potentially slow)
        # AE shutdown; a bind failure here is the symptom to look for.
        logger.debug("Waiting 2s for the previous listener to release the port")
        time.sleep(2)
        
        # Reload configuration from database
        if not self.initialize():
            logger.error("Failed to reload configuration during restart")
            return False
        
        return self.start()
    
    def _run_server(self, handlers):
        """
        Run the DICOM SCP server (blocking call).
        """
        try:
            self.ae.start_server(
                (self.config.host, self.config.port),
                block=True,
                evt_handlers=handlers
            )
        except Exception:
            logger.exception(
                f"DICOM SCP server error on {self.config.host}:{self.config.port} "
                f"(AE title {self.config.ae_title}) — listener thread exiting"
            )
            self._is_running = False
    
    def _get_event_handlers(self):
        """
        Get event handlers for DICOM operations.
        """
        handlers = []
        
        # Association handlers
        handlers.append((evt.EVT_CONN_OPEN, self._handle_connection_open))
        handlers.append((evt.EVT_CONN_CLOSE, self._handle_connection_close))
        # EVT_REQUESTED is the correct place to validate and reject associations
        # Validation must happen BEFORE acceptance to avoid abort after accept
        handlers.append((evt.EVT_REQUESTED, self._handle_association_requested))
        handlers.append((evt.EVT_ACCEPTED, self._handle_association_accepted))
        handlers.append((evt.EVT_REJECTED, self._handle_association_rejected))
        handlers.append((evt.EVT_RELEASED, self._handle_association_released))
        handlers.append((evt.EVT_ABORTED, self._handle_association_aborted))
        
        # Service handlers
        if self.config.enable_c_echo:
            handlers.append((evt.EVT_C_ECHO, self._handle_c_echo))
        
        if self.config.enable_c_store:
            handlers.append((evt.EVT_C_STORE, self._handle_c_store))
        
        if self.config.enable_c_find:
            handlers.append((evt.EVT_C_FIND, self._handle_c_find))
        
        if self.config.enable_c_move:
            handlers.append((evt.EVT_C_MOVE, self._handle_c_move))
        
        if self.config.enable_c_get:
            handlers.append((evt.EVT_C_GET, self._handle_c_get))
        
        return handlers
    
    def _validate_calling_ae(self, calling_ae_title):
        """
        Validate calling AE title against allowed list using unified RemoteDicomNode model.
        """
        if not self.config.require_calling_ae_validation:
            return True
        
        # Allow empty AE title if validation is disabled
        if not calling_ae_title or calling_ae_title.strip() == '':
            if not self.config.require_calling_ae_validation:
                return True
            logger.debug("Empty calling AE title, checking if validation required")
        
        try:
            from django.core.cache import cache
            
            # Check cache first to avoid database query on every file
            cache_key = f'ae_validation_{calling_ae_title}'
            cached_result = cache.get(cache_key)
            
            if cached_result is not None:
                # Cache hit - use cached validation result
                if cached_result.get('valid'):
                    # Update last connection time asynchronously (non-blocking)
                    from .tasks import update_remote_node_connection_async
                    update_remote_node_connection_async.delay(cached_result['node_id'])
                return cached_result.get('valid', False)
            
            # Cache miss - query database
            remote_node = RemoteDicomNode.objects.filter(
                incoming_ae_title=calling_ae_title,
                allow_incoming=True,
                is_active=True
            ).first()
            
            if remote_node:
                # Cache the validation result for 60 seconds
                cache.set(cache_key, {'valid': True, 'node_id': remote_node.id}, 60)
                
                # Update last incoming connection time asynchronously (non-blocking)
                from .tasks import update_remote_node_connection_async
                update_remote_node_connection_async.delay(remote_node.id)
                return True
            else:
                # Cache negative result for 30 seconds (shorter to allow quick fixes)
                cache.set(cache_key, {'valid': False}, 30)
                return False
            
        except Exception as e:
            logger.error(f"Error validating calling AE: {str(e)}")
            return False

    def _is_local_liveness_peer(self, calling_ae, remote_ip):
        """True only for the reserved liveness self-test AE on loopback.

        The on-demand C-STORE self-test (``liveness.run_cstore_self_test``)
        acts as an SCU against this process's own listener using the fixed
        ``DEFAULT_SELFTEST_CALLING_AE``. There is deliberately no
        RemoteDicomNode row for it, so with ``require_calling_ae_validation``
        on it would be rejected at ACSE level and every self-test would fail.
        AE titles carry no authentication, so the exemption is granted ONLY
        when the peer's source address is loopback — a remote peer claiming
        the same title cannot present a 127.0.0.1/::1 source address and
        remains subject to the allow-list. This keeps the self-test on the
        real ACSE validation path (association logging, C-STORE handler, etc.)
        instead of bypassing access control outright.
        """
        from .liveness import DEFAULT_SELFTEST_CALLING_AE
        if calling_ae != DEFAULT_SELFTEST_CALLING_AE:
            return False
        try:
            import ipaddress
            return ipaddress.ip_address(remote_ip).is_loopback
        except (ValueError, TypeError):
            return False
    
    def _log_transaction(self, transaction_type, status, event, **kwargs):
        """
        Log DICOM transaction to database asynchronously using Celery.
        Non-blocking operation - queues the write to a background worker.
        """
        try:
            from .tasks import log_dicom_transaction_async
            
            transaction_data = {
                'transaction_type': transaction_type,
                'status': status,
                'calling_ae_title': event.assoc.requestor.ae_title if hasattr(event, 'assoc') else 'UNKNOWN',
                'called_ae_title': self.config.ae_title,
                'remote_ip': event.assoc.requestor.address if hasattr(event, 'assoc') else '0.0.0.0',
                'remote_port': event.assoc.requestor.port if hasattr(event, 'assoc') else 0,
            }
            transaction_data.update(kwargs)
            
            # Queue the database write to Celery worker (non-blocking)
            log_dicom_transaction_async.delay(transaction_data)
            
        except Exception as e:
            logger.error(f"Failed to queue transaction log: {str(e)}")
    
    # Event Handlers
    
    def _handle_connection_open(self, event):
        """Handle connection open event."""
        if self.config.log_connection_attempts:
            # event.address is a tuple (ip, port)
            address_info = event.address if isinstance(event.address, tuple) else (event.address, 'unknown')
            logger.info(f"Connection opened from {address_info[0]}:{address_info[1]}")
        
        # Update active connections
        self.service_status.total_connections += 1
        self.service_status.active_connections += 1
        self.service_status.last_connection_at = timezone.now()
        self.service_status.save()
    
    def _handle_connection_close(self, event):
        """Handle connection close event."""
        if self.config.log_connection_attempts:
            # event.address is a tuple (ip, port)
            address_info = event.address if isinstance(event.address, tuple) else (event.address, 'unknown')
            logger.info(f"Connection closed from {address_info[0]}:{address_info[1]}")
        
        # Update active connections
        self.service_status.active_connections = max(0, self.service_status.active_connections - 1)
        self.service_status.save()
    
    def _handle_association_requested(self, event):
        """
        Handle association requested event - VALIDATION HAPPENS HERE.
        This is the correct place to validate and reject associations BEFORE acceptance.
        If validation fails, send A-ASSOCIATE-RJ to properly reject the association.
        """
        # Get calling AE from the primitive (populated before handler is called)
        try:
            calling_ae_raw = event.assoc.requestor.primitive.calling_ae_title
            # pynetdicom >= 1.x hands us a str; older builds may give bytes
            if isinstance(calling_ae_raw, bytes):
                calling_ae = calling_ae_raw.decode('ascii').strip()
            else:
                calling_ae = (calling_ae_raw or '').strip()
        except (AttributeError, UnicodeDecodeError) as e:
            logger.warning(f"Failed to decode calling AE title: {e}")
            calling_ae = ''
        
        remote_ip = event.assoc.requestor.address
        
        logger.info(f"Association requested from {calling_ae} ({remote_ip})")
        
        # Validate calling AE title (the reserved local self-test AE is
        # exempted, but only for genuine loopback peers — see
        # _is_local_liveness_peer).
        if self._is_local_liveness_peer(calling_ae, remote_ip):
            logger.debug(
                f"Association validation exempt: local liveness self-test "
                f"({calling_ae} from {remote_ip})")
        elif not self._validate_calling_ae(calling_ae):
            logger.warning(f"Association rejected: Calling AE '{calling_ae}' not authorized")
            self._log_transaction(
                'ASSOCIATION',
                'REJECTED',
                event,
                error_message=f"Calling AE '{calling_ae}' not authorized"
            )
            # Send proper rejection (result=1: rejected-permanent, source=1: service-user, reason=3: calling-ae-title-not-recognized)
            event.assoc.acse.send_reject(0x01, 0x01, 0x03)
            return
        
        logger.debug(f"Association validation passed for {calling_ae} ({remote_ip})")
    
    def _handle_association_accepted(self, event):
        """
        Handle association accepted event.
        Validation already performed in EVT_REQUESTED handler.
        This handler logs the successful acceptance, including the
        per-context negotiation results (F22).
        """
        calling_ae = event.assoc.requestor.ae_title
        remote_ip = event.assoc.requestor.address
        
        logger.info(f"Association accepted from {calling_ae} ({remote_ip})")
        self._log_association_contexts(event.assoc)
        
        self._log_transaction(
            'ASSOCIATION',
            'SUCCESS',
            event
        )
    
    def _handle_association_rejected(self, event):
        """Handle association rejected event (pynetdicom's own rejects —
        max-associations, protocol version, etc.).
        
        Our AE-validation rejection is handled in _handle_association_requested
        (EVT_REJECTED is not triggered on that path, so there is no double
        logging). The ACSE result/source/reason is captured from the
        A-ASSOCIATE-RJ primitive (F23).
        """
        calling_ae = event.assoc.requestor.ae_title
        remote_ip = event.assoc.requestor.address
        description = self._describe_acse_rejection(event.assoc)
        if description:
            logger.warning(
                f"Association rejected from {calling_ae} ({remote_ip}): {description}"
            )
            self._log_transaction(
                'ASSOCIATION',
                'REJECTED',
                event,
                error_message=description,
            )
        else:
            logger.warning(f"Association rejected from {calling_ae} ({remote_ip})")
            self._log_transaction(
                'ASSOCIATION',
                'REJECTED',
                event
            )
    
    # F22: pynetdicom never logs per-context negotiation results; these maps
    # translate the raw result codes into the standard's vocabulary
    # (PS3.8 §9.3.3.2 / §9.3.4).
    _CTX_RESULT_NAMES = {
        0x00: 'accepted',
        0x01: 'user-rejection',
        0x02: 'no-reason',
        0x03: 'abstract-syntax-not-supported',
        0x04: 'transfer-syntaxes-not-supported',
    }
    _ACSE_SOURCE_NAMES = {
        0x01: 'service-user',
        0x02: 'service-provider-acse',
        0x03: 'service-provider-presentation',
    }
    _ACSE_DIAGNOSTIC_NAMES = {
        (0x01, 0x01): 'no-reason-given',
        (0x01, 0x02): 'application-context-name-not-supported',
        (0x01, 0x03): 'calling-ae-title-not-recognised',
        (0x01, 0x07): 'called-ae-title-not-recognised',
        (0x02, 0x01): 'no-reason-given',
        (0x02, 0x02): 'protocol-version-not-supported',
        (0x03, 0x01): 'temporary-congestion',
        (0x03, 0x02): 'local-limit-exceeded',
    }
    
    def _describe_acse_rejection(self, assoc):
        """F23: human-readable result/source/reason from the A-ASSOCIATE-RJ
        primitive, or None if unavailable."""
        try:
            primitive = getattr(getattr(assoc, 'acceptor', None), 'primitive', None)
            if primitive is None:
                return None
            result = getattr(primitive, 'result', None)
            source = getattr(primitive, 'result_source', None)
            diagnostic = getattr(primitive, 'diagnostic', None)
            if result is None or source is None:
                return None
            reason = self._ACSE_DIAGNOSTIC_NAMES.get(
                (source, diagnostic),
                hex(diagnostic) if diagnostic is not None else 'unspecified',
            )
            source_name = self._ACSE_SOURCE_NAMES.get(source, hex(source))
            return (
                f"A-ASSOCIATE-RJ result={hex(result)} source={source_name} "
                f"reason={reason}"
            )
        except Exception:
            return None
    
    def _log_association_contexts(self, assoc):
        """F22: one INFO summary of the negotiated presentation contexts.
        
        Without this, "which SOP classes / transfer syntaxes did this peer
        actually get" is invisible at every log level — pynetdicom only keeps
        them on the association object. Also covers contexts that were
        rejected *within* an otherwise accepted association.
        """
        try:
            accepted = list(getattr(assoc, 'accepted_contexts', None) or [])
            rejected = list(getattr(assoc, 'rejected_contexts', None) or [])
            if not accepted and not rejected:
                return
            lines = [
                f"  presentation contexts negotiated with "
                f"{assoc.requestor.ae_title} ({assoc.requestor.address}):"
            ]
            for cx in accepted:
                ts = cx.transfer_syntax[0] if cx.transfer_syntax else '?'
                name = getattr(cx.abstract_syntax, 'name', None) or '?'
                lines.append(
                    f"    [accepted] {str(cx.abstract_syntax)} ({name}) -> {ts}"
                )
            for cx in rejected:
                name = self._CTX_RESULT_NAMES.get(
                    cx.result, hex(cx.result) if cx.result is not None else '?')
                lines.append(f"    [rejected: {name}] {str(cx.abstract_syntax)}")
            logger.info('\n'.join(lines))
        except Exception:
            logger.debug(
                "Failed to log association context summary", exc_info=True
            )
    
    def _handle_association_released(self, event):
        """Handle association released event."""
        calling_ae = event.assoc.requestor.ae_title
        logger.debug(f"Association released from {calling_ae}")
        
        # Finalize any pending series for this AE Title
        # This ensures Task2 is triggered for the last series in the transfer
        from .handlers.c_store_handler import finalize_series_for_ae_title
        result = finalize_series_for_ae_title(calling_ae)
        
        if result.get('triggered_series'):
            # 'triggered' results carry series_uid; 'skipped_duplicate' /
            # 'error' results do not - log defensively (any result here is a
            # valid, already-handled outcome).
            info = result['triggered_series']
            series_ref = str(info.get('series_uid') or '')
            logger.info(
                f"Finalized series on association release: "
                f"{(series_ref[:8] + '...') if series_ref else '?'} "
                f"(trigger result: {info.get('status', 'unknown')})"
            )
    
    def _handle_association_aborted(self, event):
        """Handle association aborted event.

        Note: pynetdicom 3.0.4 does not expose the A-ABORT reason code to
        event handlers (the PDU is parsed and discarded), so the log line
        cannot say *why* the peer aborted — cross-check the peer's log and
        firewall/timeout configuration when an abort has no local cause.
        """
        calling_ae = event.assoc.requestor.ae_title
        remote_ip = event.assoc.requestor.address
        logger.warning(f"Association aborted from {calling_ae} ({remote_ip})")
        
        self._log_transaction(
            'ASSOCIATION',
            'ABORTED',
            event
        )
        
        self.service_status.total_errors += 1
        self.service_status.save()
        
        # Finalize any pending series for this AE Title (same as on release):
        # an abort (network blip, power loss mid-push) is exactly when the
        # last series would otherwise be silently dropped from the processing
        # chain, since the series-change trigger never fires for it.
        from .handlers.c_store_handler import finalize_series_for_ae_title
        result = finalize_series_for_ae_title(calling_ae)
        
        if result.get('triggered_series'):
            info = result['triggered_series']
            series_ref = str(info.get('series_uid') or '')
            logger.info(
                f"Finalized series on association abort: "
                f"{(series_ref[:8] + '...') if series_ref else '?'} "
                f"(trigger result: {info.get('status', 'unknown')})"
            )
    
    def _handle_c_echo(self, event):
        """
        Handle C-ECHO request (verification).
        C-ECHO is always allowed regardless of AE validation settings,
        as it's used for connectivity testing.
        """
        calling_ae = event.assoc.requestor.ae_title
        remote_ip = event.assoc.requestor.address
        
        logger.info(f"C-ECHO request from {calling_ae} ({remote_ip})")
        
        self._log_transaction(
            'C-ECHO',
            'SUCCESS',
            event
        )
        
        return 0x0000  # Success
    
    def _handle_c_store(self, event):
        """
        Handle C-STORE request (receive DICOM file).
        This is implemented in a separate file for better organization.
        """
        from .handlers.c_store_handler import handle_c_store
        return handle_c_store(self, event)
    
    def _handle_c_find(self, event):
        """
        Handle C-FIND request (query).
        This is implemented in a separate file for better organization.
        """
        from .handlers.c_find_handler import handle_c_find
        return handle_c_find(self, event)
    
    def _handle_c_move(self, event):
        """
        Handle C-MOVE request (retrieve).
        This is implemented in a separate file for better organization.
        """
        from .handlers.c_move_handler import handle_c_move
        return handle_c_move(self, event)
    
    def _handle_c_get(self, event):
        """
        Handle C-GET request (retrieve).
        This is implemented in a separate file for better organization.
        """
        from .handlers.c_get_handler import handle_c_get
        return handle_c_get(self, event)

    @property
    def is_running(self):
        """
        Check if the service is currently running.
        """
        return self._is_running


# Global service instance
_service_instance = None


def get_service_instance():
    """
    Get or create the global DICOM SCP service instance.
    """
    global _service_instance
    if _service_instance is None:
        _service_instance = DicomSCPService()
    return _service_instance
