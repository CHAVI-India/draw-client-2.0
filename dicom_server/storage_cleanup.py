"""
Storage cleanup utilities for DICOM server.
Handles automatic deletion of old files when storage limits are reached.
"""

import os
import logging
from datetime import datetime, timedelta
from django.utils import timezone
from pathlib import Path

from dicom_handler.utils.log_masking import mask_sensitive_data

logger = logging.getLogger(__name__)


def cleanup_old_files(storage_path, retention_days, target_free_gb=10):
    """
    Clean up old files from storage to free up space.
    
    Args:
        storage_path: Root path of DICOM storage
        retention_days: Minimum age in days before files can be deleted
        target_free_gb: Target amount of space to free up in GB
        
    Returns:
        dict: Cleanup statistics (files_deleted, space_freed_gb, errors)
    """
    stats = {
        'files_deleted': 0,
        'space_freed_bytes': 0,
        'space_freed_gb': 0,
        'errors': 0,
        'deleted_files': []
    }
    
    if not os.path.exists(storage_path):
        logger.warning(f"Storage path does not exist: {mask_sensitive_data(storage_path, 'file_path')}")
        return stats
    
    # Calculate cutoff date
    cutoff_date = timezone.now() - timedelta(days=retention_days)
    cutoff_timestamp = cutoff_date.timestamp()
    
    logger.info(f"Starting storage cleanup: retention={retention_days} days, target={target_free_gb}GB")
    
    # Collect all DICOM files with their modification times
    file_list = []
    for root, dirs, files in os.walk(storage_path):
        for filename in files:
            if filename.endswith('.dcm'):
                filepath = os.path.join(root, filename)
                try:
                    file_stat = os.stat(filepath)
                    file_list.append({
                        'path': filepath,
                        'mtime': file_stat.st_mtime,
                        'size': file_stat.st_size
                    })
                except Exception as e:
                    logger.error(f"Error accessing file {mask_sensitive_data(filepath, 'file_path')}: {str(e)}")
                    stats['errors'] += 1
    
    # Sort by modification time (oldest first)
    file_list.sort(key=lambda x: x['mtime'])
    
    # Delete old files until we reach target or run out of old files
    target_bytes = target_free_gb * (1024**3)
    
    for file_info in file_list:
        # Stop if we've freed enough space
        if stats['space_freed_bytes'] >= target_bytes:
            break
        
        # Only delete files older than retention period
        if file_info['mtime'] < cutoff_timestamp:
            try:
                os.remove(file_info['path'])
                stats['files_deleted'] += 1
                stats['space_freed_bytes'] += file_info['size']
                stats['deleted_files'].append(file_info['path'])
                
                logger.debug(f"Deleted old file: {mask_sensitive_data(file_info['path'], 'file_path')}")
                
            except Exception as e:
                logger.error(f"Error deleting file {mask_sensitive_data(file_info['path'], 'file_path')}: {str(e)}")
                stats['errors'] += 1
    
    # Clean up empty directories
    _cleanup_empty_directories(storage_path)
    
    # Calculate GB freed
    stats['space_freed_gb'] = round(stats['space_freed_bytes'] / (1024**3), 2)
    
    logger.info(f"Cleanup complete: deleted {stats['files_deleted']} files, "
                f"freed {stats['space_freed_gb']}GB, {stats['errors']} errors")
    
    return stats


def _cleanup_empty_directories(storage_path):
    """
    Remove empty directories from storage path.
    
    Args:
        storage_path: Root path to clean up
    """
    for root, dirs, files in os.walk(storage_path, topdown=False):
        for dirname in dirs:
            dirpath = os.path.join(root, dirname)
            try:
                # Only remove if directory is empty
                if not os.listdir(dirpath):
                    os.rmdir(dirpath)
                    logger.debug(f"Removed empty directory: {mask_sensitive_data(dirpath, 'file_path')}")
            except Exception as e:
                logger.debug(f"Could not remove directory {mask_sensitive_data(dirpath, 'file_path')}: {str(e)}")


def get_storage_usage(storage_path):
    """
    Calculate current storage usage.
    
    Args:
        storage_path: Root path of DICOM storage
        
    Returns:
        dict: Storage statistics (total_files, total_bytes, total_gb)
    """
    stats = {
        'total_files': 0,
        'total_bytes': 0,
        'total_gb': 0
    }
    
    if not os.path.exists(storage_path):
        return stats
    
    for root, dirs, files in os.walk(storage_path):
        for filename in files:
            if filename.endswith('.dcm'):
                filepath = os.path.join(root, filename)
                try:
                    stats['total_files'] += 1
                    stats['total_bytes'] += os.path.getsize(filepath)
                except Exception as e:
                    logger.error(f"Error accessing file {mask_sensitive_data(filepath, 'file_path')}: {str(e)}")
    
    stats['total_gb'] = round(stats['total_bytes'] / (1024**3), 2)
    
    return stats


def purge_paths_from_storage(paths, root):
    """
    Remove specific file paths from storage (DB-driven retention cleanup).

    Called by ``tasks.cleanup_expired_studies`` *after* a study's database
    rows have been deleted, so the paths here always come from the DB
    (DICOMInstance.instance_path, RTStructureFileImport deidentified/reidentified
    paths) rather than from a filesystem walk.

    Security: only paths that resolve inside ``root`` are ever deleted
    (guards against path traversal / stray values in the DB).
    Missing files are tolerated (they may have been moved or deleted already).

    Args:
        paths: iterable of absolute file paths to delete
        root: storage root (SystemConfiguration.folder_configuration)

    Returns:
        dict: {files_deleted, bytes_freed, missing, rejected, errors}
    """
    stats = {
        'files_deleted': 0,
        'bytes_freed': 0,
        'missing': 0,
        'rejected': 0,
        'errors': 0
    }

    if not root or not os.path.exists(root):
        logger.warning(f"purge_paths_from_storage: storage root not found: {mask_sensitive_data(root, 'file_path')}")
        return stats

    root_real = os.path.realpath(root)

    for path in paths:
        if not path:
            continue
        real = os.path.realpath(path)
        # Only delete files that live inside the storage root, never the root itself.
        if real == root_real or os.path.commonpath([real, root_real]) != root_real:
            stats['rejected'] += 1
            logger.warning(f"Refusing to delete path outside storage root: {mask_sensitive_data(path, 'file_path')}")
            continue
        try:
            size = os.path.getsize(real)
            os.remove(real)
            stats['files_deleted'] += 1
            stats['bytes_freed'] += size
            logger.debug(f"Deleted stale file: {mask_sensitive_data(real, 'file_path')}")
        except FileNotFoundError:
            stats['missing'] += 1
        except Exception as e:
            stats['errors'] += 1
            logger.error(f"Error deleting file {mask_sensitive_data(real, 'file_path')}: {str(e)}")

    # Prune directories left empty by the deletions above.
    _cleanup_empty_directories(root_real)

    logger.info(
        f"purge_paths_from_storage: deleted {stats['files_deleted']} files, "
        f"missing {stats['missing']}, rejected {stats['rejected']}, errors {stats['errors']}"
    )
    return stats
