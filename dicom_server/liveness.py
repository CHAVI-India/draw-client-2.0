"""
On-demand DICOM liveness tests.

Two primitives, both executed by the DICOM service poller *inside the SCP
container* (never by the web/UI thread, and never on a schedule — they only
run when a job row is explicitly created):

* ``run_cstore_self_test`` — SCU-side C-STORE of a tiny synthetic object to
  the local SCP listener (``127.0.0.1:cfg.port``). This is the only check
  that actually proves the service *stores* a study, not merely that the
  process is alive (which is what the heartbeat proves).

Remote-node C-ECHO is deliberately NOT here: it already has its own on-demand
job-row path (``DicomConnectionTest`` + the QR service), which the poller
executes — keeping a single source of truth for the outbound association.

The synthetic study uses a fixed, reserved-style StudyInstanceUID so the
export pipeline (Chain A task1) can skip it exactly, and so a stale test
object can be located for cleanup.
"""
import logging
import os
import time

from pydicom.dataset import Dataset
from pydicom.uid import (
    CTImageStorage,
    ExplicitVRLittleEndian,
    generate_uid,
)

logger = logging.getLogger(__name__)

# Reserved-style numeric prefix + fixed study UID used for liveness test
# objects. A real modality will never mint this exact UID, so task1 can skip
# it by exact match and cleanup can locate it deterministically.
LIVENESS_TEST_UID_PREFIX = "1.2.826.0.1.3999999999"
LIVENESS_TEST_STUDY_UID = f"{LIVENESS_TEST_UID_PREFIX}.7001"
LIVENESS_TEST_STUDY_DESCRIPTION = "SYSTEM LIVENESS TEST"

# Default SCU AE title for the local self-test (kept short, <=16 chars).
# The SCP exempts this exact AE from calling-AE allow-list validation, but
# ONLY for loopback source addresses (DicomSCPService._is_local_liveness_peer)
# — a remote peer claiming the title is still rejected when
# require_calling_ae_validation is on.
DEFAULT_SELFTEST_CALLING_AE = "DRAW_LIVENESS"


def build_liveness_test_object(sop_class_uid=CTImageStorage):
    """Build a minimal, valid in-memory DICOM object for a C-STORE test.

    Explicit VR Little Endian, single-pixel CT. The StudyInstanceUID is the
    fixed ``LIVENESS_TEST_STUDY_UID`` so downstream code can recognise it.
    """
    sop_uid = generate_uid()
    series_uid = generate_uid()

    file_meta = Dataset()
    file_meta.MediaStorageSOPClassUID = sop_class_uid
    file_meta.MediaStorageSOPInstanceUID = sop_uid
    file_meta.TransferSyntaxUID = ExplicitVRLittleEndian
    file_meta.ImplementationClassUID = generate_uid()

    ds = Dataset()
    ds.file_meta = file_meta
    ds.is_little_endian = True
    ds.is_implicit_VR = False

    # Required / expected attributes for a CT object.
    ds.SOPClassUID = sop_class_uid
    ds.SOPInstanceUID = sop_uid
    ds.StudyInstanceUID = LIVENESS_TEST_STUDY_UID
    ds.SeriesInstanceUID = series_uid
    ds.StudyID = "LIVENESS"
    ds.StudyDescription = LIVENESS_TEST_STUDY_DESCRIPTION
    ds.SeriesNumber = 1
    ds.InstanceNumber = 1
    ds.PatientName = "SYSTEM^LIVENESS"
    ds.PatientID = "LIVENESS"
    ds.PatientBirthDate = "19000101"
    ds.PatientSex = "O"
    ds.Modality = "CT"

    now = time.strftime("%Y%m%d%H%M%S")
    ds.ContentDate = now[:8]
    ds.ContentTime = now[8:]

    # Image (pixel) module — single 1x1 16-bit sample.
    ds.SamplesPerPixel = 1
    ds.PhotometricInterpretation = "MONOCHROME2"
    ds.Rows = 1
    ds.Columns = 1
    ds.BitsAllocated = 16
    ds.BitsStored = 16
    ds.HighBit = 15
    ds.PixelRepresentation = 0
    ds.SliceThickness = 1.0
    ds.PixelData = b"\x00\x00"

    return ds


