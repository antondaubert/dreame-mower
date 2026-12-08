"""Utility functions for Dreame Mower Implementation.

This module provides common utility functions for file downloads and other
shared operations across the Dreame Mower integration.
"""

from __future__ import annotations

import logging
import os
from typing import Callable, Optional, Dict, Any

import shutil
import threading

import requests

from .const import CLOUD_FILE_DIR, LEGACY_CLOUD_FILE_DIR

_LOGGER = logging.getLogger(__name__)

_LEGACY_MOVE_LOCK = threading.Lock()


def cloud_file_path(hass_config_dir: str, file_path: str) -> str | None:
    """Where a file fetched from the cloud is kept, or None for a cloud path
    that would lead out of the folder kept for them."""
    root = os.path.realpath(os.path.join(hass_config_dir, *CLOUD_FILE_DIR))
    path = os.path.realpath(os.path.join(root, file_path))
    return path if path.startswith(root + os.sep) else None


def move_legacy_cloud_files(hass_config_dir: str) -> int:
    """Move the files earlier versions fetched from the cloud out of www.

    Everything below www is served to anyone who asks, and these files hold
    credentials and the layout of the garden. They keep their path within the
    new folder; the emptied folders are removed. Blocking. Returns how many
    files were moved.
    """
    # The entries of the integration are set up side by side, each calling this.
    with _LEGACY_MOVE_LOCK:
        return _move_legacy_cloud_files(hass_config_dir)


def _move_legacy_cloud_files(hass_config_dir: str) -> int:
    legacy_root = os.path.join(hass_config_dir, *LEGACY_CLOUD_FILE_DIR)
    if not os.path.isdir(legacy_root):
        return 0
    root = os.path.join(hass_config_dir, *CLOUD_FILE_DIR)
    moved = 0
    for directory, _subdirectories, files in os.walk(legacy_root, topdown=False):
        relative = os.path.relpath(directory, legacy_root)
        for name in files:
            target = os.path.normpath(os.path.join(root, relative, name))
            try:
                os.makedirs(os.path.dirname(target), exist_ok=True)
                shutil.move(os.path.join(directory, name), target)
                moved += 1
            except OSError as ex:
                _LOGGER.warning("Could not move %s out of www: %s", os.path.join(directory, name), ex)
        try:
            os.rmdir(directory)
        except OSError:
            pass  # Not empty: something could not be moved, or was put there since.
    if moved:
        _LOGGER.info("Moved %d files fetched from the cloud from %s to %s", moved, legacy_root, root)
    return moved


def download_file(
    file_path: str,
    get_download_url: Callable[[str], Optional[str]],
    hass_config_dir: str,
    timeout: int = 30,
) -> Optional[Dict[str, Any]]:
    """Download a file from cloud storage and save it to local filesystem.
    
    The file will be saved mirroring the directory structure from the given file_path.
    For example, if file_path is "ali_dreame/2025/10/11/user/device_file.tbz2",
    the file will be saved to
    "<hass_config_dir>/dreame_mower/cloud_files/ali_dreame/2025/10/11/user/device_file.tbz2".
    Nothing is saved below www, which Home Assistant serves without authentication.
    
    Files are always downloaded and saved in binary mode, which works for both binary
    files (e.g., .tbz2, .pack) and text files (e.g., .json, .txt).
    
    Args:
        file_path: Cloud file path (used as-is for directory structure)
        get_download_url: Function that takes file_path and returns a signed download URL
        hass_config_dir: The Home Assistant configuration directory
        timeout: HTTP request timeout in seconds (default: 30)
        
    Returns:
        Dictionary with download info on success:
        {
            "path": original cloud file path,
            "local_path": full local filesystem path,
            "size_bytes": file size in bytes
        }
        Returns None on failure.
    """
    if not file_path:
        _LOGGER.warning("No file path provided for download")
        return None

    # Construct the save path mirroring the cloud directory structure
    save_path = cloud_file_path(hass_config_dir, file_path)
    if save_path is None:
        _LOGGER.warning("Not downloading %s: the path leads out of the folder for cloud files", file_path)
        return None

    try:
        # Get the download URL from cloud service
        download_url = get_download_url(file_path)
        if not download_url:
            _LOGGER.warning("No download URL available for file: %s", file_path)
            return None

        _LOGGER.info("Downloading file from: %s", file_path)
        
        # Download the file
        resp = requests.get(download_url, timeout=timeout)
        resp.raise_for_status()

        # Create the directory structure if it doesn't exist
        os.makedirs(os.path.dirname(save_path), exist_ok=True)
        
        # Write the file content in binary mode (works for all file types)
        with open(save_path, "wb") as f:
            f.write(resp.content)

        file_size = len(resp.content)
        _LOGGER.info("File downloaded successfully to: %s (%d bytes)", save_path, file_size)
        
        return {
            "path": file_path,
            "local_path": save_path,
            "size_bytes": file_size
        }
        
    except requests.exceptions.RequestException as ex:
        _LOGGER.warning("Failed to download file %s: %s", file_path, ex)
        return None
    except OSError as ex:
        _LOGGER.error("Failed to save file %s: %s", file_path, ex)
        return None
    except Exception as ex:
        _LOGGER.error("Unexpected error downloading file %s: %s", file_path, ex)
        return None
