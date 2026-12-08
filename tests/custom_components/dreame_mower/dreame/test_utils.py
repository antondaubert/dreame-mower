"""Tests for utils module."""

import os
import tempfile
from unittest.mock import Mock, patch
import pytest

from custom_components.dreame_mower.dreame.utils import download_file, move_legacy_cloud_files


@patch('custom_components.dreame_mower.dreame.utils.requests.get')
def test_download_file_binary_success(mock_get):
    """Test successful binary file download."""
    # Setup mock response
    mock_response = Mock()
    mock_response.content = b"binary_data_content"
    mock_response.raise_for_status = Mock()
    mock_get.return_value = mock_response
    
    # Mock URL getter
    def get_url(path):
        return f"https://example.com/{path}"
    
    with tempfile.TemporaryDirectory() as tmpdir:
        result = download_file(
            file_path="path/to/file.bin",
            get_download_url=get_url,
            hass_config_dir=tmpdir,
            timeout=30
        )
        
        # Verify result
        assert result is not None
        assert result["path"] == "path/to/file.bin"
        expected_path = os.path.join(os.path.realpath(tmpdir), "dreame_mower", "cloud_files","path/to/file.bin")
        assert result["local_path"] == expected_path
        assert result["size_bytes"] == 19
        
        # Verify file exists and has correct content
        assert os.path.exists(result["local_path"])
        with open(result["local_path"], "rb") as f:
            assert f.read() == b"binary_data_content"


@patch('custom_components.dreame_mower.dreame.utils.requests.get')
def test_download_file_text_success(mock_get):
    """Test successful text file download (saved as binary)."""
    # Setup mock response
    mock_response = Mock()
    mock_response.content = b"text content"
    mock_response.text = "text content"
    mock_response.raise_for_status = Mock()
    mock_get.return_value = mock_response
    
    # Mock URL getter
    def get_url(path):
        return f"https://example.com/{path}"
    
    with tempfile.TemporaryDirectory() as tmpdir:
        result = download_file(
            file_path="path/to/file.txt",
            get_download_url=get_url,
            hass_config_dir=tmpdir,
            timeout=30
        )
        
        # Verify result
        assert result is not None
        assert result["path"] == "path/to/file.txt"
        expected_path = os.path.join(os.path.realpath(tmpdir), "dreame_mower", "cloud_files","path/to/file.txt")
        assert result["local_path"] == expected_path
        assert result["size_bytes"] == 12
        
        # Verify file exists and has correct content (can be read as text)
        assert os.path.exists(result["local_path"])
        with open(result["local_path"], "r", encoding="utf-8") as f:
            assert f.read() == "text content"


def test_download_file_empty_path():
    """Test download with empty file path."""
    def get_url(path):
        return f"https://example.com/{path}"
    
    result = download_file(
        file_path="",
        get_download_url=get_url,
        hass_config_dir="/tmp",
        timeout=30
    )
    
    assert result is None


def test_download_file_no_url():
    """Test download when URL getter returns None."""
    def get_url(path):
        return None
    
    result = download_file(
        file_path="path/to/file.bin",
        get_download_url=get_url,
        hass_config_dir="/tmp",
        timeout=30
    )
    
    assert result is None


@patch('custom_components.dreame_mower.dreame.utils.requests.get')
def test_download_file_request_failure(mock_get):
    """Test download when HTTP request fails."""
    import requests
    mock_get.side_effect = requests.exceptions.RequestException("Network error")
    
    def get_url(path):
        return f"https://example.com/{path}"
    
    result = download_file(
        file_path="path/to/file.bin",
        get_download_url=get_url,
        hass_config_dir="/tmp",
        timeout=30
    )
    
    assert result is None


@patch('custom_components.dreame_mower.dreame.utils.requests.get')
def test_download_file_mirrors_directory_structure(mock_get):
    """Test that download mirrors the cloud directory structure."""
    # Setup mock response
    mock_response = Mock()
    mock_response.content = b"data"
    mock_response.raise_for_status = Mock()
    mock_get.return_value = mock_response
    
    def get_url(path):
        return f"https://example.com/{path}"
    
    # Test with complex nested path
    file_path = "ali_dreame/2025/10/11/user123/device456/file.tbz2"
    
    with tempfile.TemporaryDirectory() as tmpdir:
        result = download_file(
            file_path=file_path,
            get_download_url=get_url,
            hass_config_dir=tmpdir,
            timeout=30
        )
        
        # Verify the full path mirrors the cloud structure under dreame_mower/cloud_files
        expected_path = os.path.join(os.path.realpath(tmpdir), "dreame_mower", "cloud_files",file_path)
        assert result["local_path"] == expected_path
        assert os.path.exists(expected_path)
        
        # Verify all parent directories were created
        assert os.path.isdir(os.path.dirname(expected_path))