def cleanup_selftest_artifact(folder, storage_structure="series"):
    """Best-effort removal of the synthetic liveness study from the datastore.

    The self-test C-STORE lands in the real datastore via the normal
    C-STORE handler. This removes it so the datastore stays clean. It is
    purely tidiness: even if it misses (non-default storage structure, file
    busy), the export pipeline is protected because ``task1`` skips the
    reserved :data:`LIVENESS_TEST_STUDY_UID`.

    Returns True if a directory was removed, False otherwise.
    """
    import shutil

    if not folder:
        return False
    try:
        # Default (and common) 'series' structure: <folder>/<StudyUID>/<SeriesUID>/<sop>
        if storage_structure in ("series", "study"):
            study_dir = os.path.join(folder, LIVENESS_TEST_STUDY_UID)
            if os.path.isdir(study_dir):
                shutil.rmtree(study_dir, ignore_errors=True)
                return True
        return False
    except Exception:  # noqa: BLE001
        logger.warning(
            "Could not clean up liveness test artifact under %s (%s); "
            "task1 skip remains the safety net", folder, storage_structure,
            exc_info=True,
        )
        return False


def run_cstore_self_test(host, port, called_ae, *, calling_ae=None, timeout=None):
    """C-STORE the synthetic liveness object to a local/remote SCP.

    Args:
        host: SCP address to connect to (``127.0.0.1`` for the in-container
            self-test).
        port: SCP port.
        called_ae: Called AE Title of the SCP (``DicomServerConfig.ae_title``).
        calling_ae: optional Calling AE Title (defaults to
            ``DEFAULT_SELFTEST_CALLING_AE``).
        timeout: association/DIMSE timeout in seconds.

    Returns:
        dict: ``{status: 'ok'|'fail', latency_ms, detail, error,
        sop_instance_uid}``.
    """
    from pynetdicom import AE

    timeout = timeout or 10
    ds = build_liveness_test_object()
    sop_uid = ds.SOPInstanceUID

    result = {
        "status": "fail",
        "latency_ms": None,
        "detail": None,
        "error": None,
        "sop_instance_uid": sop_uid,
    }

    try:
        ae = AE(ae_title=calling_ae or DEFAULT_SELFTEST_CALLING_AE)
        ae.add_requested_context(CTImageStorage, ExplicitVRLittleEndian)
        ae.network_timeout = timeout
        ae.acse_timeout = timeout
        ae.dimse_timeout = timeout

        started = time.monotonic()
        assoc = ae.associate(host, port, ae_title=called_ae)
        try:
            if not assoc.is_established:
                result["error"] = (
                    f"Association to {called_ae}@{host}:{port} was rejected "
                    "by the SCP (ACSE A-ASSOCIATE-RJ). Usual causes: "
                    "require_calling_ae_validation is on and this calling AE "
                    "is not an allowed/loopback self-test caller; no "
                    "mutually accepted presentation context (SOP class or "
                    "transfer syntax not supported); or the SCP's "
                    "max_associations limit was hit. Check the SCP log for "
                    "the matching 'Association rejected' line, which carries "
                    "the exact reason."
                )
                return result

            status = assoc.send_c_store(ds)
            if status is None:
                result["error"] = "No C-STORE response (timeout)"
                return result
            if status.Status == 0x0000:
                result["status"] = "ok"
                result["detail"] = (
                    f"C-STORE accepted (SOP {sop_uid}) to {called_ae}@{host}:{port}"
                )
            else:
                reason = getattr(status, "CommentOnReason", None)
                result["error"] = (
                    f"C-STORE rejected: status 0x{status.Status:04x}"
                    + (f" ({reason})" if reason else "")
                )
        finally:
            if assoc:
                try:
                    assoc.release()
                except Exception:  # noqa: BLE001
                    pass
        result["latency_ms"] = int((time.monotonic() - started) * 1000)
    except Exception as e:  # noqa: BLE001
        result["error"] = str(e)
        logger.error("liveness C-STORE self-test failed: %s", e, exc_info=True)

    return result