@patch('custom_components.dreame_mower.dreame.utils.requests.get')
def test_download_file_custom_timeout(mock_get):
    """Test that custom timeout is passed to requests.get."""
    mock_response = Mock()
    mock_response.content = b"data"
    mock_response.raise_for_status = Mock()
    mock_get.return_value = mock_response
    
    def get_url(path):
        return f"https://example.com/{path}"
    
    with tempfile.TemporaryDirectory() as tmpdir:
        download_file(
            file_path="file.bin",
            get_download_url=get_url,
            hass_config_dir=tmpdir,
            timeout=99
        )
        
        # Verify timeout was passed to requests.get
        mock_get.assert_called_once()
        assert mock_get.call_args[1]['timeout'] == 99


@patch('custom_components.dreame_mower.dreame.utils.requests.get')
def test_download_file_keeps_nothing_below_www(mock_get, tmp_path):
    """Home Assistant serves everything below www to anyone who asks."""
    mock_get.return_value = Mock(content=b"secret", raise_for_status=Mock())

    result = download_file(
        file_path="ali_dreame/2025/10/11/user/logs.pack.tbz2",
        get_download_url=lambda path: f"https://example.com/{path}",
        hass_config_dir=str(tmp_path),
    )

    assert result is not None
    assert not (tmp_path / "www").exists()


@patch('custom_components.dreame_mower.dreame.utils.requests.get')
def test_download_file_refuses_a_path_that_leads_out_of_its_folder(mock_get, tmp_path):
    get_url = Mock(return_value="https://example.com/file")

    result = download_file(
        file_path="../../www/evil.js",
        get_download_url=get_url,
        hass_config_dir=str(tmp_path),
    )

    assert result is None
    get_url.assert_not_called()
    mock_get.assert_not_called()
    assert not (tmp_path / "www").exists()


def test_move_legacy_cloud_files_moves_everything_and_drops_the_empty_folders(tmp_path):
    legacy = tmp_path / "www" / "dreame"
    (legacy / "ali_dreame" / "2026" / "01").mkdir(parents=True)
    (legacy / "ali_dreame" / "2026" / "01" / "task.json").write_text("{}")
    (legacy / "ali_dreame" / "logs.pack.tbz2").write_bytes(b"pack")
    (tmp_path / "www" / "own.js").write_text("kept")

    assert move_legacy_cloud_files(str(tmp_path)) == 2

    root = tmp_path / "dreame_mower" / "cloud_files"
    assert (root / "ali_dreame" / "2026" / "01" / "task.json").read_text() == "{}"
    assert (root / "ali_dreame" / "logs.pack.tbz2").read_bytes() == b"pack"
    assert not legacy.exists()
    # What else lies in www is not ours to touch.
    assert (tmp_path / "www" / "own.js").read_text() == "kept"


def test_move_legacy_cloud_files_replaces_an_older_copy_already_moved(tmp_path):
    """A move cut short before leaves a file in both places: the one from www goes too."""
    (tmp_path / "www" / "dreame").mkdir(parents=True)
    (tmp_path / "www" / "dreame" / "task.json").write_text("from www")
    (tmp_path / "dreame_mower" / "cloud_files").mkdir(parents=True)
    (tmp_path / "dreame_mower" / "cloud_files" / "task.json").write_text("moved")

    assert move_legacy_cloud_files(str(tmp_path)) == 1

    assert (tmp_path / "dreame_mower" / "cloud_files" / "task.json").read_text() == "from www"
    assert not (tmp_path / "www" / "dreame").exists()


def test_move_legacy_cloud_files_without_a_legacy_folder(tmp_path):
    assert move_legacy_cloud_files(str(tmp_path)) == 0
    assert not (tmp_path / "dreame_mower").exists()


def test_move_legacy_cloud_files_from_entries_set_up_side_by_side(tmp_path, caplog):
    """Each entry moves the files at setup; together they move each one once, without warnings."""
    from concurrent.futures import ThreadPoolExecutor

    legacy = tmp_path / "www" / "dreame" / "ali_dreame"
    legacy.mkdir(parents=True)
    for index in range(300):
        (legacy / f"{index}.json").write_text(str(index))

    with ThreadPoolExecutor(max_workers=4) as pool:
        moved = list(pool.map(lambda _: move_legacy_cloud_files(str(tmp_path)), range(4)))

    assert sum(moved) == 300
    assert len(list((tmp_path / "dreame_mower" / "cloud_files" / "ali_dreame").iterdir())) == 300
    assert not (tmp_path / "www" / "dreame").exists()
    assert not [record for record in caplog.records if record.levelname == "WARNING"]
