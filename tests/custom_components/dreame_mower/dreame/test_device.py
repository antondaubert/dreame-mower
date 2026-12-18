"""Basic tests for the DreameMowerDevice class."""

import asyncio
import base64
import hashlib
import io
import json
import logging
import threading
import pytest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch, PropertyMock

from custom_components.dreame_mower.dreame.device import DreameCommandError, DreameMowerDevice, MowingMode
from custom_components.dreame_mower.dreame.const import (
    TRANSPORT_DISCONNECT_GRACE_SECONDS,
    MowingDirectionMode,
    DeviceStatus,
    FirmwareInstallState,
    MowingPreferenceMode,
    ONLINE_OFFLINE_DEBOUNCE_POLLS,
)


def _run_online_polls(device, times):
    """Run async_update_online_status ``times`` times, returning the last result."""
    result = None
    for _ in range(times):
        result = asyncio.get_event_loop().run_until_complete(
            device.async_update_online_status()
        )
    return result


class MockCloudDevice:
    """Mock cloud device for testing."""
    
    def __init__(self):
        self._connected = False
        self._message_callback = None
        self._connected_callback = None
        self._disconnected_callback = None
        self.device_id = "test_device_123"  # Add device_id for execute_action method
        self.action_calls = []
        self.action_result = True
        self.event_history_result = []
        self.event_history_calls = []
        self.set_property_calls = []
        self.batch_device_datas_result = None
        self.check_device_version_result = None
        self.manual_firmware_update_result = {"code": 0, "success": True}
        self.manual_firmware_update_calls = 0
        # get_properties returns a value, or raises when set to an Exception.
        self.get_properties_result = None
    
    @property
    def connected(self) -> bool:
        """Mock connected property (read-only like the real implementation)."""
        return self._connected
    
    def connect(self, message_callback=None, connected_callback=None, disconnected_callback=None):
        self._message_callback = message_callback
        self._connected_callback = connected_callback
        self._disconnected_callback = disconnected_callback
        self._connected = True
        
        # Simulate connection callback
        if self._connected_callback:
            self._connected_callback()
        
        return True
    
    def disconnect(self):
        self._connected = False
        
        # Simulate disconnection callback
        if self._disconnected_callback:
            self._disconnected_callback()
    
    def get_device_info(self):
        """Mock device info from devices_list endpoint."""
        return {
            "battery": 90,
            "latestStatus": 13,  # Charging complete
            "ver": "1.5.0_test",
            "sn": "TEST123456",
            "mac": "AA:BB:CC:DD:EE:FF",
            "online": True
        }
    
    def simulate_message(self, message):
        """Helper method to simulate incoming messages for testing."""
        if self._message_callback:
            self._message_callback(message)
    
    def set_connected_state(self, connected: bool):
        """Helper method for tests to manually set connection state."""
        self._connected = connected

    def get_file_download_url(self, file_path: str) -> str | None:
        """Mock file download URL getter for testing."""
        # Return a mock URL for testing
        return f"https://mock.test.com/download/{file_path}"

    def action(self, siid: int, aiid: int, parameters=None, retry_count: int = 2):
        """Mock action call; return a boolean to indicate success."""
        if not self.connected:
            return False
        self.action_calls.append((siid, aiid, parameters, retry_count))
        if callable(self.action_result):
            return self.action_result(siid, aiid, parameters, retry_count)
        return self.action_result

    def get_event_history(self, siid: int, eiid: int, since: int, limit: int):
        """Mock cloud event history used by the work log."""
        self.event_history_calls.append((siid, eiid, since, limit))
        return self.event_history_result

    def get_batch_device_datas(self, props):
        """Mock batch device data getter used by vector map refresh."""
        return self.batch_device_datas_result

    def check_device_version(self):
        """Mock cloud OTA firmware-availability check."""
        return self.check_device_version_result

    def manual_firmware_update(self):
        """Mock cloud OTA request to push the available firmware."""
        self.manual_firmware_update_calls += 1
        if isinstance(self.manual_firmware_update_result, Exception):
            raise self.manual_firmware_update_result
        return self.manual_firmware_update_result

    def get_properties(self, parameters=None, retry_count: int = 1):
        """Mock get_properties used by the online heartbeat poll."""
        if isinstance(self.get_properties_result, Exception):
            raise self.get_properties_result
        return self.get_properties_result

    def execute_action(self, action) -> bool:
        """Mock execute_action method that uses action internally."""
        if not self.connected:
            return False
        return self.action(action.siid, action.aiid)

    def set_property(self, siid: int, piid: int, value=None, retry_count: int = 2):
        """Mock property write used by zone selection tests."""
        if not self.connected:
            return False
        self.set_property_calls.append((siid, piid, value, retry_count))
        return True


@pytest.fixture
def device(tmp_path):
    """Create a basic device instance for testing."""
    with patch('custom_components.dreame_mower.dreame.device.DreameMowerCloudDevice') as mock_cloud_device_class:
        with patch('custom_components.dreame_mower.dreame.utils.requests') as mock_requests:
            with patch('custom_components.dreame_mower.dreame.utils.os.makedirs') as mock_makedirs:
                with patch('builtins.open', create=True) as mock_open:
                    # Setup requests mock
                    mock_response = Mock()
                    mock_response.text = '{"mock": "data"}'
                    mock_response.content = b'{"mock": "data"}'
                    mock_response.ok = True
                    mock_response.raise_for_status.return_value = None
                    mock_requests.get.return_value = mock_response
                    
                    # Setup file operations mocks
                    mock_makedirs.return_value = None
                    mock_file = Mock()
                    mock_open.return_value.__enter__.return_value = mock_file
                    
                    mock_cloud_device = MockCloudDevice()
                    mock_cloud_device_class.return_value = mock_cloud_device
                    
                    device = DreameMowerDevice(
                        device_id="test_device_123",
                        username="test_user",
                        password="test_password",
                        account_type="dreame",
                        country="DE",
                        hass_config_dir=str(tmp_path)
                    )
                    
                    # Ensure the mock is properly attached
                    device._cloud_device = mock_cloud_device
                    
                    return device


def test_device_initialization(device):
    """Test basic device initialization."""
    assert device.device_id == "test_device_123"
    assert device.username == "test_user"
    assert device.connected is False
    assert device.firmware == "Unknown"
    assert isinstance(device.last_update, datetime)


def test_device_properties(device):
    """Test device property access."""
    # Test initial state
    assert not device.connected
    assert device.firmware == "Unknown"
    
    # Test property updates
    device._firmware = "1.2.3"
    
    # Test connected property after mocking connection
    device._cloud_device.set_connected_state(True)
    assert device.connected is True
    
    assert device.firmware == "1.2.3"


def test_register_property_callback(device):
    """Test property callback registration."""
    callback_called = []
    
    def test_callback(prop_name, value):
        callback_called.append((prop_name, value))
    
    device.register_property_callback(test_callback)
    device._notify_property_change("test_prop", "test_value")
    
    assert len(callback_called) == 1
    assert callback_called[0] == ("test_prop", "test_value")


def test_unregister_property_callback(device):
    """An unregistered callback stops receiving property changes."""
    callback_called = []

    def test_callback(prop_name, value):
        callback_called.append((prop_name, value))

    device.register_property_callback(test_callback)
    device.unregister_property_callback(test_callback)
    device._notify_property_change("test_prop", "test_value")

    assert callback_called == []

    # Unregistering a callback that was never registered is a no-op
    device.unregister_property_callback(test_callback)


@pytest.mark.asyncio
async def test_connect(device):
    """Test device connection."""
    # Manually set connected state for mock
    device._cloud_device.set_connected_state(True)
    
    result = await device.connect()
    
    assert result is True
    assert device.connected is True


@pytest.mark.asyncio
async def test_disconnect(device):
    """Test device disconnection."""
    # First connect
    device._cloud_device.set_connected_state(True)
    await device.connect()
    assert device.connected is True
    
    # Then disconnect
    await device.disconnect()
    # Note: disconnect doesn't change mock connected state in current implementation
    # This tests the disconnect method runs without errors


@pytest.mark.asyncio
async def test_start_mowing_when_connected(device):
    """Test public start mowing when device is connected."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    
    result = await device.start_mowing()
    assert result is True


@pytest.mark.asyncio
async def test_start_mowing_when_disconnected(device):
    """Test public start mowing when device is disconnected."""
    result = await device.start_mowing()
    assert result is False


@pytest.mark.asyncio
async def test_start_mowing_delegates_to_selected_mode(device):
    """Public start_mowing should dispatch through the mode-based API."""
    device._cloud_device.set_connected_state(True)
    await device.connect()

    result = await device.start_mowing(MowingMode.ZONE, zone_ids=[1])

    assert result is True
    _, _, parameters, _ = device._cloud_device.action_calls[0]
    assert parameters == [{"m": "a", "p": 0, "o": 102, "d": {"region": [1]}}]


@pytest.mark.asyncio
async def test_start_mowing_all_area_logs_warning_when_falling_back_to_generic(device, caplog):
    """All-area without a map should warn before using the generic start action."""
    device._cloud_device.set_connected_state(True)
    await device.connect()

    with caplog.at_level(logging.WARNING):
        result = await device.start_mowing_all_area()

    assert result is True
    assert "fell back to the generic START_MOWING action" in caplog.text
    assert device._cloud_device.action_calls[0][2] == [{"m": "g", "t": "MAPL"}]
    siid, aiid, parameters, retry_count = device._cloud_device.action_calls[-1]
    assert (siid, aiid) == (5, 1)
    assert parameters is None


@pytest.mark.asyncio
async def test_start_mowing_all_area_uses_current_map_id_when_known(device, caplog):
    """All-area starts should prefer the known current map before any generic fallback."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    device._current_map_id = 2
    device._vector_map = SimpleNamespace(
        available_maps=[
            SimpleNamespace(map_id=1, map_index=0, name="Front", total_area=25.0),
            SimpleNamespace(map_id=2, map_index=1, name="Back", total_area=30.5),
        ]
    )

    with caplog.at_level(logging.WARNING):
        result = await device.start_mowing_all_area()

    assert result is True
    assert "fell back to the generic START_MOWING action" not in caplog.text
    siid, aiid, parameters, retry_count = device._cloud_device.action_calls[0]
    assert (siid, aiid) == (2, 50)
    assert parameters == [{"m": "a", "p": 0, "o": 100, "d": {"region_id": [2], "area_id": []}}]


@pytest.mark.asyncio
async def test_start_mowing_all_area_refreshes_current_map_before_generic_fallback(device, caplog):
    """All-area starts should try MAPL refresh before falling back to the generic action."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    device._vector_map = SimpleNamespace(
        current_map_id=None,
        available_maps=[
            SimpleNamespace(map_id=1, map_index=0, name="Front", total_area=25.0),
            SimpleNamespace(map_id=2, map_index=1, name="Back", total_area=30.5),
        ]
    )
    device._cloud_device.action_result = {
        "siid": 2,
        "aiid": 50,
        "code": 0,
        "out": [{"d": [[0, 0, 1, 1, 0], [1, 1, 1, 1, 0]], "m": "r", "q": 4778, "r": 0}],
    }

    with caplog.at_level(logging.WARNING):
        result = await device.start_mowing_all_area()

    assert result is True
    assert "fell back to the generic START_MOWING action" not in caplog.text
    assert len(device._cloud_device.action_calls) == 2
    assert device._cloud_device.action_calls[0][2] == [{"m": "g", "t": "MAPL"}]
    assert device._cloud_device.action_calls[1][2] == [
        {"m": "a", "p": 0, "o": 100, "d": {"region_id": [2], "area_id": []}}
    ]


@pytest.mark.asyncio
async def test_pause_when_connected(device):
    """Test pause when device is connected."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    
    result = await device.pause()
    assert result is True


@pytest.mark.asyncio
async def test_pause_when_disconnected(device):
    """Test pause when device is disconnected."""
    result = await device.pause()
    assert result is False


@pytest.mark.asyncio
async def test_resume_when_connected_notifies_activity_mowing(device):
    """resume() should succeed and notify that the mower is mowing."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    property_changes = []
    device.register_property_callback(lambda name, value: property_changes.append((name, value)))

    result = await device.resume()

    assert result is True
    assert ("activity", "mowing") in property_changes


@pytest.mark.asyncio
async def test_resume_when_disconnected_returns_false(device):
    """Resume should fail gracefully when disconnected."""
    result = await device.resume()
    assert result is False


@pytest.mark.asyncio
async def test_start_mowing_zones_uses_zone_action_payload(device):
    """Zone mowing should use the zone action payload."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    device._status_code = DeviceStatus.CHARGING

    result = await device.start_mowing_zones([1])

    assert result is True
    assert len(device._cloud_device.action_calls) == 1
    assert len(device._cloud_device.set_property_calls) == 0

    siid, aiid, parameters, retry_count = device._cloud_device.action_calls[0]
    assert (siid, aiid) == (2, 50)
    assert parameters == [{"m": "a", "p": 0, "o": 102, "d": {"region": [1]}}]


@pytest.mark.asyncio
async def test_start_mowing_zones_does_not_reuse_elapsed_time(device):
    """Zone mowing should not add elapsed time to the action payload."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    device._status_code = DeviceStatus.MOWING
    device._scheduling_handler.handle_property_update(
        2,
        50,
        {"t": "TASK", "d": {"exe": True, "o": 6, "status": True, "time": 13197}},
        lambda *_: None,
    )

    result = await device.start_mowing_zones([1, 3])

    assert result is True
    assert len(device._cloud_device.action_calls) == 1
    assert len(device._cloud_device.set_property_calls) == 0

    _, _, parameters, _ = device._cloud_device.action_calls[0]
    assert parameters == [{"m": "a", "p": 0, "o": 102, "d": {"region": [1, 3]}}]


@pytest.mark.asyncio
async def test_start_mowing_zones_rejects_unknown_zone_ids(device):
    """Zone mowing should reject zone IDs that are not present in the loaded map."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    device._vector_map = Mock(zones=[Mock(zone_id=1), Mock(zone_id=2)])

    result = await device.start_mowing_zones([3])

    assert result is False
    assert len(device._cloud_device.action_calls) == 0
    assert len(device._cloud_device.set_property_calls) == 0


@pytest.mark.asyncio
async def test_start_mowing_edges_uses_edge_action_payload(device):
    """Edge mowing should use the edge action payload."""
    device._cloud_device.set_connected_state(True)
    await device.connect()

    result = await device.start_mowing_edges([[1, 0]])

    assert result is True
    assert len(device._cloud_device.action_calls) == 1

    siid, aiid, parameters, retry_count = device._cloud_device.action_calls[0]
    assert (siid, aiid) == (2, 50)
    assert parameters == [{"m": "a", "p": 0, "o": 101, "d": {"edge": [[1, 0]]}}]


@pytest.mark.asyncio
async def test_start_mowing_edges_rejects_unknown_contour_ids(device):
    """Edge mowing should reject contour IDs that are not present in the loaded map."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    device._vector_map = Mock(contours=[Mock(contour_id=(1, 0)), Mock(contour_id=(2, 0))])

    result = await device.start_mowing_edges([[3, 0]])

    assert result is False
    assert len(device._cloud_device.action_calls) == 0


@pytest.mark.asyncio
async def test_start_mowing_edges_rejects_invalid_contour_shape(device):
    """Edge mowing should reject contour IDs that are not two-integer pairs."""
    device._cloud_device.set_connected_state(True)
    await device.connect()

    result = await device.start_mowing_edges([[1]])

    assert result is False


@pytest.mark.asyncio
async def test_start_mowing_all_area_uses_map_task_payload(device):
    """Map-aware all-area mowing should use the verified map task payload."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    device._vector_map = Mock(available_maps=[Mock(map_id=1), Mock(map_id=2)])

    result = await device.start_mowing_all_area(2)

    assert result is True
    assert len(device._cloud_device.action_calls) == 1
    siid, aiid, parameters, retry_count = device._cloud_device.action_calls[0]
    assert (siid, aiid) == (2, 50)
    assert parameters == [{"m": "a", "p": 0, "o": 100, "d": {"region_id": [2], "area_id": []}}]


def _load_two_map_metadata(device):
    """Attach metadata for two maps so map IDs resolve to device indices."""
    device._vector_map = SimpleNamespace(
        available_maps=[
            SimpleNamespace(map_id=1, map_index=0, name="Front", total_area=25.0),
            SimpleNamespace(map_id=2, map_index=1, name="Back", total_area=30.5),
        ]
    )


def _map_switch_responder(current_map_index=0, applies_switch=True):
    """Answer MAPL with a map list that reflects whether the switch was applied."""
    state = {"index": current_map_index}

    def respond(siid, aiid, parameters, retry_count):
        payload = parameters[0] if parameters else {}
        if payload.get("t") == "MAPL":
            return {
                "code": 0,
                "out": [
                    {
                        "m": "r",
                        "r": 0,
                        "d": [[index, int(index == state["index"]), 1, 1, 0] for index in (0, 1)],
                    }
                ],
            }

        if payload.get("o") == 200 and applies_switch:
            state["index"] = payload["d"]["idx"]

        return True

    return respond


@pytest.mark.asyncio
async def test_set_current_map_uses_verified_map_switch_payload(device):
    """Map switching should use the verified 2:50 payload with o=200 and idx=mapIndex."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    _load_two_map_metadata(device)
    device._cloud_device.action_result = _map_switch_responder()

    result = await device.set_current_map(2)

    assert result is True
    siid, aiid, parameters, retry_count = device._cloud_device.action_calls[0]
    assert (siid, aiid) == (2, 50)
    assert parameters == [{"m": "a", "p": 0, "o": 200, "d": {"idx": 1}}]
    assert device.current_map_id == 2


@pytest.mark.asyncio
async def test_set_current_map_fails_when_the_mower_ignores_the_switch(device, caplog):
    """An acknowledged but unapplied switch must be reported as a failure."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    _load_two_map_metadata(device)
    device._cloud_device.action_result = _map_switch_responder(applies_switch=False)

    with patch("custom_components.dreame_mower.dreame.device.MAP_SWITCH_VERIFY_DELAY_SECONDS", 0):
        with caplog.at_level(logging.ERROR):
            result = await device.set_current_map(2)

    assert result is False
    assert device.current_map_id == 1
    assert "stayed on map ID 1" in caplog.text


@pytest.mark.asyncio
async def test_set_current_map_is_refused_while_a_task_is_running(device, caplog):
    """The mower ignores map switches during a task, so refuse before sending one."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    _load_two_map_metadata(device)
    device._misc_handler._property_1_1_handler._task_status = "mowing"

    with caplog.at_level(logging.ERROR):
        result = await device.set_current_map(2)

    assert result is False
    assert len(device._cloud_device.action_calls) == 0
    assert "finish or cancel the task first" in caplog.text


@pytest.mark.asyncio
async def test_set_current_map_assumes_success_when_the_map_list_is_unreadable(device, caplog):
    """Without a readable map list the switch cannot be verified either way."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    _load_two_map_metadata(device)

    with patch("custom_components.dreame_mower.dreame.device.MAP_SWITCH_VERIFY_DELAY_SECONDS", 0):
        with caplog.at_level(logging.WARNING):
            result = await device.set_current_map(2)

    assert result is True
    assert device.current_map_id == 2
    assert "Could not read back the map list" in caplog.text


@pytest.mark.asyncio
async def test_set_current_map_rejects_unknown_map_id(device):
    """Map switching should reject unknown map IDs when map metadata is loaded."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    device._vector_map = SimpleNamespace(
        available_maps=[SimpleNamespace(map_id=1, map_index=0, name="Front", total_area=25.0)]
    )

    result = await device.set_current_map(2)

    assert result is False
    assert len(device._cloud_device.action_calls) == 0


@pytest.mark.asyncio
async def test_start_mowing_mode_delegates_to_verified_mode(device):
    """The mode-oriented API should delegate to the verified zone/edge/all-area flows."""
    device._cloud_device.set_connected_state(True)
    await device.connect()

    result = await device.start_mowing_mode(MowingMode.ZONE, zone_ids=[1])

    assert result is True
    _, _, parameters, _ = device._cloud_device.action_calls[0]
    assert parameters == [{"m": "a", "p": 0, "o": 102, "d": {"region": [1]}}]


@pytest.mark.asyncio
async def test_start_mowing_spots_uses_verified_spot_payload(device):
    """Spot mowing should use the verified 2:50 payload with o=103 and d.area."""
    device._cloud_device.set_connected_state(True)
    await device.connect()

    result = await device.start_mowing_spots([4])

    assert result is True
    _, _, parameters, _ = device._cloud_device.action_calls[0]
    assert parameters == [{"m": "a", "p": 0, "o": 103, "d": {"area": [4]}}]


@pytest.mark.asyncio
async def test_start_mowing_spots_rejects_unknown_spot_area_ids(device):
    """Spot mowing should reject spot area IDs that are not present in the loaded map."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    device._vector_map = Mock(spot_areas=[Mock(area_id=1), Mock(area_id=2)])

    result = await device.start_mowing_spots([3])

    assert result is False
    assert len(device._cloud_device.action_calls) == 0


@pytest.mark.asyncio
async def test_start_mowing_mode_delegates_to_verified_spot_mode(device):
    """The mode-oriented API should delegate to the verified spot flow."""
    device._cloud_device.set_connected_state(True)
    await device.connect()

    result = await device.start_mowing_mode(MowingMode.SPOT, spot_area_ids=[4])

    assert result is True
    _, _, parameters, _ = device._cloud_device.action_calls[0]
    assert parameters == [{"m": "a", "p": 0, "o": 103, "d": {"area": [4]}}]


@pytest.mark.asyncio
async def test_go_to_maintenance_point_sends_the_point_payload(device):
    """Driving to a maintenance point uses the 2:50 payload with o=109 and d.point."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    device._vector_map = Mock(maintenance_points=[Mock(point_id=1)])

    result = await device.go_to_maintenance_point([1])

    assert result is True
    _, _, parameters, _ = device._cloud_device.action_calls[0]
    assert parameters == [{"m": "a", "p": 0, "o": 109, "d": {"point": [1]}}]


@pytest.mark.asyncio
async def test_go_to_maintenance_point_rejects_a_point_the_map_lacks(device):
    """A point the active map does not carry is nowhere to drive to."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    device._vector_map = Mock(maintenance_points=[Mock(point_id=1)])

    assert await device.go_to_maintenance_point([2]) is False
    assert len(device._cloud_device.action_calls) == 0


@pytest.mark.asyncio
async def test_go_to_maintenance_point_needs_a_point(device):
    """Without a point there is nothing to ask the mower for."""
    device._cloud_device.set_connected_state(True)
    await device.connect()

    assert await device.go_to_maintenance_point([]) is False
    assert len(device._cloud_device.action_calls) == 0


@pytest.mark.asyncio
async def test_maintenance_points_report_their_position(device):
    """The points are reported with the coordinates the map holds for them."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    device._vector_map = SimpleNamespace(
        maintenance_points=[SimpleNamespace(point_id=1, x=-2270, y=30)],
        maps={},
    )

    assert device.maintenance_points == [{"id": 1, "x": -2270, "y": 30}]


@pytest.mark.asyncio
async def test_spot_mowing_requires_existing_spot_ids(device):
    """Spot mowing starts over existing spot areas only."""
    device._cloud_device.set_connected_state(True)
    await device.connect()

    result = await device.start_mowing_mode(MowingMode.SPOT)

    assert result is False
    assert len(device._cloud_device.action_calls) == 0


def test_current_map_id_is_unknown_for_multi_map_batch_data(device):
    """Batch map data alone should not invent a current map for multi-map setups."""
    device._vector_map = SimpleNamespace(
        current_map_id=None,
        available_maps=[SimpleNamespace(map_id=1), SimpleNamespace(map_id=2)],
    )
    device._scheduling_handler.handle_property_update(
        2,
        50,
        {"t": "TASK", "d": {"area_id": [], "exe": True, "o": 100, "region_id": [2], "status": True, "time": 10}},
        lambda *_: None,
    )

    assert device.current_map_id is None
    assert device.task_target_map_id == 2


def test_current_map_id_falls_back_to_only_available_map(device):
    """Single-map setups can infer the current map without extra cloud state."""
    device._vector_map = SimpleNamespace(
        current_map_id=None,
        available_maps=[SimpleNamespace(map_id=1)],
    )

    assert device.current_map_id == 1


def test_available_maps_returns_serializable_map_entries(device):
    """Available maps should expose stable dicts for Home Assistant attributes."""
    device._vector_map = SimpleNamespace(
        current_map_id=None,
        available_maps=[
            SimpleNamespace(map_id=1, map_index=0, name="Front", total_area=25.0),
            SimpleNamespace(map_id=2, map_index=1, name="Back", total_area=30.5),
        ]
    )

    device._map_backups = {1}

    assert device.available_maps == [
        {"id": 1, "index": 0, "name": "Front", "area": 25.0, "has_backup": False},
        {"id": 2, "index": 1, "name": "Back", "area": 30.5, "has_backup": True},
    ]
    assert len(device._cloud_device.action_calls) == 0


def test_refresh_current_map_id_reads_active_map_from_mapl(device):
    """MAPL should authoritatively expose the current map via the isCurMap flag."""
    device._cloud_device.set_connected_state(True)
    property_changes = []
    device.register_property_callback(lambda name, value: property_changes.append((name, value)))
    device._vector_map = SimpleNamespace(
        available_maps=[
            SimpleNamespace(map_id=1, map_index=0, name="Front", total_area=25.0),
            SimpleNamespace(map_id=2, map_index=1, name="Back", total_area=30.5),
        ]
    )
    device._cloud_device.action_result = {
        "siid": 2,
        "aiid": 50,
        "code": 0,
        "out": [{"d": [[0, 0, 1, 1, 0], [1, 1, 1, 1, 0]], "m": "r", "q": 4778, "r": 0}],
    }

    result = device.refresh_current_map_id()

    assert result is True
    assert device.current_map_id == 2
    assert ("current_map_id", 2) in property_changes
    assert device._cloud_device.action_calls[-1][2] == [{"m": "g", "t": "MAPL"}]


@pytest.mark.asyncio
async def test_get_consumable_status_sends_cms_getter_payload(device):
    """CMS getter should send the CMS getter payload and parse d.value."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    device._cloud_device.action_result = {
        "code": 0,
        "out": [{"r": 0, "d": {"value": [120, 600, 30]}}],
    }

    result = await device.get_consumable_status()

    assert result["values"] == [120, 600, 30]
    assert device._cloud_device.action_calls[-1][2] == [{"m": "g", "t": "CMS"}]


def test_extract_consumable_values_accepts_direct_data_shape(device):
    """CMS parsing should tolerate already-unwrapped action data."""
    result = device._extract_consumable_values({"d": {"value": ["1", 2, 3]}})

    assert result == [1, 2, 3]


def test_extract_consumable_values_preserves_sentinel_slots(device):
    """CMS parsing must keep every slot the device reports, including -1 sentinels."""
    result = device._extract_consumable_values({"d": {"value": [120, 2809, 2809, -1]}})

    assert result == [120, 2809, 2809, -1]


@pytest.mark.asyncio
async def test_reset_consumable_counter_round_trips_full_array_with_sentinel(device):
    """Resetting must write back the whole array verbatim, preserving -1 sentinels."""
    device._cloud_device.set_connected_state(True)
    await device.connect()

    responses = iter(
        [
            {"code": 0, "out": [{"r": 0, "d": {"value": [120, 2809, 2809, -1]}}]},
            {"code": 0, "out": [{"r": 0, "d": {"value": [0, 2809, 2809, -1]}}]},
        ]
    )
    device._cloud_device.action_result = lambda *_args, **_kwargs: next(responses)

    await device.reset_consumable_counter("blade")

    assert device._cloud_device.action_calls[1][2] == [
        {"m": "s", "t": "CMS", "d": {"value": [0, 2809, 2809, -1]}}
    ]


@pytest.mark.asyncio
async def test_reset_consumable_counter_zeroes_selected_slot(device):
    """Resetting one consumable should preserve the others and send the CMS setter."""
    device._cloud_device.set_connected_state(True)
    await device.connect()

    responses = iter(
        [
            {"code": 0, "out": [{"r": 0, "d": {"value": [120, 600, 30]}}]},
            {"code": 0, "out": [{"r": 0, "d": {"value": [0, 600, 30]}}]},
        ]
    )
    device._cloud_device.action_result = lambda *_args, **_kwargs: next(responses)

    result = await device.reset_consumable_counter("blade")

    assert result["item"] == "blade"
    assert result["previous_values"] == [120, 600, 30]
    assert result["requested_values"] == [0, 600, 30]
    assert result["updated_values"] == [0, 600, 30]
    assert device._cloud_device.action_calls[0][2] == [{"m": "g", "t": "CMS"}]
    assert device._cloud_device.action_calls[1][2] == [
        {"m": "s", "t": "CMS", "d": {"value": [0, 600, 30]}}
    ]


def test_fetch_vector_map_updates_current_map_id_from_mapl(device):
    """Vector map refresh should also refresh current_map_id from MAPL."""
    device._cloud_device.set_connected_state(True)
    device._cloud_device.batch_device_datas_result = {"MAP.info": "2"}
    device._cloud_device.action_result = {
        "siid": 2,
        "aiid": 50,
        "code": 0,
        "out": [{"d": [[0, 0, 1, 1, 0], [1, 1, 1, 1, 0]], "m": "r", "q": 4778, "r": 0}],
    }
    vector_map = SimpleNamespace(
        current_map_id=None,
        zones=[],
        paths=[],
        boundary=None,
        available_maps=[
            SimpleNamespace(map_id=1, map_index=0, name="Front", total_area=25.0),
            SimpleNamespace(map_id=2, map_index=1, name="Back", total_area=30.5),
        ],
    )

    with patch("custom_components.dreame_mower.dreame.device.parse_batch_map_data", return_value=vector_map):
        result = device.fetch_vector_map()

    assert result is True
    assert device.vector_map is vector_map
    assert device.current_map_id == 2


_DEVICE_MAP_FIXTURE = (
    __import__("pathlib").Path(__file__).parent / "fixtures" / "device_map_two_maps.json"
)


def _device_map_fixture() -> dict:
    return json.loads(_DEVICE_MAP_FIXTURE.read_text())


def _cached_map_batch(stored_maps: list[dict]) -> dict[str, str]:
    """Store maps in the MAP.* keys the way the batch device data holds them."""
    array = json.dumps([json.dumps(stored_map) for stored_map in stored_maps])
    return {"MAP.0": array, "MAP.info": str(len(array))}


def _encoded_map(document: dict) -> bytes:
    """Encode a map document the way the mower holds it."""
    return json.dumps(document, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _map_responder(map_list, documents, failing=(), wrong_hashes=()):
    """Answer the map list, map info and map data reads like a mower holding these maps.

    ``documents`` is keyed by map index, and each map's hash is that of its
    encoded document. A read of a key named in ``failing`` is answered with an
    error, and a map index in ``wrong_hashes`` reports a hash its document does
    not match.
    """
    reads: list[str] = []
    named = {"index": None}

    def reply(data):
        return {"code": 0, "out": [{"d": data, "m": "r", "q": 1, "r": 0}]}

    def respond(_siid, _aiid, parameters, _retry_count=2):
        payload = parameters[0]
        key = payload["t"]
        reads.append(key)
        if key in failing:
            return {"code": 0, "out": [{"m": "r", "q": 1, "r": 3}]}
        if key == "MAPL":
            return reply(map_list)
        if key == "MAPI":
            index = payload["d"]["idx"]
            named["index"] = index
            encoded = _encoded_map(documents[index])
            md5sum = "0" * 32 if index in wrong_hashes else hashlib.md5(encoded).hexdigest()
            return reply({"hash": md5sum, "idx": index, "size": len(encoded)})
        if key == "MAPD":
            encoded = _encoded_map(documents[named["index"]])
            start, size = payload["d"]["start"], payload["d"]["size"]
            chunk = encoded[start:start + size]
            return reply({"data": chunk.decode("utf-8"), "size": len(chunk), "start": start})
        raise AssertionError(f"unexpected read {payload}")

    return respond, reads


def _fixture_documents(fixture: dict) -> dict[int, dict]:
    return {m["info"]["idx"]: m["document"] for m in fixture["maps"]}


def _connect_with_stored_maps(device, stored_maps: list[dict]) -> None:
    device._cloud_device.set_connected_state(True)
    device._cloud_device.batch_device_datas_result = _cached_map_batch(stored_maps)


def test_fetch_vector_map_uses_the_stored_copy_while_its_hash_matches(device):
    """A map whose stored copy carries the hash the mower reports is not read again.

    Only the mower's own copy says which way a maintenance point faces, so a map
    with one is read from the mower once for each version of it.
    """
    fixture = _device_map_fixture()
    _connect_with_stored_maps(device, fixture["cache"])
    device._cloud_device.action_result, reads = _map_responder(fixture["map_list"], _fixture_documents(fixture))

    assert device.fetch_vector_map() is True
    first_reads = reads.count("MAPD")
    headings = [point.heading for point in device.vector_map.maintenance_points]

    reads.clear()
    assert device.fetch_vector_map() is True

    assert "MAPD" not in reads
    assert [point.heading for point in device.vector_map.maintenance_points] == headings
    assert first_reads > 0
    assert headings == [0.0]
    assert [(m["index"], m["name"]) for m in device.available_maps] == [(0, "Zuhause"), (1, "Keller")]


def test_fetch_vector_map_reads_a_changed_map_from_the_mower(device):
    """A map edited since its stored copy was written is read from the mower.

    The stored copy is only brought up to date from time to time, so a zone
    renamed in the meantime would otherwise keep its old name.
    """
    fixture = _device_map_fixture()
    documents = _fixture_documents(fixture)
    documents[0]["map"][0]["name"] = "Vorgarten Süd"
    _connect_with_stored_maps(device, fixture["cache"])
    device._cloud_device.action_result, reads = _map_responder(fixture["map_list"], documents)

    assert device.fetch_vector_map() is True

    # The document spans several chunks, which are put back together.
    assert reads.count("MAPD") > 1
    assert device.current_map_id == 1
    assert [zone["name"] for zone in device.zones] == ["Vorgarten Süd"]
    assert device.vector_map.md5sum == hashlib.md5(_encoded_map(documents[0])).hexdigest()


def test_fetch_vector_map_lists_only_the_slots_that_hold_a_map(device):
    """A slot the mower reports as holding no map is left out, whatever the stored copy says."""
    fixture = _device_map_fixture()
    map_list = [list(fixture["map_list"][0]), [1, 0, 0, 1, 0]]
    _connect_with_stored_maps(device, fixture["cache"])
    device._cloud_device.action_result, _ = _map_responder(map_list, _fixture_documents(fixture))

    assert device.fetch_vector_map() is True

    assert [m["index"] for m in device.available_maps] == [0]


def test_fetch_vector_map_offers_no_map_once_the_mower_holds_none(device):
    """Once the last map is deleted, no map is offered any longer."""
    fixture = _device_map_fixture()
    documents = _fixture_documents(fixture)
    _connect_with_stored_maps(device, fixture["cache"])
    device._cloud_device.action_result, _ = _map_responder(fixture["map_list"], documents)
    assert device.fetch_vector_map() is True

    empty_list = [[0, 1, 0, 1, 0], [1, 0, 0, 1, 0]]
    device._cloud_device.action_result, _ = _map_responder(empty_list, documents)

    assert device.refresh_changed_vector_map() is True
    assert device.available_maps == []
    assert device.refresh_changed_vector_map() is False


def test_fetch_vector_map_falls_back_to_the_stored_copy_without_a_map_list(device):
    """When the mower does not report its map slots, the stored maps are used, empty slots left out."""
    fixture = _device_map_fixture()
    stored = [fixture["cache"][0], {**fixture["cache"][1], "md5sum": "", "mowingAreas": {"dataType": "Map", "value": []}}]
    _connect_with_stored_maps(device, stored)
    device._cloud_device.action_result, _ = _map_responder([], {}, failing=("MAPL",))

    assert device.fetch_vector_map() is True

    assert [m["index"] for m in device.available_maps] == [0]


def test_fetch_vector_map_keeps_a_stale_map_it_cannot_read_and_retries_it(device):
    """A map that fails to read keeps its stored copy, and the next check reads it again."""
    fixture = _device_map_fixture()
    documents = _fixture_documents(fixture)
    documents[1]["name"] = "Hinterhof"
    _connect_with_stored_maps(device, fixture["cache"])
    device._cloud_device.action_result, _ = _map_responder(
        fixture["map_list"], documents, failing=("MAPD",)
    )

    assert device.fetch_vector_map() is True
    assert [(m["index"], m["name"]) for m in device.available_maps] == [(0, "Zuhause"), (1, "Keller")]

    device._cloud_device.action_result, reads = _map_responder(fixture["map_list"], documents)
    assert device.refresh_changed_vector_map() is True
    assert "MAPD" in reads
    assert [(m["index"], m["name"]) for m in device.available_maps] == [(0, "Zuhause"), (1, "Hinterhof")]


def test_fetch_vector_map_rejects_a_map_that_does_not_match_its_hash(device):
    """A map that does not read back as the hash it is held under is not taken.

    The data reads continue whichever map was named last, so a read that got
    mixed up with another one must not be stored as the current map.
    """
    fixture = _device_map_fixture()
    documents = _fixture_documents(fixture)
    documents[1]["name"] = "Hinterhof"
    _connect_with_stored_maps(device, fixture["cache"])
    device._cloud_device.action_result, reads = _map_responder(
        fixture["map_list"], documents, wrong_hashes=(1,)
    )

    assert device.fetch_vector_map() is True

    assert "MAPD" in reads
    assert [(m["index"], m["name"]) for m in device.available_maps] == [(0, "Zuhause"), (1, "Keller")]


def test_fetch_vector_map_reads_the_other_maps_when_one_is_malformed(device):
    """A map document that cannot be parsed does not hold back the other maps."""
    fixture = _device_map_fixture()
    documents = _fixture_documents(fixture)
    documents[0]["map"][0]["name"] = "Front lawn"
    documents[1]["map"] = [{"type": 0, "data": [[0, 0], [1, 0], [1, 1]]}]
    _connect_with_stored_maps(device, fixture["cache"])
    device._cloud_device.action_result, _ = _map_responder(fixture["map_list"], documents)

    assert device.fetch_vector_map() is True

    assert [(m["index"], m["name"]) for m in device.available_maps] == [(0, "Zuhause"), (1, "Keller")]
    assert [zone["name"] for zone in device.zones] == ["Front lawn"]


def test_refresh_changed_vector_map_reads_nothing_back_while_no_hash_moved(device):
    """The poll only compares hashes when no map changed."""
    fixture = _device_map_fixture()
    documents = _fixture_documents(fixture)
    _connect_with_stored_maps(device, fixture["cache"])
    device._cloud_device.action_result, _ = _map_responder(fixture["map_list"], documents)
    assert device.fetch_vector_map() is True

    device._cloud_device.action_result, reads = _map_responder(fixture["map_list"], documents)

    assert device.refresh_changed_vector_map() is False
    assert set(reads) == {"MAPL", "MAPI"}


def test_refresh_changed_vector_map_follows_a_map_switch_made_in_the_app(device):
    """A switch of the active map leaves every hash as it was, yet the poll picks it up."""
    fixture = _device_map_fixture()
    documents = _fixture_documents(fixture)
    _connect_with_stored_maps(device, fixture["cache"])
    device._cloud_device.action_result, _ = _map_responder(fixture["map_list"], documents)
    assert device.fetch_vector_map() is True
    first_map_id = device.current_map_id
    second_map_id = next(m["id"] for m in device.available_maps if m["index"] == 1)
    assert first_map_id != second_map_id

    property_changes = []
    device.register_property_callback(lambda name, value: property_changes.append((name, value)))
    device._cutting_height = 5.0
    switched_list = [[0, 0, 1, 1, 0], [1, 1, 1, 1, 0]]
    device._cloud_device.action_result, reads = _map_responder(switched_list, documents)

    assert device.refresh_changed_vector_map() is False

    assert device.current_map_id == second_map_id
    assert ("current_map_id", second_map_id) in property_changes
    assert device.cutting_height is None
    assert "MAPD" not in reads


def test_refresh_changed_vector_map_announces_nothing_while_the_active_map_stays(device):
    """An unchanged active map is not announced again on every poll."""
    fixture = _device_map_fixture()
    documents = _fixture_documents(fixture)
    _connect_with_stored_maps(device, fixture["cache"])
    device._cloud_device.action_result, _ = _map_responder(fixture["map_list"], documents)
    assert device.fetch_vector_map() is True

    property_changes = []
    device.register_property_callback(lambda name, value: property_changes.append((name, value)))
    device._cloud_device.action_result, _ = _map_responder(fixture["map_list"], documents)

    assert device.refresh_changed_vector_map() is False

    assert [change for change in property_changes if change[0] == "current_map_id"] == []


def test_refresh_changed_vector_map_reads_the_maps_back_once_a_map_was_deleted(device):
    """A deleted map changes the set of map slots, which reads the maps back."""
    fixture = _device_map_fixture()
    documents = _fixture_documents(fixture)
    _connect_with_stored_maps(device, fixture["cache"])
    device._cloud_device.action_result, _ = _map_responder(fixture["map_list"], documents)
    assert device.fetch_vector_map() is True

    map_list = [list(fixture["map_list"][0]), [1, 0, 0, 1, 0]]
    device._cloud_device.action_result, _ = _map_responder(map_list, documents)

    assert device.refresh_changed_vector_map() is True
    assert [m["index"] for m in device.available_maps] == [0]


def test_active_map_geometry_uses_current_map_id(device):
    """Zones and contours should resolve from the active map, not the first parsed map."""
    front_map = SimpleNamespace(
        zones=[SimpleNamespace(zone_id=1, name="Front zone", area=10.0)],
        contours=[SimpleNamespace(contour_id=(1, 0))],
        spot_areas=[],
        forbidden_areas=[],
        paths=[],
        boundary=None,
    )
    back_map = SimpleNamespace(
        zones=[SimpleNamespace(zone_id=7, name="Back zone", area=20.0)],
        contours=[SimpleNamespace(contour_id=(7, 1))],
        spot_areas=[],
        forbidden_areas=[],
        paths=[],
        boundary=None,
    )
    device._current_map_id = 2
    device._vector_map = SimpleNamespace(
        map_id=1,
        current_map_id=None,
        available_maps=[
            SimpleNamespace(map_id=1, map_index=0, name="Front", total_area=25.0),
            SimpleNamespace(map_id=2, map_index=1, name="Back", total_area=30.5),
        ],
        maps={1: front_map, 2: back_map},
    )

    assert device.vector_map is back_map
    assert device.zones == [{"id": 7, "name": "Back zone", "area": 20.0}]
    assert device.contours == [[7, 1]]


def test_refresh_current_map_id_keeps_existing_value_when_mapl_has_no_active_map(device):
    """Malformed or incomplete MAPL data should not clear a known current map."""
    device._current_map_id = 2
    device._vector_map = SimpleNamespace(
        available_maps=[
            SimpleNamespace(map_id=1, map_index=0, name="Front", total_area=25.0),
            SimpleNamespace(map_id=2, map_index=1, name="Back", total_area=30.5),
        ]
    )
    device._cloud_device.action_result = {
        "siid": 2,
        "aiid": 50,
        "code": 0,
        "out": [{"d": [[0, 0, 1, 1, 0], [1, 0, 1, 1, 0]], "m": "r", "q": 4778, "r": 0}],
    }

    result = device.refresh_current_map_id()

    assert result is False
    assert device.current_map_id == 2


@pytest.mark.asyncio
async def test_return_to_dock_when_connected(device):
    """Test return to dock when device is connected."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    
    # Patch the internal mission_completed_event.wait coroutine so the
    # return_to_dock sequence does not actually wait up to 30 seconds.
    # (Patching asyncio.wait_for directly previously caused an un-awaited
    # Event.wait() coroutine warning when raising TimeoutError immediately.)
    with patch.object(device._mission_completed_event, "wait", new=AsyncMock(return_value=True)):
        result = await device.return_to_dock()
        assert result is True


@pytest.mark.asyncio
async def test_return_to_dock_when_disconnected(device):
    """Test return to dock when device is disconnected."""
    result = await device.return_to_dock()
    assert result is False


@pytest.mark.asyncio
async def test_message_callback(device):
    """Test handling of incoming messages."""
    # Connect device - this will fetch initial device info
    device._cloud_device.set_connected_state(True)
    await device.connect()
    
    # Check that initial device info was loaded
    assert device.firmware == "1.5.0_test"  # From mock get_device_info
    assert device.battery_percent == 90  # From mock get_device_info
    assert device.status == "charging_complete"  # From mock latestStatus 13
    
    # Track property changes
    property_changes = []
    def track_changes(prop_name, value):
        property_changes.append((prop_name, value))
    
    device.register_property_callback(track_changes)
    
    # Test MQTT message with properties_changed format (battery update)
    battery_message = {
        "id": 123,
        "method": "properties_changed",
        "params": [
            {
                "did": "test_device_123",
                "siid": 3,
                "piid": 1,
                "value": 75
            }
        ]
    }
    
    # Simulate MQTT message
    device._cloud_device.simulate_message(battery_message)
    
    # Check battery was updated via MQTT
    assert device.battery_percent == 75
    
    # Check property change notifications
    assert ("battery_percent", 75) in property_changes


def test_service1_session_properties():
    """1:50 and 1:51 are passed on; 1:52 is only acknowledged."""
    device = DreameMowerDevice(
        device_id="test_device_123",
        username="test_user", 
        password="test_password",
        account_type="dreame",
        country="DE",
        hass_config_dir="/tmp/test_config"
    )
    property_changes = []
    device.register_property_callback(lambda name, value: property_changes.append((name, value)))

    # These properties come without a value.
    assert device._handle_mqtt_property_update({'did': '-1******95', 'piid': 52, 'siid': 1}) is True
    assert property_changes == []

    assert device._handle_mqtt_property_update({'did': '-1******95', 'piid': 50, 'siid': 1}) is True
    assert device._handle_mqtt_property_update({'did': '-1******95', 'piid': 51, 'siid': 1}) is True
    assert property_changes == [("service1_property_50", True), ("service1_property_51", True)]


@pytest.mark.parametrize("params", [{"ota_state": "idle"}, {"ota_progress": 42}])
def test_handle_mqtt_props_acknowledges_the_update_state(device, params):
    """The state and progress of an update are acknowledged without a notification."""
    property_changes = []
    device.register_property_callback(lambda n, v: property_changes.append((n, v)))

    assert device._handle_mqtt_props(params) is True
    assert property_changes == []


def test_handle_mqtt_props_failure(device):
    """Test _handle_mqtt_props with unknown parameters (failure case).""" 
    # Track property changes
    property_changes = []
    def track_changes(prop_name, value):
        property_changes.append((prop_name, value))
    
    device.register_property_callback(track_changes)
    
    assert device._handle_mqtt_props({"unknown_param": "some_value"}) is False
    assert len(property_changes) == 0


@pytest.mark.parametrize(
    "message",
    [
        {"siid": 2, "piid": 62, "value": 0},
        {"siid": 2, "piid": 60, "value": 3},
        {"siid": 2, "piid": 65, "value": "dm::TASK_NAV_DOCK"},
        {"siid": 2, "piid": 65, "value": "an unknown navigation state"},
        {"siid": 2, "piid": 56, "value": {"status": [[1, -1], [3, 0]]}},
        {"siid": 5, "piid": 104, "value": 7},
        {"siid": 5, "piid": 104, "value": 13},
        {"siid": 5, "piid": 105, "value": 1},
        {"siid": 5, "piid": 106, "value": 2},
        {"siid": 5, "piid": 107, "value": 500},
        {"siid": 5, "piid": 108, "value": 4},
    ],
)
def test_ignored_properties_are_acknowledged_without_a_notification(device, message):
    property_changes = []
    device.register_property_callback(lambda n, v: property_changes.append((n, v)))

    assert device._handle_mqtt_property_update(message) is True
    assert property_changes == []


@pytest.mark.parametrize("value,announced", [
    # Echo of a map switch.
    ({"d": {"exe": True, "o": 200, "status": True}, "t": "TASK"}, True),
    # Echo of a mowing task.
    ({"d": {"exe": True, "o": 100, "status": True, "region_id": [1]}, "t": "TASK"}, False),
])
def test_map_switch_echo_is_announced(device, value, announced):
    """The 2:50 echo of a map switch is passed on so the active map is re-read."""
    property_changes = []
    device.register_property_callback(lambda n, v: property_changes.append((n, v)))

    assert device._handle_mqtt_property_update({"siid": 2, "piid": 50, "value": value}) is True
    assert (("map_switch_announced", None) in property_changes) is announced


def test_service2_property_55_handling(device):
    """Test Service 2 property 55 (2:55) AI obstacle detection handling (issue #32)."""
    property_changes = []
    device.register_property_callback(lambda n, v: property_changes.append((n, v)))

    # Real message structure from issue #32
    message = {
        "siid": 2,
        "piid": 55,
        "value": {
            "obs": [6125, 18425, 48, 5, "1773059052.181000_0"],
            "type": "ai",
        },
    }

    # The obstacle joins the known ones, once.
    assert device._handle_mqtt_property_update(message) is True
    assert device._handle_mqtt_property_update(message) is True
    assert device.ai_obstacles == [
        {
            "id": "1773059052.181000_0",
            "type": 5,
            "x": 6125,
            "y": 18425,
            "confidence": 48,
            "image": "1773059052.181000_0",
            "bounds": None,
            "ignorable": False,
        }
    ]
    assert [name for name, _ in property_changes] == ["obstacles"]


def test_a_pushed_obstacle_in_the_list_form_joins_the_known_ones(device):
    message = {
        "siid": 2,
        "piid": 55,
        "value": {
            "obs": [[-3425, -3525, -3575, -3575, -3425], [-5625, -5525, -5775, -5825, -5725], 95, 0, "1791887465.551000_0", 0, "1791887465.551000_0"],
            "type": "ai",
        },
    }

    assert device._handle_mqtt_property_update(message) is True

    assert device.ai_obstacles == [
        {
            "id": "1791887465.551000_0",
            "type": 0,
            "x": -3505,
            "y": -5695,
            "confidence": 95,
            "image": "1791887465.551000_0",
            "bounds": [-3575, -5825, -3425, -5525],
            "ignorable": True,
        }
    ]


def test_service2_property_64_handling(device):
    """Test Service 2 property 64 (2:64) work statistics are acknowledged."""
    property_changes = []
    device.register_property_callback(lambda n, v: property_changes.append((n, v)))

    message = {
        "siid": 2, 
        "piid": 64, 
        "value": {
            "cw": {"cy": {"ci": ["0.0", "0.0", "0.0", "0.0"], "ct": "2025-10-02 12:27:17", "p": ["0.0"] * 120}},
            "fw": {"xz": {"bi": [], "bt": "", "fi": [0] * 48, "wt": "2025-09-30T00:00:00+00:00"}},
            "p": [9.9, 53.6],
            "rt": "",
            "tz": "Europe/Berlin",
            "wr": "2025-10-02 12:22:56",
            "ws": "2025-10-02 12:27:15"
        }
    }

    assert device._handle_mqtt_property_update(message) is True
    assert property_changes == []


def test_firmware_install_state_handling():
    """Test firmware installation state property (1:2) handling."""
    device = DreameMowerDevice(
        device_id="test_device_123",
        username="test_user",
        password="test_password",
        account_type="dreame",
        country="DE",
        hass_config_dir="/tmp/test_config"
    )
    property_changes = []
    
    def property_change_callback(property_name, value):
        property_changes.append((property_name, value))
    
    device.register_property_callback(property_change_callback)
    
    # Initial state should be None
    assert device._firmware_install_state is None
    
    # Test valid value 2
    message_value_2 = {
        'id': 104,
        'method': 'properties_changed',
        'params': [{'did': '-1******18', 'piid': 2, 'siid': 1, 'value': 2}]
    }
    device._handle_message(message_value_2)
    assert device._firmware_install_state == 2
    assert ("firmware_install_state", 2) in property_changes
    
    # Test valid value 3 (from the issue)
    message_value_3 = {
        'id': 105,
        'method': 'properties_changed',
        'params': [{'did': '-1******18', 'piid': 2, 'siid': 1, 'value': 3}]
    }
    device._handle_message(message_value_3)
    assert device._firmware_install_state == 3
    assert ("firmware_install_state", 3) in property_changes
    
    # Test valid value 4 (firmware_download_failed - issues #98, #134)
    message_value_4 = {
        'id': 106,
        'method': 'properties_changed',
        'params': [{'did': '-1******07', 'piid': 2, 'siid': 1, 'value': 4}]
    }
    device._handle_message(message_value_4)
    assert device._firmware_install_state == 4
    assert ("firmware_install_state", 4) in property_changes
    
    # Test invalid value - should be rejected
    property_changes.clear()
    message_invalid = {"siid": 1, "piid": 2, "value": 99}
    result = device._handle_mqtt_property_update(message_invalid)
    assert result is False  # Invalid value should return False
    assert device._firmware_install_state == 4  # State should remain unchanged
    assert len(property_changes) == 0  # No property change notification for invalid value


def test_firmware_download_progress_handling():
    """Test firmware download progress property (1:3) handling."""
    device = DreameMowerDevice(
        device_id="test_device_123",
        username="test_user",
        password="test_password",
        account_type="dreame",
        country="DE",
        hass_config_dir="/tmp/test_config"
    )
    property_changes = []
    
    def property_change_callback(property_name, value):
        property_changes.append((property_name, value))
    
    device.register_property_callback(property_change_callback)
    
    # Initial state should be None
    assert device._firmware_download_progress is None
    
    # Test progress values from the issue (1 to 100)
    test_values = [1, 8, 14, 18, 23, 28, 33, 38, 42, 45, 47, 49, 53, 57, 61, 66, 72, 79, 87, 93, 98, 100]
    
    for progress in test_values:
        message = {
            'id': 132 + progress,
            'method': 'properties_changed',
            'params': [{'did': '-1******96', 'piid': 3, 'siid': 1, 'value': progress}]
        }
        device._handle_message(message)
        assert device._firmware_download_progress == progress
        assert ("firmware_download_progress", progress) in property_changes
    
    # Test edge cases
    # Test 0% (edge case)
    property_changes.clear()
    message_zero = {"siid": 1, "piid": 3, "value": 0}
    result = device._handle_mqtt_property_update(message_zero)
    assert result is True
    assert device._firmware_download_progress == 0
    assert ("firmware_download_progress", 0) in property_changes
    
    # Test invalid negative value - should be rejected
    property_changes.clear()
    message_negative = {"siid": 1, "piid": 3, "value": -1}
    result = device._handle_mqtt_property_update(message_negative)
    assert result is False  # Invalid value should return False
    assert device._firmware_download_progress == 0  # State should remain unchanged
    assert len(property_changes) == 0  # No property change notification for invalid value
    
    # Test invalid value > 100 - should be rejected
    property_changes.clear()
    message_over_100 = {"siid": 1, "piid": 3, "value": 101}
    result = device._handle_mqtt_property_update(message_over_100)
    assert result is False  # Invalid value should return False
    assert device._firmware_download_progress == 0  # State should remain unchanged
    assert len(property_changes) == 0  # No property change notification for invalid value


def test_firmware_validation_event_handling():
    """Test firmware validation event (1:1) handling."""
    device = DreameMowerDevice(
        device_id="test_device_123",
        username="test_user",
        password="test_password",
        account_type="dreame",
        country="DE",
        hass_config_dir="/tmp/test_config"
    )
    property_changes = []
    
    def property_change_callback(property_name, value):
        property_changes.append((property_name, value))
    
    device.register_property_callback(property_change_callback)
    
    # Test firmware validation event message from the issue
    message = {
        'id': 158,
        'method': 'event_occured',
        'params': {'did': '-1******18', 'eiid': 1, 'siid': 1}
    }
    
    device._handle_message(message)
    
    # Check that event was handled and notification was sent
    firmware_validation_changes = [change for change in property_changes if change[0] == "firmware_validation"]
    assert len(firmware_validation_changes) == 1
    
    # Verify notification data structure
    event_data = firmware_validation_changes[0][1]
    assert event_data["siid"] == 1
    assert event_data["eiid"] == 1
    assert "timestamp" in event_data


def test_service2_property_63_handling():
    """Test Service 2 property 63 (2:63) handling - observed in issue #134."""
    device = DreameMowerDevice(
        device_id="test_device_123",
        username="test_user",
        password="test_password",
        account_type="dreame",
        country="DE",
        hass_config_dir="/tmp/test_config"
    )
    property_changes = []
    
    def property_change_callback(property_name, value):
        property_changes.append((property_name, value))
    
    device.register_property_callback(property_change_callback)
    
    # Test the message from issue #134 with value -33001
    message = {
        'id': 107,
        'method': 'properties_changed',
        'params': [{'did': '-1******73', 'piid': 63, 'siid': 2, 'value': -33001}]
    }
    
    # This should return False to enable crowdsourcing
    device._handle_message(message)
    
    # Verify that no property change notification was sent (returns False for crowdsourcing)
    service2_63_changes = [change for change in property_changes if change[0] == "service2_property_63"]
    assert len(service2_63_changes) == 0  # Should not notify since we return False


@pytest.mark.asyncio
async def test_mission_completion_caps_progress_at_100_percent(device):
    """Test that mission completion event caps progress at 100% (issue #47)."""
    property_changes = []
    
    def property_change_callback(name, value):
        property_changes.append((name, value))
    
    device.register_property_callback(property_change_callback)
    
    # First, simulate progress at 96% via pose coverage property (1:4)
    # Full 33-byte payload: [CE] pose(6) trace(15) task(10) [CE]
    # Pose: x=0, y=0, angle=0 (all zeros)
    # Trace: zeros (no deltas)
    # Task at raw[22:32]:
    #   [22]=region_id=0  [23]=task_id=0
    #   [24:26]=percent uint16 LE=9600 (96.0%)  -> 0x80, 0x25
    #   [26:29]=total uint24 LE=10000 (100 sqm) -> 0x10, 0x27, 0x00
    #   [29:32]=finish uint24 LE=9600 (96 sqm)  -> 0x80, 0x25, 0x00
    progress_message = {
        'method': 'properties_changed',
        'params': [{
            'siid': 1, 
            'piid': 4,
            'value': [
                0xCE,
                0, 0, 0, 0, 0, 0,                     # pose (6 bytes)
                0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,  # trace (15 bytes)
                0, 0, 0x80, 0x25, 0x10, 0x27, 0x00, 0x80, 0x25, 0x00,  # task (10 bytes)
                0xCE
            ]
        }]
    }
    
    device._handle_message(progress_message)
    
    # Verify progress is 96%
    assert device.mowing_progress_percent == 96.0
    
    # Now simulate mission completion event (4:1) with 96% in the event
    completion_event = {
        'method': 'event_occured',
        'params': {
            'siid': 4,
            'eiid': 1,
            'arguments': [
                {'piid': 1, 'value': 100},  # All-area mowing
                {'piid': 2, 'value': 45},  # Duration minutes
                {'piid': 3, 'value': 9600},  # Area (96.00 sqm in centi-sqm)
                {'piid': 8, 'value': 1729000000},  # Start timestamp
            ]
        }
    }
    
    device._handle_message(completion_event)
    
    # After mission completion, progress should be capped at 100%
    assert device.mowing_progress_percent == 100.0
    
    # Verify mission completion event was processed
    completion_events = [change for change in property_changes if change[0] == "mission_completion_event"]
    assert len(completion_events) > 0


@pytest.mark.asyncio
async def test_mission_completion_partial_does_not_cap_progress(device):
    """Test that a partial mission (e.g. low battery return to dock) does not cap progress at 100%.

    Regression test for issue #58: mower returned to dock after mowing ~4% of the
    planned area but progress was shown as 100% because mark_mission_completed() was
    called unconditionally on every 4:1 event.
    """
    property_changes = []

    def property_change_callback(name, value):
        property_changes.append((name, value))

    device.register_property_callback(property_change_callback)

    # Simulate progress at 4% via pose coverage property (1:4)
    # Task bytes: percent=400 (4.00%), total=147500 centi-sqm (1475 m²), finish=6341 centi-sqm (63.41 m²)
    # percent uint16 LE: 400 = 0x90, 0x01
    # total uint24 LE: 147500 = 0xEC, 0x40, 0x02
    # finish uint24 LE: 6341 = 0xC5, 0x18, 0x00
    progress_message = {
        'method': 'properties_changed',
        'params': [{
            'siid': 1,
            'piid': 4,
            'value': [
                0xCE,
                0, 0, 0, 0, 0, 0,                                          # pose (6 bytes)
                0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,              # trace (15 bytes)
                1, 1, 0x90, 0x01, 0xEC, 0x40, 0x02, 0xC5, 0x18, 0x00,     # task (10 bytes)
                0xCE
            ]
        }]
    }
    device._handle_message(progress_message)
    assert device.mowing_progress_percent == pytest.approx(4.0, abs=0.1)

    # Simulate mission completion event (4:1) with status=3 (STATUS_INTERRUPTED) and
    # stop_reason=101 (low battery). The device sends status=INTERRUPTED when it returns
    # to dock early — is_complete uses piid 7 (status) to detect early termination.
    completion_event = {
        'method': 'event_occured',
        'params': {
            'siid': 4,
            'eiid': 1,
            'arguments': [
                {'piid': 1, 'value': 100},          # Coverage target mode (not actual %)
                {'piid': 2, 'value': 46},            # Duration minutes
                {'piid': 3, 'value': 6341},          # Actual area (centi-sqm)
                {'piid': 7, 'value': 3},             # STATUS_INTERRUPTED: mission was cut short
                {'piid': 8, 'value': 1775991797},    # Start timestamp
                {'piid': 14, 'value': 1475},         # Planned area (m²)
                {'piid': 60, 'value': 101},          # stop_reason: low battery / return to dock
            ]
        }
    }
    device._handle_message(completion_event)

    # Progress should NOT have been capped at 100% — the mower only did ~4%
    assert device.mowing_progress_percent == pytest.approx(4.0, abs=0.1)
    assert device._pose_coverage_handler._mission_completed is False

    # Mission completion event should still have been processed and notified
    completion_events = [change for change in property_changes if change[0] == "mission_completion_event"]
    assert len(completion_events) > 0


@pytest.mark.asyncio
async def test_status_change_to_mowing_resets_mission_completion(device):
    """Test that status change to mowing resets mission completion flag."""
    property_changes = []
    
    def property_change_callback(name, value):
        property_changes.append((name, value))
    
    device.register_property_callback(property_change_callback)
    
    # First, complete a mission with 96% progress
    device._pose_coverage_handler._progress_percent = 96.0
    device._pose_coverage_handler.mark_mission_completed()
    assert device.mowing_progress_percent == 100.0
    assert device._pose_coverage_handler._mission_completed is True
    
    # Now simulate status change to mowing (status code 1)
    status_message = {
        'method': 'properties_changed',
        'params': [{'siid': 2, 'piid': 1, 'value': 1}]  # Status = 1 (mowing)
    }
    
    device._handle_message(status_message)
    
    # Mission completion flag should be reset
    assert device._pose_coverage_handler._mission_completed is False
    
    # Verify status change was notified
    status_changes = [change for change in property_changes if change[0] == "status"]
    assert len(status_changes) > 0
    assert status_changes[-1][1] == 1


@pytest.mark.asyncio
async def test_start_mowing_resets_mission_completion_flag(device):
    """Test that start_mowing resets mission completion flag for new mission."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    
    # Simulate completed mission
    device._pose_coverage_handler._progress_percent = 96.0
    device._pose_coverage_handler.mark_mission_completed()
    assert device.mowing_progress_percent == 100.0
    assert device._pose_coverage_handler._mission_completed is True
    
    # Start new mowing session
    result = await device.start_mowing()
    assert result is True
    
    # Mission completion flag should be reset
    assert device._pose_coverage_handler._mission_completed is False


@pytest.mark.asyncio
async def test_full_mission_lifecycle_workflow(device):
    """Test complete mission lifecycle: start -> progress -> complete -> start new."""
    property_changes = []
    
    def property_change_callback(name, value):
        property_changes.append((name, value))
    
    device.register_property_callback(property_change_callback)
    device._cloud_device.set_connected_state(True)
    await device.connect()
    
    # Step 1: Start mowing
    await device.start_mowing()
    assert device._pose_coverage_handler._mission_completed is False
    
    # Step 2: Simulate progress updates during mowing (50%, then 96%)
    # Task layout: [region_id, task_id, percent_lo, percent_hi, total(3), finish(3)]
    progress_50 = {
        'method': 'properties_changed',
        'params': [{
            'siid': 1, 'piid': 4,
            'value': [
                0xCE,
                0, 0, 0, 0, 0, 0,                     # pose
                0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,  # trace
                0, 0, 0x88, 0x13, 0x10, 0x27, 0x00, 0x88, 0x13, 0x00,  # task: 5000=>50%, total=10000, finish=5000
                0xCE
            ]
        }]
    }
    device._handle_message(progress_50)
    assert device.mowing_progress_percent == 50.0
    
    progress_96 = {
        'method': 'properties_changed',
        'params': [{
            'siid': 1, 'piid': 4,
            'value': [
                0xCE,
                0, 0, 0, 0, 0, 0,                     # pose
                0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,  # trace
                0, 0, 0x80, 0x25, 0x10, 0x27, 0x00, 0x80, 0x25, 0x00,  # task: 9600=>96%, total=10000, finish=9600
                0xCE
            ]
        }]
    }
    device._handle_message(progress_96)
    assert device.mowing_progress_percent == 96.0
    
    # Step 3: Mission completes - receive completion event
    completion_event = {
        'method': 'event_occured',
        'params': {
            'siid': 4, 'eiid': 1,
            'arguments': [
                {'piid': 1, 'value': 96},
                {'piid': 2, 'value': 45},
                {'piid': 3, 'value': 9600},
                {'piid': 8, 'value': 1729000000},
            ]
        }
    }
    device._handle_message(completion_event)
    
    # Progress should now be capped at 100%
    assert device.mowing_progress_percent == 100.0
    assert device._pose_coverage_handler._mission_completed is True
    
    # Step 4: Status changes to docked (charging complete = 13)
    docked_message = {
        'method': 'properties_changed',
        'params': [{'siid': 2, 'piid': 1, 'value': 13}]
    }
    device._handle_message(docked_message)
    
    # Mission completion flag should still be True
    assert device._pose_coverage_handler._mission_completed is True
    
    # Step 5: Start new mission
    await device.start_mowing()
    
    # Mission completion flag should be reset
    assert device._pose_coverage_handler._mission_completed is False
    
    # Step 6: New mission progress should not be capped
    progress_30 = {
        'method': 'properties_changed',
        'params': [{
            'siid': 1, 'piid': 4,
            'value': [
                0xCE,
                0, 0, 0, 0, 0, 0,                     # pose
                0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,  # trace
                0, 0, 0xB8, 0x0B, 0x10, 0x27, 0x00, 0xB8, 0x0B, 0x00,  # task: 3000=>30%, total=10000, finish=3000
                0xCE
            ]
        }]
    }
    device._handle_message(progress_30)

    # Should show actual progress, not capped
    assert device.mowing_progress_percent == 30.0


def test_fetch_firmware_status_up_to_date(device):
    """hasNewFirmware=False means firmware is up to date (no update)."""
    device._cloud_device.set_connected_state(True)
    device._cloud_device.check_device_version_result = {
        "curVersion": "4.3.6_0550",
        "hasNewFirmware": False,
    }

    result = asyncio.get_event_loop().run_until_complete(device.fetch_firmware_status())

    assert result is True
    assert device._firmware_new_available is False
    assert device.firmware_latest_version is None


def test_fetch_firmware_status_update_available(device):
    """hasNewFirmware=True surfaces the available newVersion."""
    device._cloud_device.set_connected_state(True)
    device._cloud_device.check_device_version_result = {
        "curVersion": "4.3.6_0550",
        "newVersion": "4.3.6_0625",
        "hasNewFirmware": True,
    }

    result = asyncio.get_event_loop().run_until_complete(device.fetch_firmware_status())

    assert result is True
    assert device._firmware_new_available is True
    assert device.firmware_latest_version == "4.3.6_0625"


def test_fetch_firmware_status_clears_stale_availability(device):
    """A subsequent up-to-date response clears a previously-available update."""
    device._cloud_device.set_connected_state(True)
    device._firmware_new_available = True
    device._firmware_latest_version = "4.3.6_0625"
    device._cloud_device.check_device_version_result = {
        "curVersion": "4.3.6_0625",
        "hasNewFirmware": False,
    }

    result = asyncio.get_event_loop().run_until_complete(device.fetch_firmware_status())

    assert result is True
    assert device._firmware_new_available is False
    assert device.firmware_latest_version is None


def test_fetch_firmware_status_no_data(device):
    """A response without data should be a no-op failure."""
    device._cloud_device.set_connected_state(True)
    device._cloud_device.check_device_version_result = None

    result = asyncio.get_event_loop().run_until_complete(device.fetch_firmware_status())

    assert result is False
    assert device._firmware_new_available is False


def test_fetch_firmware_status_notifies_on_change(device):
    """A newly-available update should fire a property-change callback."""
    device._cloud_device.set_connected_state(True)
    device._cloud_device.check_device_version_result = {
        "curVersion": "4.3.6_0550",
        "newVersion": "4.3.6_0625",
        "hasNewFirmware": True,
    }

    notified: list[tuple[str, object]] = []
    device.register_property_callback(lambda name, value: notified.append((name, value)))

    asyncio.get_event_loop().run_until_complete(device.fetch_firmware_status())

    assert ("firmware_update_available", True) in notified


def test_fetch_firmware_status_keeps_release_notes_and_marks_checked(device):
    """The description of an available update is kept as its release notes."""
    device._cloud_device.set_connected_state(True)
    assert device.firmware_status_checked is False
    device._cloud_device.check_device_version_result = {
        "curVersion": "4.3.6_0625",
        "newVersion": "4.3.6_0668",
        "hasNewFirmware": True,
        "description": "  1. Improved positioning.\n  ",
    }

    asyncio.get_event_loop().run_until_complete(device.fetch_firmware_status())

    assert device.firmware_status_checked is True
    assert device.firmware_release_notes == "1. Improved positioning."

    device._cloud_device.check_device_version_result = {
        "curVersion": "4.3.6_0668",
        "hasNewFirmware": False,
        "description": "1. Improved positioning.",
    }
    asyncio.get_event_loop().run_until_complete(device.fetch_firmware_status())

    assert device.firmware_release_notes is None


def test_fetch_firmware_status_adopts_the_reported_installed_version(device):
    """curVersion replaces a stale installed version and announces it."""
    device._cloud_device.set_connected_state(True)
    device._firmware = "4.3.6_0625"
    device._cloud_device.check_device_version_result = {
        "curVersion": "4.3.6_0668",
        "hasNewFirmware": False,
    }
    notified: list[tuple[str, object]] = []
    device.register_property_callback(lambda name, value: notified.append((name, value)))

    asyncio.get_event_loop().run_until_complete(device.fetch_firmware_status())

    assert device.firmware == "4.3.6_0668"
    assert ("firmware", "4.3.6_0668") in notified


@pytest.mark.parametrize(
    ("status_code", "install_state", "progress", "in_progress", "percentage"),
    [
        (DeviceStatus.CHARGING_COMPLETE, None, None, False, None),
        (DeviceStatus.CHARGING_COMPLETE, FirmwareInstallState.UPGRADING, 40, True, 40),
        # Download progress alone shows an update under way before 1:2 does.
        (DeviceStatus.CHARGING_COMPLETE, FirmwareInstallState.IDLE, 12, True, 12),
        (DeviceStatus.UPDATING, FirmwareInstallState.IDLE, None, True, None),
        # A finished or failed update leaves its last progress value behind.
        (DeviceStatus.CHARGING_COMPLETE, FirmwareInstallState.UPGRADE_SUCCESS, 100, False, None),
        (DeviceStatus.CHARGING_COMPLETE, FirmwareInstallState.UPGRADE_FAILED, 45, False, None),
    ],
)
def test_firmware_update_in_progress(device, status_code, install_state, progress, in_progress, percentage):
    """An update runs while 1:2, 1:3 or the status say so."""
    device._status_code = status_code
    device._firmware_install_state = install_state
    device._firmware_download_progress = progress

    assert device.firmware_update_in_progress is in_progress
    assert device.firmware_update_percentage == percentage


def _ready_for_firmware_update(device):
    device._firmware_new_available = True
    device._firmware_latest_version = "4.3.6_0668"
    device._status_code = DeviceStatus.CHARGING_COMPLETE
    device._battery_percent = 80


def test_start_firmware_update_requests_it_from_the_cloud(device):
    """A docked, charged mower with an update pending gets it requested."""
    _ready_for_firmware_update(device)

    result = asyncio.get_event_loop().run_until_complete(device.start_firmware_update())

    assert result is True
    assert device._cloud_device.manual_firmware_update_calls == 1


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"_firmware_new_available": False}, "No firmware update"),
        ({"_firmware_install_state": FirmwareInstallState.UPGRADING}, "already updating"),
        ({"_online": False}, "offline"),
        ({"_status_code": DeviceStatus.MOWING}, "standby or on the charging station"),
        ({"_battery_percent": 19}, "at least 20% battery"),
    ],
)
def test_start_firmware_update_refuses_when_the_mower_cannot_update(device, change, message):
    """Nothing is requested unless the mower is at rest and charged enough."""
    _ready_for_firmware_update(device)
    for attribute, value in change.items():
        setattr(device, attribute, value)

    with pytest.raises(ValueError, match=message):
        asyncio.get_event_loop().run_until_complete(device.start_firmware_update())

    assert device._cloud_device.manual_firmware_update_calls == 0


@pytest.mark.parametrize(
    ("response", "message"),
    [
        ({"code": 10001, "msg": "device busy"}, "refused: device busy"),
        (None, "got no answer"),
        (ConnectionError("unreachable"), "unreachable"),
    ],
)
def test_start_firmware_update_reports_a_failed_request(device, response, message):
    """A request the OTA service did not accept is an error with its reason."""
    _ready_for_firmware_update(device)
    device._cloud_device.manual_firmware_update_result = response

    with pytest.raises(DreameCommandError, match=message):
        asyncio.get_event_loop().run_until_complete(device.start_firmware_update())



def _heartbeat_props(byte17: int, byte18: int, code: int = 0):
    """Build a get_properties response for property 1:1 with the given bytes."""
    value = [0] * 22
    value[17] = byte17
    value[18] = byte18
    return [{"siid": 1, "piid": 1, "code": code, "value": value}]


def test_online_defaults_to_true(device):
    """A freshly created device is considered online until a poll proves otherwise."""
    assert device.online is True


def test_update_online_status_online_from_heartbeat(device):
    """A heartbeat with an active uplink byte keeps the device online."""
    device._cloud_device.get_properties_result = _heartbeat_props(byte17=1, byte18=0)
    result = asyncio.get_event_loop().run_until_complete(device.async_update_online_status())
    assert result is True
    assert device.online is True


def test_update_online_status_online_from_high_bit(device):
    """Byte 18 with its high bit set also indicates an online device."""
    device._cloud_device.get_properties_result = _heartbeat_props(byte17=0, byte18=128)
    result = asyncio.get_event_loop().run_until_complete(device.async_update_online_status())
    assert result is True
    assert device.online is True


def test_update_online_status_offline_when_bytes_clear(device):
    """Stale connectivity bytes mark the device offline and notify listeners."""
    notified: list[tuple[str, object]] = []
    device.register_property_callback(lambda name, value: notified.append((name, value)))

    device._cloud_device.get_properties_result = _heartbeat_props(byte17=0, byte18=0)
    result = _run_online_polls(device, ONLINE_OFFLINE_DEBOUNCE_POLLS)

    assert result is False
    assert device.online is False
    assert ("online", False) in notified


def test_update_online_status_offline_when_call_fails(device):
    """Repeated cloud failures (device offline) flip the device offline."""
    device._cloud_device.get_properties_result = TimeoutError("Device offline")
    result = _run_online_polls(device, ONLINE_OFFLINE_DEBOUNCE_POLLS)
    assert result is False
    assert device.online is False


def test_update_online_status_offline_is_debounced(device):
    """A single offline poll must not flip the device offline (debounce)."""
    notified: list[tuple[str, object]] = []
    device.register_property_callback(lambda name, value: notified.append((name, value)))

    device._cloud_device.get_properties_result = _heartbeat_props(byte17=0, byte18=0)

    # Fewer than the debounce threshold: still considered online.
    for _ in range(ONLINE_OFFLINE_DEBOUNCE_POLLS - 1):
        result = asyncio.get_event_loop().run_until_complete(
            device.async_update_online_status()
        )
        assert result is False
        assert device.online is True

    # The threshold-th consecutive offline poll finally flips it offline.
    result = asyncio.get_event_loop().run_until_complete(
        device.async_update_online_status()
    )
    assert result is False
    assert device.online is False
    assert ("online", False) in notified


def test_update_online_status_debounce_resets_on_online(device):
    """An intervening online poll resets the debounce so the count restarts."""
    # Rack up offline polls just short of the threshold.
    device._cloud_device.get_properties_result = _heartbeat_props(byte17=0, byte18=0)
    for _ in range(ONLINE_OFFLINE_DEBOUNCE_POLLS - 1):
        asyncio.get_event_loop().run_until_complete(device.async_update_online_status())
    assert device.online is True

    # A single online heartbeat clears the accumulated offline count.
    device._cloud_device.get_properties_result = _heartbeat_props(byte17=1, byte18=0)
    asyncio.get_event_loop().run_until_complete(device.async_update_online_status())
    assert device.online is True

    # One more offline poll must not be enough on its own to flip offline.
    device._cloud_device.get_properties_result = _heartbeat_props(byte17=0, byte18=0)
    asyncio.get_event_loop().run_until_complete(device.async_update_online_status())
    assert device.online is True


def test_incoming_message_restores_online(device):
    """Any inbound MQTT message immediately marks the device back online."""
    device._online = False
    notified: list[tuple[str, object]] = []
    device.register_property_callback(lambda name, value: notified.append((name, value)))

    device._handle_message({"method": "properties_changed", "params": []})

    assert device.online is True
    assert ("online", True) in notified


class _FakeTimer:
    """Stand-in for threading.Timer that only fires when told to."""

    instances: list["_FakeTimer"] = []

    def __init__(self, interval, function):
        self.interval = interval
        self.function = function
        self.cancelled = False
        self.daemon = False
        _FakeTimer.instances.append(self)

    def start(self):
        pass

    def cancel(self):
        self.cancelled = True


@pytest.fixture
def fake_timer():
    """Replace the transport grace timer with a manually fired one."""
    _FakeTimer.instances = []
    with patch(
        "custom_components.dreame_mower.dreame.device.threading.Timer", _FakeTimer
    ):
        yield _FakeTimer


def test_transport_drop_within_grace_stays_connected(device, fake_timer, caplog):
    """A transport drop followed by a quick reconnect never reports disconnected."""
    notified: list[tuple[str, object]] = []
    device.register_property_callback(lambda name, value: notified.append((name, value)))
    device._cloud_device.set_connected_state(True)

    device._cloud_device.set_connected_state(False)
    with caplog.at_level(logging.WARNING):
        device._handle_disconnected()
        # Still within the grace period: reported connected, nothing notified.
        assert device.connected is True
        assert ("connected", False) not in notified

        device._cloud_device.set_connected_state(True)
        device._handle_connected()

    assert fake_timer.instances[0].cancelled is True
    assert device.connected is True
    assert ("connected", False) not in notified
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


def test_transport_drop_past_grace_reports_disconnected(device, fake_timer, caplog):
    """A drop that outlasts the grace period is reported once, with one warning."""
    notified: list[tuple[str, object]] = []
    device.register_property_callback(lambda name, value: notified.append((name, value)))
    device._cloud_device.set_connected_state(True)

    device._cloud_device.set_connected_state(False)
    with caplog.at_level(logging.WARNING):
        device._handle_disconnected()
        timer = fake_timer.instances[0]
        assert timer.interval == TRANSPORT_DISCONNECT_GRACE_SECONDS
        timer.function()

    assert device.connected is False
    assert notified.count(("connected", False)) == 1
    warnings = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert len(warnings) == 1
    assert "Cloud device disconnected" in warnings[0].getMessage()


def test_transport_grace_expires_by_clock(device, fake_timer):
    """The connected property itself stops covering the drop once the grace has run."""
    device._cloud_device.set_connected_state(False)
    with patch(
        "custom_components.dreame_mower.dreame.device.time.monotonic",
        side_effect=[1000.0, 1000.0 + TRANSPORT_DISCONNECT_GRACE_SECONDS + 1],
    ):
        device._handle_disconnected()
        assert device.connected is False


def test_transport_grace_timer_ignored_after_reconnect(device, fake_timer):
    """A grace timer that fires after the link came back reports nothing."""
    notified: list[tuple[str, object]] = []
    device.register_property_callback(lambda name, value: notified.append((name, value)))

    device._cloud_device.set_connected_state(False)
    device._handle_disconnected()
    device._cloud_device.set_connected_state(True)
    fake_timer.instances[0].function()

    assert device.connected is True
    assert ("connected", False) not in notified


@pytest.mark.asyncio
async def test_disconnect_cancels_transport_grace(device, fake_timer):
    """An explicit disconnect drops the grace and reports disconnected at once."""
    device._cloud_device.set_connected_state(False)
    device._handle_disconnected()

    await device.disconnect()

    assert fake_timer.instances[0].cancelled is True
    assert device.connected is False


# A full mowing preference record as reported for a map-wide (area 0) entry.
# Slot 4 carries the cutting height in millimeters, so this record is 6 cm.
_MOWING_PREFERENCE_RECORD = [3, 0, 0, 1, 60, 0, 180, 1, 0, 1, 1, 1, 1, 20, 20, 7, 1]


def _mowing_preference_responder(record=None, *, reject_full_record=False):
    """Build an action responder that serves mowing preference reads and writes."""
    served_record = list(_MOWING_PREFERENCE_RECORD if record is None else record)
    writes: list[list[int]] = []

    def responder(siid, aiid, parameters, retry_count):
        payload = parameters[0]
        if payload["m"] == "g":
            return {"code": 0, "out": [{"r": 0, "d": list(served_record)}]}

        writes.append(list(payload["d"]))
        if reject_full_record and len(writes) == 1:
            return {"code": 0, "out": [{"r": -3}]}
        return {"code": 0, "out": [{"r": 0}]}

    return responder, writes


def _load_two_map_vector_map(device):
    """Attach a two-map vector map and make map 1 the current map."""
    device._vector_map = SimpleNamespace(
        available_maps=[
            SimpleNamespace(map_id=1, map_index=0, name="Front", total_area=25.0),
            SimpleNamespace(map_id=2, map_index=1, name="Back", total_area=30.5),
        ]
    )
    device._current_map_id = 1


@pytest.mark.asyncio
async def test_refresh_cutting_height_reads_the_map_wide_record(device):
    """Reading the height should query area 0 of the current map's record."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    _load_two_map_vector_map(device)
    device._cloud_device.action_result, _ = _mowing_preference_responder()

    height = await device.refresh_cutting_height()

    assert height == 6.0
    assert device.cutting_height == 6.0
    _, _, parameters, _ = device._cloud_device.action_calls[0]
    assert parameters == [{"m": "g", "t": "PRE", "d": {"idx": 0, "region": 0}}]


@pytest.mark.asyncio
async def test_set_cutting_height_writes_back_the_record_with_only_the_height_changed(device):
    """Setting the height must preserve every other slot of the record."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    _load_two_map_vector_map(device)
    device._cloud_device.action_result, writes = _mowing_preference_responder()

    result = await device.set_cutting_height(4.5)

    assert result is True
    assert len(writes) == 1
    expected_record = list(_MOWING_PREFERENCE_RECORD)
    expected_record[0] = 0  # version is zeroed on write
    expected_record[1] = 0  # map index of map ID 1
    expected_record[2] = 0  # map-wide area ID
    expected_record[4] = 45
    assert writes[0] == expected_record
    assert device.cutting_height == 4.5


@pytest.mark.asyncio
async def test_set_cutting_height_targets_the_requested_map(device):
    """An explicit map ID should address that map without touching the cached height."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    _load_two_map_vector_map(device)
    device._cloud_device.action_result, writes = _mowing_preference_responder()

    result = await device.set_cutting_height(7, map_id=2)

    assert result is True
    _, _, read_parameters, _ = device._cloud_device.action_calls[0]
    assert read_parameters == [{"m": "g", "t": "PRE", "d": {"idx": 1, "region": 0}}]
    assert writes[0][1] == 1
    assert writes[0][4] == 70
    assert device.cutting_height is None


@pytest.mark.asyncio
async def test_set_cutting_height_retries_with_the_short_record(device):
    """A record the firmware rejects should be retried without its trailing slots."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    _load_two_map_vector_map(device)
    device._cloud_device.action_result, writes = _mowing_preference_responder(reject_full_record=True)

    result = await device.set_cutting_height(5)

    assert result is True
    assert len(writes) == 2
    assert len(writes[0]) == 17
    assert writes[1] == writes[0][:16]
    assert device.cutting_height == 5.0


@pytest.mark.asyncio
async def test_set_cutting_height_fails_when_the_record_cannot_be_read(device):
    """Without the current record there is nothing safe to write back."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    _load_two_map_vector_map(device)
    device._cloud_device.action_result = {"code": 0, "out": [{"r": -1}]}

    result = await device.set_cutting_height(5)

    assert result is False
    assert len(device._cloud_device.action_calls) == 1
    assert device.cutting_height is None


@pytest.mark.asyncio
async def test_set_cutting_height_rejects_heights_outside_the_supported_range(device):
    """Heights the protocol cannot carry should be rejected before any request."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    _load_two_map_vector_map(device)
    device._cloud_device.action_result, _ = _mowing_preference_responder()

    with pytest.raises(ValueError):
        await device.set_cutting_height(2.5)
    with pytest.raises(ValueError):
        await device.set_cutting_height(12)

    assert len(device._cloud_device.action_calls) == 0


@pytest.mark.asyncio
async def test_set_cutting_height_rejects_unknown_map_ids(device):
    """An unknown map ID should be rejected instead of writing to another map."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    _load_two_map_vector_map(device)
    device._cloud_device.action_result, _ = _mowing_preference_responder()

    result = await device.set_cutting_height(5, map_id=9)

    assert result is False
    assert len(device._cloud_device.action_calls) == 0


@pytest.mark.asyncio
async def test_set_cutting_height_snaps_to_half_centimeter_steps(device):
    """Heights between steps should snap to the nearest settable value."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    _load_two_map_vector_map(device)
    device._cloud_device.action_result, writes = _mowing_preference_responder()

    result = await device.set_cutting_height(5.3)

    assert result is True
    assert writes[0][4] == 55
    assert device.cutting_height == 5.5


@pytest.mark.asyncio
async def test_cutting_height_change_notifies_property_callbacks(device):
    """A changed height should be pushed to registered property callbacks."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    _load_two_map_vector_map(device)
    device._cloud_device.action_result, _ = _mowing_preference_responder()
    notified = []
    device.register_property_callback(lambda name, value: notified.append((name, value)))

    await device.refresh_cutting_height()

    assert ("cutting_height", 6.0) in notified


def _preference_responder(
    *,
    mode=0,
    configured_area_ids=(0,),
    records=None,
    reject_full_record=False,
    reject_area_ids=(),
):
    """Build an action responder that serves the full preference protocol.

    Reads of an area without a record fail the way the device reports a missing
    record, and writes are collected so tests can assert on them.
    """
    stored_records = {0: list(_MOWING_PREFERENCE_RECORD)}
    stored_records.update({int(k): list(v) for k, v in (records or {}).items()})
    available_area_ids = set(configured_area_ids)
    calls: dict[str, list] = {"writes": [], "modes": []}

    def responder(siid, aiid, parameters, retry_count):
        payload = parameters[0]
        if payload.get("t") not in ("PRE", "PREI", "PREP"):
            return {"code": 0, "out": [{"r": 0}]}

        if payload["t"] == "PREI":
            return {
                "code": 0,
                "out": [{"r": 0, "d": {"type": mode, "ver": [[area_id, 1] for area_id in sorted(available_area_ids)]}}],
            }

        if payload["t"] == "PREP":
            calls["modes"].append(payload["d"])
            return {"code": 0, "out": [{"r": 0}]}

        if payload["m"] == "g":
            area_id = payload["d"]["region"]
            if area_id not in available_area_ids:
                return {"code": 0, "out": [{"r": -1}]}
            return {"code": 0, "out": [{"r": 0, "d": list(stored_records[area_id])}]}

        record = list(payload["d"])
        calls["writes"].append(record)
        if reject_full_record and len(calls["writes"]) == 1:
            return {"code": 0, "out": [{"r": -3}]}
        if record[2] in reject_area_ids:
            return {"code": 0, "out": [{"r": -1}]}
        stored_records[record[2]] = record
        available_area_ids.add(record[2])
        return {"code": 0, "out": [{"r": 0}]}

    return responder, calls


def _load_zoned_vector_map(device):
    """Attach a vector map with two maps, the current one carrying three zones."""
    device._vector_map = SimpleNamespace(
        available_maps=[
            SimpleNamespace(map_id=1, map_index=0, name="Front", total_area=25.0),
            SimpleNamespace(map_id=2, map_index=1, name="Back", total_area=30.5),
        ],
        zones=[
            SimpleNamespace(zone_id=1, name="Lawn", area=12.5),
            SimpleNamespace(zone_id=2, name="Orchard", area=8.0),
            SimpleNamespace(zone_id=3, name="Slope", area=5.0),
        ],
    )
    device._current_map_id = 1


@pytest.mark.asyncio
async def test_set_zone_cutting_height_writes_a_record_for_that_zone(device):
    """A zone height should be written to the zone's own record."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    _load_zoned_vector_map(device)
    device._cloud_device.action_result, calls = _preference_responder()

    result = await device.set_cutting_height(4.0, zone_id=2)

    assert result is True
    zone_write = next(write for write in calls["writes"] if write[2] == 2)
    assert zone_write[4] == 40
    assert zone_write[1] == 0  # map index of the current map
    assert device.zone_cutting_heights == {2: 4.0}
    assert device.cutting_height is None


@pytest.mark.asyncio
async def test_set_zone_cutting_height_starts_from_the_zone_record_when_it_exists(device):
    """An existing zone record must be preserved rather than replaced wholesale."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    _load_zoned_vector_map(device)
    zone_record = list(_MOWING_PREFERENCE_RECORD)
    zone_record[3] = 0  # a zone-specific efficiency mode
    zone_record[13] = 5  # a zone-specific obstacle setting
    device._cloud_device.action_result, calls = _preference_responder(
        mode=1,
        configured_area_ids=(0, 2),
        records={2: zone_record},
    )

    result = await device.set_cutting_height(6.5, zone_id=2)

    assert result is True
    assert len(calls["writes"]) == 1
    assert calls["writes"][0][3] == 0
    assert calls["writes"][0][13] == 5
    assert calls["writes"][0][4] == 65


@pytest.mark.asyncio
async def test_set_zone_cutting_height_switches_the_map_to_per_zone_preferences(device):
    """A zone height has no effect while the map applies its map-wide record."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    _load_zoned_vector_map(device)
    device._cloud_device.action_result, calls = _preference_responder(mode=0)

    result = await device.set_cutting_height(4.0, zone_id=2)

    assert result is True
    assert calls["modes"] == [{"idx": 0, "value": 1}]
    assert device.mowing_preference_mode == MowingPreferenceMode.PER_ZONE


@pytest.mark.asyncio
async def test_switching_to_per_zone_preferences_seeds_untouched_zones(device):
    """Zones without a record of their own must keep the map-wide settings."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    _load_zoned_vector_map(device)
    device._cloud_device.action_result, calls = _preference_responder(mode=0)

    await device.set_cutting_height(4.0, zone_id=2)

    seeded_area_ids = {write[2] for write in calls["writes"]}
    assert seeded_area_ids == {1, 2, 3}
    for write in calls["writes"]:
        if write[2] == 2:
            continue
        assert write[4] == _MOWING_PREFERENCE_RECORD[4]


@pytest.mark.asyncio
async def test_set_zone_cutting_height_leaves_an_already_per_zone_map_alone(device):
    """A map already using its per-zone records needs no mode change or seeding."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    _load_zoned_vector_map(device)
    device._cloud_device.action_result, calls = _preference_responder(mode=1)

    result = await device.set_cutting_height(4.0, zone_id=2)

    assert result is True
    assert calls["modes"] == []
    assert [write[2] for write in calls["writes"]] == [2]


@pytest.mark.asyncio
async def test_set_zone_cutting_height_rejects_unknown_zone_ids(device):
    """An unknown zone should be rejected instead of creating a stray record."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    _load_zoned_vector_map(device)
    device._cloud_device.action_result, calls = _preference_responder()

    result = await device.set_cutting_height(4.0, zone_id=9)

    assert result is False
    assert calls["writes"] == []


@pytest.mark.asyncio
async def test_refresh_zone_cutting_heights_reads_every_configured_zone(device):
    """Reading should report the height of each zone that has its own record."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    _load_zoned_vector_map(device)
    zone_one = list(_MOWING_PREFERENCE_RECORD)
    zone_one[4] = 35
    zone_three = list(_MOWING_PREFERENCE_RECORD)
    zone_three[4] = 70
    device._cloud_device.action_result, _ = _preference_responder(
        mode=1,
        configured_area_ids=(0, 1, 3),
        records={1: zone_one, 3: zone_three},
    )

    zone_heights = await device.refresh_zone_cutting_heights()

    assert zone_heights == {1: 3.5, 3: 7.0}
    assert device.zone_cutting_heights == {1: 3.5, 3: 7.0}
    assert device.mowing_preference_mode == MowingPreferenceMode.PER_ZONE


@pytest.mark.asyncio
async def test_set_mowing_direction_writes_the_angle_and_the_mode(device):
    """The direction lives in two slots of the same record."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    _load_two_map_vector_map(device)
    device._cloud_device.action_result, writes = _mowing_preference_responder()

    result = await device.set_mowing_direction(
        angle_degrees=45,
        mode=MowingDirectionMode.CRISSCROSS,
    )

    assert result is True
    assert len(writes) == 1
    assert writes[0][5] == MowingDirectionMode.CRISSCROSS
    assert writes[0][6] == 45


@pytest.mark.asyncio
async def test_set_mowing_direction_keeps_the_part_that_was_not_named(device):
    """Setting only the angle leaves the mode as the mower holds it."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    _load_two_map_vector_map(device)
    device._cloud_device.action_result, writes = _mowing_preference_responder()

    await device.set_mowing_direction(angle_degrees=90)

    assert writes[0][5] == _MOWING_PREFERENCE_RECORD[5]
    assert writes[0][6] == 90


@pytest.mark.asyncio
@pytest.mark.parametrize("requested,written", [
    (0, 0),
    (179, 179),
    (180, 0),      # half a turn on is the same set of lanes
    (200, 20),
    (-20, 160),
    (44.6, 45),    # the mower keeps whole degrees
])
async def test_set_mowing_direction_folds_the_angle_into_half_a_turn(device, requested, written):
    """A direction is a line, so every angle names one within half a turn."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    _load_two_map_vector_map(device)
    device._cloud_device.action_result, writes = _mowing_preference_responder()

    assert await device.set_mowing_direction(angle_degrees=requested) is True

    assert writes[0][6] == written


@pytest.mark.asyncio
async def test_set_mowing_direction_without_a_change_writes_nothing(device):
    """A call that names neither part has nothing to write."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    _load_two_map_vector_map(device)
    device._cloud_device.action_result, writes = _mowing_preference_responder()

    assert await device.set_mowing_direction() is True
    assert writes == []


@pytest.mark.asyncio
async def test_refresh_mowing_direction_reads_it_from_the_record(device):
    """The direction is read out of the same record as the other settings."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    _load_two_map_vector_map(device)
    record = list(_MOWING_PREFERENCE_RECORD)
    record[5] = MowingDirectionMode.CHEQUERBOARD
    record[6] = 200
    device._cloud_device.action_result, _ = _mowing_preference_responder(record)

    direction = await device.refresh_mowing_direction()

    assert direction == {"mode": MowingDirectionMode.CHEQUERBOARD, "angle": 20}
    assert device.mowing_direction == direction


@pytest.mark.asyncio
async def test_a_map_wide_mowing_direction_reaches_every_zone_of_a_per_zone_map(device):
    """A map reading its per-zone records only follows a map-wide direction per zone."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    _load_zoned_vector_map(device)
    device._cloud_device.action_result, calls = _preference_responder(mode=1)

    assert await device.set_mowing_direction(angle_degrees=30) is True

    assert [write[2] for write in calls["writes"]] == [0, 1, 2, 3]
    for write in calls["writes"]:
        assert write[6] == 30


@pytest.mark.asyncio
async def test_map_wide_edge_settings_reach_every_zone_of_a_per_zone_map(device):
    """A map reading its per-zone records only follows a map-wide change per zone."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    _load_zoned_vector_map(device)
    device._cloud_device.action_result, calls = _preference_responder(mode=1)

    result = await device.set_edge_mowing_settings(blade_offset=True)

    assert result is True
    # The map-wide record first, then every zone, including the ones the device
    # held no record of its own for.
    assert [write[2] for write in calls["writes"]] == [0, 1, 2, 3]
    for write in calls["writes"]:
        assert write[10] == 1  # blade offset on
        assert write[11] == 2  # the offset disc needs a second lap
    # The change belongs to one setting, so the map keeps following its zones.
    assert calls["modes"] == []


@pytest.mark.asyncio
async def test_map_wide_edge_settings_leave_the_other_zone_settings_alone(device):
    """Only the slots of the change may differ from what a zone had."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    _load_zoned_vector_map(device)
    zone_two = list(_MOWING_PREFERENCE_RECORD)
    zone_two[4] = 35  # its own cutting height
    device._cloud_device.action_result, calls = _preference_responder(
        mode=1,
        configured_area_ids=(0, 2),
        records={2: zone_two},
    )

    assert await device.set_edge_mowing_settings(auto=False) is True

    zone_two_write = next(write for write in calls["writes"] if write[2] == 2)
    assert zone_two_write[7] == 0  # automatic edge mowing off, as asked
    assert zone_two_write[4] == 35  # the zone keeps the height it had


@pytest.mark.asyncio
async def test_map_wide_edge_settings_stay_map_wide_on_a_map_wide_map(device):
    """A map that reads its map-wide record needs that one write and no more."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    _load_zoned_vector_map(device)
    device._cloud_device.action_result, calls = _preference_responder(mode=0)

    assert await device.set_edge_mowing_settings(blade_offset=True) is True

    assert [write[2] for write in calls["writes"]] == [0]


@pytest.mark.asyncio
async def test_map_wide_edge_settings_report_a_zone_that_refused(device):
    """A change that only reached part of the map must not pass as done."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    _load_zoned_vector_map(device)
    device._cloud_device.action_result, calls = _preference_responder(
        mode=1,
        reject_area_ids=(2,),
    )

    assert await device.set_edge_mowing_settings(blade_offset=True) is False

    # The zones after the one that refused are still attempted.
    assert [write[2] for write in calls["writes"]] == [0, 1, 2, 3]


@pytest.mark.asyncio
async def test_a_zone_edge_settings_write_touches_only_that_zone(device):
    """Naming a zone still changes that zone alone."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    _load_zoned_vector_map(device)
    device._cloud_device.action_result, calls = _preference_responder(mode=1)

    assert await device.set_edge_mowing_settings(blade_offset=True, zone_id=2) is True

    assert [write[2] for write in calls["writes"]] == [2]


@pytest.mark.asyncio
async def test_set_mowing_preference_mode_switches_back_to_the_map_wide_record(device):
    """Switching back should send the mode command and cache the new mode."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    _load_zoned_vector_map(device)
    device._cloud_device.action_result, calls = _preference_responder(mode=1)

    result = await device.set_mowing_preference_mode(MowingPreferenceMode.MAP_WIDE)

    assert result is True
    assert calls["modes"] == [{"idx": 0, "value": 0}]
    assert device.mowing_preference_mode == MowingPreferenceMode.MAP_WIDE


@pytest.mark.asyncio
async def test_switching_the_current_map_drops_the_cached_heights(device):
    """The cached heights describe one map, so a map switch must clear them."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    _load_zoned_vector_map(device)
    device._cloud_device.action_result, _ = _preference_responder(mode=1)
    await device.refresh_cutting_height()
    await device.set_cutting_height(4.0, zone_id=2)
    assert device.cutting_height is not None
    assert device.zone_cutting_heights

    with patch("custom_components.dreame_mower.dreame.device.MAP_SWITCH_VERIFY_DELAY_SECONDS", 0):
        await device.set_current_map(2)

    assert device.cutting_height is None
    assert device.zone_cutting_heights == {}
    assert device.mowing_preference_mode is None
    assert device.mowing_settings == {}


def _load_multi_zone_vector_map(device):
    """Attach geometry where each map carries its own distinct set of zones."""
    map_one = SimpleNamespace(zones=[SimpleNamespace(zone_id=1, name="Lawn", area=12.5)])
    map_two = SimpleNamespace(zones=[SimpleNamespace(zone_id=7, name="Cellar", area=4.0)])
    device._vector_map = SimpleNamespace(
        available_maps=[
            SimpleNamespace(map_id=1, map_index=0, name="Front", total_area=25.0),
            SimpleNamespace(map_id=2, map_index=1, name="Back", total_area=30.5),
        ],
        zones=map_one.zones,
        maps={1: map_one, 2: map_two},
    )
    device._current_map_id = 1


@pytest.mark.asyncio
async def test_set_zone_cutting_height_validates_against_the_targeted_map(device):
    """Zone validation must use the target map's zones, not the active map's."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    _load_multi_zone_vector_map(device)
    device._cloud_device.action_result, calls = _preference_responder(mode=1)

    assert await device.set_cutting_height(4.0, map_id=2, zone_id=7) is True
    assert [write[2] for write in calls["writes"]] == [7]
    assert calls["writes"][0][1] == 1  # map index of map ID 2

    # Zone 1 exists on the active map but not on map 2.
    assert await device.set_cutting_height(4.0, map_id=2, zone_id=1) is False
    assert len(calls["writes"]) == 1


@pytest.mark.asyncio
async def test_set_zone_cutting_height_defers_when_the_map_geometry_is_unknown(device):
    """Without geometry for a map the device has to be the one to reject the zone."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    _load_multi_zone_vector_map(device)
    del device._vector_map.maps[2]
    device._cloud_device.action_result, calls = _preference_responder(mode=1)

    assert await device.set_cutting_height(4.0, map_id=2, zone_id=99) is True
    assert [write[2] for write in calls["writes"]] == [99]


@pytest.mark.asyncio
async def test_refresh_reads_the_edge_mowing_settings_from_the_same_record(device):
    """The heights and the edge settings share a record, so one read serves both."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    _load_two_map_vector_map(device)
    record = list(_MOWING_PREFERENCE_RECORD)
    record[7] = 0  # automatic edge mowing off
    record[10] = 1  # blade offset on
    record[16] = 0  # safe edge mowing off
    device._cloud_device.action_result, _ = _mowing_preference_responder(record)

    assert await device.refresh_mowing_preferences() is True

    assert device.edge_mowing_settings == {
        "edge_mowing_auto": False,
        "edge_blade_offset": True,
        "edge_mowing_safe": False,
    }
    assert device.cutting_height == 6.0
    assert len(device._cloud_device.action_calls) == 1


@pytest.mark.asyncio
async def test_set_edge_mowing_settings_only_changes_the_requested_slots(device):
    """Every other mowing setting must be written back as the device reported it."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    _load_two_map_vector_map(device)
    device._cloud_device.action_result, writes = _mowing_preference_responder()

    result = await device.set_edge_mowing_settings(safe=False)

    assert result is True
    expected_record = list(_MOWING_PREFERENCE_RECORD)
    expected_record[0] = 0  # version is zeroed on write
    expected_record[1] = 0  # map index of map ID 1
    expected_record[2] = 0  # map-wide area ID
    expected_record[16] = 0
    assert writes[0] == expected_record
    assert device.edge_mowing_settings["edge_mowing_safe"] is False


@pytest.mark.asyncio
async def test_set_edge_mowing_settings_writes_several_settings_at_once(device):
    """One call should cost one write, not one per setting."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    _load_two_map_vector_map(device)
    device._cloud_device.action_result, writes = _mowing_preference_responder()

    result = await device.set_edge_mowing_settings(auto=False, safe=False)

    assert result is True
    assert len(writes) == 1
    assert writes[0][7] == 0
    assert writes[0][16] == 0


@pytest.mark.asyncio
async def test_enabling_the_blade_offset_raises_a_single_edge_lap(device):
    """The offset disc needs more than one lap along the edge to cover it."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    _load_two_map_vector_map(device)
    record = list(_MOWING_PREFERENCE_RECORD)
    record[10] = 0
    record[11] = 1
    device._cloud_device.action_result, writes = _mowing_preference_responder(record)

    assert await device.set_edge_mowing_settings(blade_offset=True) is True

    assert writes[0][10] == 1
    assert writes[0][11] == 2


@pytest.mark.asyncio
async def test_enabling_the_blade_offset_keeps_a_higher_lap_count(device):
    """A lap count the mower already accepts must not be lowered."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    _load_two_map_vector_map(device)
    record = list(_MOWING_PREFERENCE_RECORD)
    record[11] = 3
    device._cloud_device.action_result, writes = _mowing_preference_responder(record)

    assert await device.set_edge_mowing_settings(blade_offset=True) is True

    assert writes[0][11] == 3


@pytest.mark.asyncio
async def test_safe_edge_mowing_is_absent_from_a_record_that_predates_it(device):
    """A short record means the firmware has no such setting, not that it is off."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    _load_two_map_vector_map(device)
    device._cloud_device.action_result, _ = _mowing_preference_responder(
        _MOWING_PREFERENCE_RECORD[:16]
    )

    assert await device.refresh_mowing_preferences() is True

    settings = device.edge_mowing_settings
    assert settings is not None
    assert "edge_mowing_safe" not in settings
    assert settings["edge_mowing_auto"] is True


@pytest.mark.asyncio
async def test_setting_safe_edge_mowing_is_rejected_without_the_slot(device):
    """A record without the slot cannot carry the setting, so the call must say so."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    _load_two_map_vector_map(device)
    device._cloud_device.action_result, writes = _mowing_preference_responder(
        _MOWING_PREFERENCE_RECORD[:16]
    )

    with pytest.raises(ValueError, match="safe edge mowing"):
        await device.set_edge_mowing_settings(safe=False)

    assert writes == []


@pytest.mark.asyncio
async def test_a_rejected_safe_edge_write_is_not_retried_without_the_setting(device):
    """The shorter record the device falls back to would drop the change itself."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    _load_two_map_vector_map(device)
    device._cloud_device.action_result, writes = _mowing_preference_responder(
        reject_full_record=True
    )

    result = await device.set_edge_mowing_settings(safe=False)

    assert result is False
    assert len(writes) == 1
    assert device.edge_mowing_settings is None


@pytest.mark.asyncio
async def test_set_zone_edge_mowing_settings_writes_a_record_for_that_zone(device):
    """A zone's edge settings should be written to the zone's own record."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    _load_zoned_vector_map(device)
    device._cloud_device.action_result, calls = _preference_responder(mode=1)

    result = await device.set_edge_mowing_settings(safe=False, zone_id=2)

    assert result is True
    assert [write[2] for write in calls["writes"]] == [2]
    assert calls["writes"][0][16] == 0
    assert device.zone_edge_mowing_settings[2]["edge_mowing_safe"] is False
    assert device.edge_mowing_settings is None


@pytest.mark.asyncio
async def test_set_zone_edge_mowing_settings_switches_the_map_to_per_zone_records(device):
    """A zone's settings have no effect while the map applies its map-wide record."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    _load_zoned_vector_map(device)
    device._cloud_device.action_result, calls = _preference_responder(mode=0)

    result = await device.set_edge_mowing_settings(auto=False, zone_id=2)

    assert result is True
    assert calls["modes"] == [{"idx": 0, "value": 1}]
    assert device.mowing_preference_mode == MowingPreferenceMode.PER_ZONE


@pytest.mark.asyncio
async def test_refresh_zone_mowing_preferences_reports_the_edge_settings_per_zone(device):
    """Each zone that keeps its own record reports its own edge settings."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    _load_zoned_vector_map(device)
    zone_one = list(_MOWING_PREFERENCE_RECORD)
    zone_one[16] = 0
    device._cloud_device.action_result, _ = _preference_responder(
        mode=1,
        configured_area_ids=(0, 1, 3),
        records={1: zone_one, 3: list(_MOWING_PREFERENCE_RECORD)},
    )

    await device.refresh_zone_mowing_preferences()

    assert device.zone_edge_mowing_settings[1]["edge_mowing_safe"] is False
    assert device.zone_edge_mowing_settings[3]["edge_mowing_safe"] is True


@pytest.mark.asyncio
async def test_edge_mowing_change_notifies_property_callbacks(device):
    """Changed settings should be pushed to registered property callbacks."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    _load_two_map_vector_map(device)
    device._cloud_device.action_result, _ = _mowing_preference_responder()
    notified = []
    device.register_property_callback(lambda name, value: notified.append((name, value)))

    await device.set_edge_mowing_settings(auto=False)

    assert ("edge_mowing_settings", {
        "edge_mowing_auto": False,
        "edge_blade_offset": True,
        "edge_mowing_safe": True,
    }) in notified


@pytest.mark.asyncio
async def test_set_edge_mowing_settings_without_a_change_writes_nothing(device):
    """A call that states no setting has nothing to write."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    _load_two_map_vector_map(device)
    device._cloud_device.action_result, writes = _mowing_preference_responder()

    assert await device.set_edge_mowing_settings() is True
    assert writes == []
    assert device._cloud_device.action_calls == []


# The settings record as the device reports it; only the keys under test matter.
_DEVICE_SETTINGS = {
    "ATA": [0, 0, 1],
    "BAT": [15, 95, 1, 0, 660, 1080],
    "DND": [0, 1080, 480],
    "VOL": 10,
    "WRP": [1, 8, 0],
}


def _settings_responder(settings=None):
    """Build an action responder serving the settings record and its writes."""
    served_settings = dict(_DEVICE_SETTINGS if settings is None else settings)
    writes: list[dict] = []

    def responder(siid, aiid, parameters, retry_count):
        payload = parameters[0]
        if payload["m"] == "g":
            return {"code": 0, "out": [{"r": 0, "d": dict(served_settings)}]}

        writes.append(payload["d"])
        enabled, start, end = payload["d"]["value"]
        record = list(served_settings["BAT"])
        record[3:6] = [enabled, start, end]
        served_settings["BAT"] = record
        return {"code": 0, "out": [{"r": 0, "d": {"type": "charging", "value": list(record)}}]}

    return responder, writes


@pytest.mark.asyncio
async def test_get_device_settings_returns_the_whole_record(device):
    """The settings getter should hand back every key the device reports."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    device._cloud_device.action_result, _ = _settings_responder()

    settings = await device.get_device_settings()

    assert settings == _DEVICE_SETTINGS
    _, _, parameters, _ = device._cloud_device.action_calls[0]
    assert parameters == [{"m": "g", "t": "CFG"}]


@pytest.mark.asyncio
async def test_get_charging_settings_decodes_the_battery_record(device):
    """The battery record carries the thresholds and the custom charging period."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    device._cloud_device.action_result, _ = _settings_responder()

    settings = await device.get_charging_settings()

    assert settings == {
        "recharge_battery_level": 15,
        "resume_battery_level": 95,
        "resume_after_charging": True,
        "charging_period_enabled": False,
        "charging_period_start_minutes": 660,
        "charging_period_end_minutes": 1080,
        "raw": [15, 95, 1, 0, 660, 1080],
    }


@pytest.mark.asyncio
async def test_a_battery_record_with_an_empty_extra_slot_is_read(device, caplog):
    """Some models send eleven slots, one of them an empty string, past the six in use."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    device._cloud_device.action_result, _ = _settings_responder(
        {"BAT": [15, 90, 1, 0, 1080, 480, 1, 100, "", 0, 0]}
    )

    settings = await device.get_charging_settings()

    assert settings is not None
    assert settings["recharge_battery_level"] == 15
    assert settings["resume_battery_level"] == 90
    assert settings["resume_after_charging"] is True
    assert settings["charging_period_enabled"] is False
    assert (settings["charging_period_start_minutes"], settings["charging_period_end_minutes"]) == (1080, 480)
    assert settings["raw"] == [15, 90, 1, 0, 1080, 480, 1, 100, "", 0, 0]
    assert "carry no battery record" not in caplog.text


@pytest.mark.asyncio
async def test_the_charging_period_is_written_on_such_a_record(device):
    device._cloud_device.set_connected_state(True)
    await device.connect()
    device._cloud_device.action_result, writes = _settings_responder(
        {"BAT": [15, 90, 1, 0, 1080, 480, 1, 100, "", 0, 0]}
    )

    settings = await device.set_charging_period(enabled=True)

    assert writes == [{"type": "charging", "value": [1, 1080, 480]}]
    assert settings is not None
    assert settings["charging_period_enabled"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("record", [[15, 90, 1, 0, "", 480], [15, 90, 1, 0, 1080, None]])
async def test_a_battery_record_without_a_number_in_a_slot_in_use_is_not_read(device, record):
    device._cloud_device.set_connected_state(True)
    await device.connect()
    device._cloud_device.action_result, _ = _settings_responder({"BAT": record})

    assert await device.get_charging_settings() is None


def test_extra_slots_are_kept_as_they_came():
    """Only whole numbers past the required slots are normalised; nothing is truncated or dropped."""
    record = DreameMowerDevice._settings_record([1, 0, 1, True, 1.5, "", None, float("inf")], 3)

    assert record[:4] == [1, 0, 1, 1]
    assert record[4] == 1.5
    assert record[5:7] == ["", None]
    assert record[7] == float("inf")


def test_a_required_slot_that_is_no_finite_number_drops_the_record():
    assert DreameMowerDevice._settings_record([1, float("inf"), 1], 3) is None
    assert DreameMowerDevice._settings_record([1, float("nan"), 1], 3) is None


def test_a_rain_record_without_a_number_for_the_sensitivity_takes_the_default():
    from custom_components.dreame_mower.dreame.const import RAIN_SETTING_DEFAULT_SENSITIVITY

    assert DreameMowerDevice._normalize_rain_settings([1, 8, ""]) == [1, 8, RAIN_SETTING_DEFAULT_SENSITIVITY]
    assert DreameMowerDevice._normalize_rain_settings([1, 8, 2, ""]) == [1, 8, 2, ""]
    assert DreameMowerDevice._normalize_rain_settings([1, ""]) is None


@pytest.mark.asyncio
async def test_get_charging_settings_fails_without_a_battery_record(device):
    """A settings record without the battery key carries nothing to decode."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    device._cloud_device.action_result, _ = _settings_responder({"VOL": 10})

    assert await device.get_charging_settings() is None


@pytest.mark.asyncio
async def test_set_charging_period_writes_the_requested_window(device):
    """Enabling the period should write the switch and both times in one request."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    device._cloud_device.action_result, writes = _settings_responder()

    settings = await device.set_charging_period(enabled=True, start_minutes=1320, end_minutes=360)

    assert writes == [{"type": "charging", "value": [1, 1320, 360]}]
    assert settings is not None
    assert settings["charging_period_enabled"] is True
    assert settings["charging_period_start_minutes"] == 1320
    assert settings["charging_period_end_minutes"] == 360


@pytest.mark.asyncio
async def test_set_charging_period_keeps_the_times_when_only_toggled(device):
    """Switching the period off must leave the window the device holds untouched."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    device._cloud_device.action_result, writes = _settings_responder()

    settings = await device.set_charging_period(enabled=False)

    assert writes == [{"type": "charging", "value": [0, 660, 1080]}]
    assert settings is not None
    assert settings["charging_period_enabled"] is False


@pytest.mark.asyncio
async def test_set_charging_period_rejects_a_window_of_zero_length(device):
    """A period that starts when it ends is rejected before any request."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    device._cloud_device.action_result, writes = _settings_responder()

    with pytest.raises(ValueError):
        await device.set_charging_period(start_minutes=420, end_minutes=420)

    assert writes == []


@pytest.mark.asyncio
async def test_set_charging_period_rejects_times_outside_a_day(device):
    """Times the record cannot carry are rejected before any request."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    device._cloud_device.action_result, writes = _settings_responder()

    with pytest.raises(ValueError):
        await device.set_charging_period(start_minutes=1440)

    assert writes == []


def _rain_responder(settings=None, end_timestamp=0):
    """Build an action responder serving the rain settings, its writes and its end time."""
    served_settings = dict(_DEVICE_SETTINGS if settings is None else settings)
    writes: list[dict] = []

    def responder(siid, aiid, parameters, retry_count):
        payload = parameters[0]
        if payload["t"] == "RPET":
            return {"code": 0, "out": [{"r": 0, "d": {"endTime": end_timestamp}}]}

        if payload["m"] == "g":
            return {"code": 0, "out": [{"r": 0, "d": dict(served_settings)}]}

        writes.append(payload["d"])
        record = [payload["d"]["value"], payload["d"]["time"], payload["d"]["sen"]]
        served_settings["WRP"] = record
        return {"code": 0, "out": [{"r": 0, "d": {"value": list(record)}}]}

    return responder, writes


@pytest.mark.asyncio
async def test_get_rain_settings_decodes_the_rain_record(device):
    """The rain record carries the switch, the after-rain delay and the sensitivity."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    device._cloud_device.action_result, _ = _rain_responder()

    settings = await device.get_rain_settings()

    assert settings == {
        "rain_protection_enabled": True,
        "rain_delay_hours": 8,
        "rain_sensitivity": 0,
        "raw": [1, 8, 0],
    }


@pytest.mark.asyncio
async def test_get_rain_settings_pads_a_record_without_a_sensitivity(device):
    """Firmware that predates the sensitivity slot still yields a usable record."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    device._cloud_device.action_result, _ = _rain_responder({"WRP": [1, 6]})

    settings = await device.get_rain_settings()

    assert settings is not None
    assert settings["rain_delay_hours"] == 6
    assert settings["rain_sensitivity"] == 0


@pytest.mark.asyncio
async def test_get_rain_settings_fails_without_a_rain_record(device):
    """A settings record without the rain key carries nothing to decode."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    device._cloud_device.action_result, _ = _rain_responder({"VOL": 10})

    assert await device.get_rain_settings() is None


@pytest.mark.asyncio
async def test_set_rain_protection_writes_the_requested_settings(device):
    """Setting the delay should write the switch, the delay and the sensitivity together."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    device._cloud_device.action_result, writes = _rain_responder()

    settings = await device.set_rain_protection(enabled=True, delay_hours=3)

    assert writes == [{"value": 1, "time": 3, "sen": 0}]
    assert settings is not None
    assert settings["rain_protection_enabled"] is True
    assert settings["rain_delay_hours"] == 3


@pytest.mark.asyncio
async def test_set_rain_protection_keeps_the_delay_when_only_toggled(device):
    """Switching rain protection off must leave the delay the device holds untouched."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    device._cloud_device.action_result, writes = _rain_responder()

    settings = await device.set_rain_protection(enabled=False)

    assert writes == [{"value": 0, "time": 8, "sen": 0}]
    assert settings is not None
    assert settings["rain_protection_enabled"] is False


@pytest.mark.asyncio
async def test_set_rain_protection_preserves_the_sensitivity(device):
    """The sensitivity the device holds has to round-trip through every write."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    device._cloud_device.action_result, writes = _rain_responder({"WRP": [0, 0, 1]})

    await device.set_rain_protection(enabled=True)

    assert writes == [{"value": 1, "time": 0, "sen": 1}]


@pytest.mark.asyncio
async def test_set_rain_protection_rejects_a_delay_the_record_cannot_carry(device):
    """Delays outside the accepted range are rejected before any request."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    device._cloud_device.action_result, writes = _rain_responder()

    with pytest.raises(ValueError):
        await device.set_rain_protection(delay_hours=25)

    with pytest.raises(ValueError):
        await device.set_rain_protection(delay_hours=-1)

    assert writes == []


@pytest.mark.asyncio
async def test_rain_protection_end_time_is_zero_while_rain_holds_nothing_back(device):
    """The device reports zero when it is free to work, which is not a time."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    device._cloud_device.action_result, _ = _rain_responder(end_timestamp=0)

    assert await device.get_rain_protection_end_timestamp() == 0


@pytest.mark.asyncio
async def test_rain_protection_end_time_returns_the_reported_timestamp(device):
    """While rain protection holds the mower back the device names the resume time."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    device._cloud_device.action_result, _ = _rain_responder(end_timestamp=1782000000)

    assert await device.get_rain_protection_end_timestamp() == 1782000000
    _, _, parameters, _ = device._cloud_device.action_calls[-1]
    assert parameters == [{"m": "g", "t": "RPET"}]


@pytest.mark.asyncio
async def test_set_rain_protection_reports_a_delay_the_device_kept(device):
    """The device keeps its delay while protection is off; the state must say so."""
    device._cloud_device.set_connected_state(True)
    await device.connect()

    served = {"WRP": [0, 8, 0]}

    def responder(siid, aiid, parameters, retry_count):
        payload = parameters[0]
        if payload["m"] == "g":
            return {"code": 0, "out": [{"r": 0, "d": dict(served)}]}
        # Only the switch is taken; the stored delay stays as it is.
        record = [payload["d"]["value"], served["WRP"][1], payload["d"]["sen"]]
        return {"code": 0, "out": [{"r": 0, "d": {"value": record}}]}

    device._cloud_device.action_result = responder

    settings = await device.set_rain_protection(delay_hours=3)

    assert settings is not None
    assert settings["rain_delay_hours"] == 8


@pytest.mark.asyncio
async def test_set_rain_protection_fills_in_a_missing_sensitivity(device):
    """A record that arrived without the slot still has to be written back in full."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    device._cloud_device.action_result, writes = _rain_responder({"WRP": [1, 6]})

    await device.set_rain_protection(enabled=False)

    assert writes == [{"value": 0, "time": 6, "sen": 0}]



def _anti_theft_responder(settings=None):
    """Build an action responder serving the anti-theft settings and its writes."""
    served_settings = dict(_DEVICE_SETTINGS if settings is None else settings)
    writes: list[dict] = []

    def responder(siid, aiid, parameters, retry_count):
        payload = parameters[0]
        if payload["m"] == "g":
            return {"code": 0, "out": [{"r": 0, "d": dict(served_settings)}]}

        writes.append(payload["d"])
        record = list(payload["d"]["value"])
        served_settings["ATA"] = record
        return {"code": 0, "out": [{"r": 0, "d": {"value": list(record)}}]}

    return responder, writes


@pytest.mark.asyncio
async def test_get_anti_theft_settings_decodes_the_record(device):
    """The anti-theft record carries the two alarms and the position reports."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    device._cloud_device.action_result, _ = _anti_theft_responder()

    settings = await device.get_anti_theft_settings()

    assert settings == {
        "lift_alarm_enabled": False,
        "off_map_alarm_enabled": False,
        "location_reporting_enabled": True,
        "pin_check_enabled": None,
        "raw": [0, 0, 1],
    }


@pytest.mark.asyncio
async def test_get_anti_theft_settings_reads_the_pin_check_slot(device):
    """Models that ask for a PIN before power-off report it as a fourth slot."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    device._cloud_device.action_result, _ = _anti_theft_responder({"ATA": [1, 1, 1, 1]})

    settings = await device.get_anti_theft_settings()

    assert settings is not None
    assert settings["pin_check_enabled"] is True


@pytest.mark.asyncio
async def test_anti_theft_slots_without_a_number_are_read_and_written_back_as_they_came(device):
    """An empty fourth slot holds no PIN check, and goes back unchanged with a write."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    device._cloud_device.action_result, writes = _anti_theft_responder({"ATA": [0, 0, 1, "", 7]})

    settings = await device.get_anti_theft_settings()
    assert settings is not None
    assert settings["pin_check_enabled"] is None

    await device.set_anti_theft_settings(lift_alarm=True)

    assert writes == [{"value": [1, 0, 1, "", 7]}]


@pytest.mark.asyncio
async def test_get_anti_theft_settings_fails_without_a_record(device):
    """A settings record without the anti-theft key carries nothing to decode."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    device._cloud_device.action_result, _ = _anti_theft_responder({"VOL": 10})

    assert await device.get_anti_theft_settings() is None


@pytest.mark.asyncio
async def test_get_anti_theft_settings_fails_on_a_short_record(device):
    """A record that names fewer switches than the known ones cannot be decoded."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    device._cloud_device.action_result, _ = _anti_theft_responder({"ATA": [1, 0]})

    assert await device.get_anti_theft_settings() is None


@pytest.mark.asyncio
async def test_set_anti_theft_settings_keeps_the_untouched_switches(device):
    """Changing one switch has to write the others back as the device holds them."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    device._cloud_device.action_result, writes = _anti_theft_responder()

    settings = await device.set_anti_theft_settings(lift_alarm=True)

    assert writes == [{"value": [1, 0, 1]}]
    assert settings is not None
    assert settings["lift_alarm_enabled"] is True
    assert settings["location_reporting_enabled"] is True


@pytest.mark.asyncio
async def test_set_anti_theft_settings_writes_several_switches_at_once(device):
    """Every named switch goes into the same write."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    device._cloud_device.action_result, writes = _anti_theft_responder()

    settings = await device.set_anti_theft_settings(
        lift_alarm=True,
        off_map_alarm=True,
        location_reporting=False,
    )

    assert writes == [{"value": [1, 1, 0]}]
    assert settings is not None
    assert settings["off_map_alarm_enabled"] is True
    assert settings["location_reporting_enabled"] is False


@pytest.mark.asyncio
async def test_set_anti_theft_settings_preserves_a_pin_check_slot(device):
    """A slot the integration does not drive must round-trip through every write."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    device._cloud_device.action_result, writes = _anti_theft_responder({"ATA": [0, 0, 0, 1]})

    await device.set_anti_theft_settings(lift_alarm=True)

    assert writes == [{"value": [1, 0, 0, 1]}]


@pytest.mark.asyncio
async def test_set_anti_theft_settings_writes_the_pin_check(device):
    """The PIN check is written like any other switch where the mower keeps one."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    device._cloud_device.action_result, writes = _anti_theft_responder({"ATA": [0, 0, 0, 0]})

    settings = await device.set_anti_theft_settings(pin_check=True)

    assert writes == [{"value": [0, 0, 0, 1]}]
    assert settings is not None
    assert settings["pin_check_enabled"] is True


@pytest.mark.asyncio
async def test_set_anti_theft_settings_rejects_a_pin_check_the_mower_lacks(device):
    """A mower without the PIN slot cannot be given one by writing a longer record."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    device._cloud_device.action_result, writes = _anti_theft_responder()

    with pytest.raises(ValueError):
        await device.set_anti_theft_settings(pin_check=True)

    assert writes == []


@pytest.mark.asyncio
async def test_set_anti_theft_settings_reports_a_rejected_write(device):
    """A write the device does not echo back leaves the caller without settings."""
    device._cloud_device.set_connected_state(True)
    await device.connect()

    def responder(siid, aiid, parameters, retry_count):
        payload = parameters[0]
        if payload["m"] == "g":
            return {"code": 0, "out": [{"r": 0, "d": dict(_DEVICE_SETTINGS)}]}
        return {"code": 0, "out": [{"r": 1, "d": {}}]}

    device._cloud_device.action_result = responder

    assert await device.set_anti_theft_settings(lift_alarm=True) is None


def _set_link_module_rssi(device, rssi):
    """Report a cellular module state through the heartbeat."""
    heartbeat = [206] + [0] * 18 + [206]
    heartbeat[18] = rssi
    assert device._misc_handler._property_1_1_handler.parse_value(heartbeat) is True


@pytest.mark.asyncio
@pytest.mark.parametrize("setting", ["off_map_alarm", "location_reporting"])
async def test_set_anti_theft_settings_refuses_what_needs_a_missing_module(device, setting):
    """The off-map alarm and the position reports are pointless without the module."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    device._cloud_device.action_result, writes = _anti_theft_responder()
    _set_link_module_rssi(device, 127)

    with pytest.raises(ValueError):
        await device.set_anti_theft_settings(**{setting: True})

    assert writes == []


@pytest.mark.asyncio
async def test_set_anti_theft_settings_allows_the_lift_alarm_without_a_module(device):
    """The lift alarm works on the mower itself, so no module is needed for it."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    device._cloud_device.action_result, writes = _anti_theft_responder()
    _set_link_module_rssi(device, 127)

    settings = await device.set_anti_theft_settings(lift_alarm=True)

    assert settings is not None
    assert writes == [{"value": [1, 0, 1]}]


@pytest.mark.asyncio
async def test_set_anti_theft_settings_writes_the_off_map_alarm_with_a_module(device):
    """A mower with the module fitted takes the write like any other."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    device._cloud_device.action_result, writes = _anti_theft_responder()
    _set_link_module_rssi(device, 200)

    settings = await device.set_anti_theft_settings(off_map_alarm=True)

    assert settings is not None
    assert writes == [{"value": [0, 1, 1]}]


def _encode_schedule_task(week_day, task_type, start_time, elements=()):
    """Encode one scheduled task the way the mower stores it."""
    elements = list(elements)
    start_time_hex = f"{start_time:03x}"
    element_count_hex = f"{len(elements):03x}"
    body = [
        f"{(week_day << 4) | task_type:02x}",
        start_time_hex[1:],
        element_count_hex[2] + start_time_hex[0],
        element_count_hex[:2],
        *(f"{element:02x}" for element in elements),
    ]
    # The frame is the marker, its own length, the body and the end marker.
    return bytes.fromhex("aa" + f"{len(body) + 3:02x}" + "".join(body) + "ed")


def _schedule_plan(slot, enabled, name="", tasks=()):
    """Build one plan of the document the mower serves."""
    plan = [slot, int(enabled), name]
    if tasks:
        plan.append(base64.b64encode(b"".join(tasks)).decode())
    return plan


def _schedule_responder(plans=None, version=4711, write_status=0):
    """Build an action responder serving a map's schedules and their writes."""
    served = {
        "version": version,
        "plans": [
            _schedule_plan(0, True, "Summer", [_encode_schedule_task(1, 0, 480)]),
            _schedule_plan(1, False),
        ] if plans is None else plans,
    }
    writes: list[dict] = []

    def responder(siid, aiid, parameters, retry_count):
        payload = parameters[0]
        document = json.dumps({"d": served["plans"], "v": served["version"]})

        if payload["t"] == "SCHDIV3":
            return {"code": 0, "out": [{"r": 0, "d": {
                "i": payload["d"]["i"],
                "l": len(document.encode("utf-8")),
                "v": served["version"],
            }}]}

        if payload["t"] == "SCHDDV3":
            chunk = document.encode("utf-8")[payload["d"]["s"]:payload["d"]["s"] + payload["d"]["l"]]
            return {"code": 0, "out": [{"r": 0, "d": {
                "d": chunk.decode("utf-8"),
                "l": len(chunk),
                "s": payload["d"]["s"],
            }}]}

        if payload["t"] == "SCHDSV3":
            writes.append(payload["d"])
            if write_status == 0:
                served["version"] += 1
                served["plans"] = [
                    [plan[0], flag, *plan[2:]]
                    for plan, flag in zip(served["plans"], payload["d"]["s"])
                ]
            return {"code": 0, "out": [{"r": 0, "d": {
                "r": write_status,
                "v": served["version"],
            }}]}

        raise AssertionError(f"Unexpected schedule payload: {payload}")

    return responder, writes, served


async def _connected_schedule_device(device, **kwargs):
    """Connect a device serving a map's schedules on its current map."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    device._current_map_id = 1
    responder, writes, served = _schedule_responder(**kwargs)
    device._cloud_device.action_result = responder
    return writes, served


@pytest.mark.asyncio
async def test_refresh_schedules_decodes_the_plans_of_a_map(device):
    """A map's plans carry their slot, their name and the tasks they run."""
    await _connected_schedule_device(device)

    schedules = await device.refresh_schedules()

    assert schedules == [
        {
            "slot": 0,
            "enabled": True,
            "name": "Summer",
            "tasks": [{"week_day": "monday", "type": "all_area", "start_time": 480}],
            "tasks_stored": True,
        },
        {"slot": 1, "enabled": False, "name": None, "tasks": [], "tasks_stored": False},
    ]
    assert device.schedules == schedules


@pytest.mark.asyncio
async def test_refresh_schedules_decodes_zone_and_edge_tasks(device):
    """A task names the zones it covers, or the zone and side for an edge run."""
    await _connected_schedule_device(
        device,
        plans=[
            _schedule_plan(0, True, "Zones", [
                _encode_schedule_task(3, 1, 1295, [3, 5]),
                _encode_schedule_task(0, 2, 375, [2, 1]),
            ]),
        ],
    )

    schedules = await device.refresh_schedules()

    assert schedules is not None
    assert schedules[0]["tasks"] == [
        {"week_day": "wednesday", "type": "zone", "start_time": 1295, "zone_ids": [3, 5]},
        {"week_day": "sunday", "type": "edge", "start_time": 375, "edges": [[2, 1]]},
    ]


@pytest.mark.asyncio
async def test_refresh_schedules_reads_a_long_document_in_chunks(device):
    """A document longer than one chunk is read until every byte has come in."""
    await _connected_schedule_device(
        device,
        plans=[
            _schedule_plan(0, True, "A very long schedule name " * 8, [_encode_schedule_task(1, 0, 480)]),
            _schedule_plan(1, False, "The other one " * 8),
        ],
    )

    schedules = await device.refresh_schedules()

    assert schedules is not None
    assert [schedule["slot"] for schedule in schedules] == [0, 1]
    reads = [call[2][0] for call in device._cloud_device.action_calls if call[2][0]["t"] == "SCHDDV3"]
    assert len(reads) > 1
    assert all(read["d"]["l"] <= 100 for read in reads)


@pytest.mark.asyncio
async def test_refresh_schedules_survives_an_undecodable_task(device):
    """A plan whose tasks cannot be read is still reported so it can be switched."""
    await _connected_schedule_device(
        device,
        plans=[[0, 1, "Summer", "not base64 at all"], _schedule_plan(1, False)],
    )

    schedules = await device.refresh_schedules()

    assert schedules is not None
    assert schedules[0] == {
        "slot": 0,
        "enabled": True,
        "name": "Summer",
        "tasks": [],
        # The mower stores tasks for the plan even though they could not be read.
        "tasks_stored": True,
    }


@pytest.mark.asyncio
async def test_refresh_schedules_fails_when_the_document_carries_no_plans(device):
    """A document without plans leaves the caller without schedules."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    device._current_map_id = 1
    device._cloud_device.action_result = {"code": 0, "out": [{"r": 0, "d": {"i": 0, "l": 0, "v": 7}}]}

    assert await device.refresh_schedules() is None
    assert device.schedules is None


@pytest.mark.asyncio
async def test_set_schedule_enabled_switches_the_other_slots_off(device):
    """The mower runs one schedule at a time, so switching one on switches the rest off."""
    writes, _ = await _connected_schedule_device(
        device,
        plans=[
            _schedule_plan(0, True, "Summer", [_encode_schedule_task(1, 0, 480)]),
            _schedule_plan(1, False, "Winter", [_encode_schedule_task(2, 0, 600)]),
        ],
    )

    schedules = await device.set_schedule_enabled(1, True)

    assert writes == [{"i": 0, "v": 4711, "s": [0, 1]}]
    assert schedules is not None
    assert [schedule["enabled"] for schedule in schedules] == [False, True]
    assert [schedule["enabled"] for schedule in device.schedules or []] == [False, True]


@pytest.mark.asyncio
async def test_set_schedule_enabled_leaves_the_other_slots_alone_when_switching_off(device):
    """Switching a slot off says nothing about the others."""
    writes, _ = await _connected_schedule_device(
        device,
        plans=[
            _schedule_plan(0, True, "Summer", [_encode_schedule_task(1, 0, 480)]),
            _schedule_plan(1, False, "Winter", [_encode_schedule_task(2, 0, 600)]),
        ],
    )

    await device.set_schedule_enabled(0, False)

    assert writes == [{"i": 0, "v": 4711, "s": [0, 0]}]


@pytest.mark.asyncio
async def test_set_schedule_enabled_quotes_the_version_the_mower_holds(device):
    """Every write carries the version of the plans it was built from."""
    writes, served = await _connected_schedule_device(device, version=99)

    await device.set_schedule_enabled(0, False)
    await device.set_schedule_enabled(0, True)

    # The mower moves the version on every write, and the next one has to quote it.
    assert [write["v"] for write in writes] == [99, 100]
    assert served["version"] == 101


@pytest.mark.asyncio
async def test_set_schedule_enabled_takes_a_stale_write_again(device):
    """A write the mower rejects for a stale version is retried against a fresh read."""
    writes, _ = await _connected_schedule_device(device, write_status=1)

    assert await device.set_schedule_enabled(0, False) is None
    assert len(writes) == 2


@pytest.mark.asyncio
async def test_set_schedule_enabled_refuses_a_slot_the_map_does_not_hold(device):
    """A slot the map never reported cannot be switched."""
    await _connected_schedule_device(device)

    with pytest.raises(ValueError):
        await device.set_schedule_enabled(4, True)


@pytest.mark.asyncio
async def test_set_schedule_enabled_refuses_a_schedule_without_tasks(device):
    """An empty schedule has nothing to run, so switching it on is refused."""
    writes, _ = await _connected_schedule_device(device)

    with pytest.raises(ValueError):
        await device.set_schedule_enabled(1, True)

    assert writes == []


@pytest.mark.asyncio
async def test_the_schedule_poll_before_any_map_is_known_is_no_error(device, caplog):
    """A mower that has not answered since setup has no map yet; the poll just finds nothing."""
    assert device.current_map_id is None

    assert await device.refresh_changed_schedules() is None
    assert not [record for record in caplog.records if record.levelname == "ERROR"]


@pytest.mark.asyncio
async def test_other_schedule_requests_without_a_map_are_still_an_error(device, caplog):
    """Only the poll is quiet: a read asked for, or a change, needs a map."""
    assert await device.refresh_schedules() is None
    assert "No map is selected" in caplog.text


@pytest.mark.asyncio
async def test_refresh_changed_schedules_only_reads_the_plans_back_once_they_changed(device):
    """A poll asks for the version and leaves the plans alone while it stands."""
    _, served = await _connected_schedule_device(device)
    await device.refresh_schedules()
    device._cloud_device.action_calls.clear()

    assert await device.refresh_changed_schedules() == device.schedules
    assert [call[2][0]["t"] for call in device._cloud_device.action_calls] == ["SCHDIV3"]

    served["version"] += 1
    served["plans"] = [_schedule_plan(0, False, "Summer"), _schedule_plan(1, True, "Winter")]
    device._cloud_device.action_calls.clear()

    schedules = await device.refresh_changed_schedules()

    assert [call[2][0]["t"] for call in device._cloud_device.action_calls][0] == "SCHDIV3"
    assert "SCHDDV3" in [call[2][0]["t"] for call in device._cloud_device.action_calls]
    assert schedules is not None
    assert [schedule["enabled"] for schedule in schedules] == [False, True]


@pytest.mark.asyncio
async def test_the_schedules_are_dropped_when_the_map_changes(device):
    """The plans describe one map, so they say nothing after a map switch."""
    await _connected_schedule_device(device)
    await device.refresh_schedules()

    device._reset_cutting_height_cache()

    assert device.schedules is None


@pytest.mark.asyncio
async def test_a_schedule_whose_tasks_cannot_be_read_can_still_be_switched_on(device):
    """Only the mower knows what its tasks mean, so an unreadable plan still runs.

    Refusing it would leave every schedule stuck off the moment the mower stores
    a task this decode does not understand.
    """
    writes, _ = await _connected_schedule_device(
        device,
        plans=[
            _schedule_plan(0, False, "Summer", [b"\xaa\x02not a task frame"]),
            _schedule_plan(1, False, "Winter"),
        ],
    )

    schedules = await device.set_schedule_enabled(0, True)

    assert writes == [{"i": 0, "v": 4711, "s": [1, 0]}]
    assert schedules is not None
    assert schedules[0]["tasks"] == []


@pytest.mark.asyncio
async def test_set_schedule_enabled_refuses_a_map_with_a_plan_it_could_not_read(device):
    """The mower addresses the slots by position, so a hole must not shift them.

    Writing around a plan that could not be decoded would put the state meant for
    one slot onto another, which is a wrong schedule running on real hardware.
    """
    writes, _ = await _connected_schedule_device(
        device,
        plans=[
            ["not a plan record"],
            _schedule_plan(1, False, "Winter", [_encode_schedule_task(2, 0, 600)]),
        ],
    )

    assert await device.set_schedule_enabled(1, True) is None
    assert writes == []


@pytest.mark.asyncio
async def test_refresh_schedules_keeps_a_name_that_spans_two_chunks(device):
    """A name can carry characters that take more than one byte to store.

    The mower counts the document in bytes, so a chunk can end mid-character and
    the document only reads as text once every byte has come in.
    """
    name = "ü" * 60
    await _connected_schedule_device(
        device,
        plans=[_schedule_plan(0, True, name, [_encode_schedule_task(1, 0, 480)]), _schedule_plan(1, False)],
    )

    schedules = await device.refresh_schedules()

    assert schedules is not None
    assert schedules[0]["name"] == name
    reads = [call[2][0] for call in device._cloud_device.action_calls if call[2][0]["t"] == "SCHDDV3"]
    assert len(reads) > 1


@pytest.mark.asyncio
async def test_refresh_schedules_keeps_only_the_bytes_a_chunk_reports(device):
    """A chunk carrying more than it accounts for must not shift the rest along."""
    await _connected_schedule_device(device)
    responder = device._cloud_device.action_result

    def padding_responder(siid, aiid, parameters, retry_count):
        result = responder(siid, aiid, parameters, retry_count)
        if parameters[0]["t"] == "SCHDDV3":
            # The chunk carries trailing bytes it does not count.
            result["out"][0]["d"]["d"] += "!!"
        return result

    device._cloud_device.action_result = padding_responder

    schedules = await device.refresh_schedules()

    assert schedules is not None
    assert [schedule["slot"] for schedule in schedules] == [0, 1]


@pytest.mark.asyncio
async def test_refresh_changed_schedules_reads_another_map_back_in_full(device):
    """Every map counts its own version, so a match across maps means nothing."""
    await _connected_schedule_device(device, version=4711)
    await device.refresh_schedules()

    # The mower moved to a map that happens to hold the same version.
    device._current_map_id = 2
    device._cloud_device.action_calls.clear()

    await device.refresh_changed_schedules()

    assert "SCHDDV3" in [call[2][0]["t"] for call in device._cloud_device.action_calls]


def _schedule_table_responder(tables=None, tasks=None, write_status=0):
    """Build an action responder serving schedule tables, their tasks and writes.

    Tables are keyed by their number and tasks by (table, task id); the mower
    switches the other table of a map off when one is switched on.
    """
    served = {
        "tables": {
            2: [2, 1, 1, "Summer", [[0, 11], [1, 12]], 7],
            3: [3, 0, 1, "", [], 7],
        } if tables is None else tables,
        "tasks": {
            (2, 0): [0, 1, 0, 540, [1, 4], []],
            (2, 1): [1, 1, 1, 600, [0], [3, 5]],
        } if tasks is None else tasks,
    }
    writes: list[list] = []

    def responder(siid, aiid, parameters, retry_count):
        payload = parameters[0]
        if payload["t"] == "SCHDI":
            return {"code": 0, "out": [{"m": "r", "r": 0, "d": [
                served["tables"][table_id] for table_id in payload["d"] if table_id in served["tables"]
            ]}]}

        if payload["t"] == "SCHDC":
            task = served["tasks"].get(tuple(payload["d"]))
            if task is None:
                return {"code": 0, "out": [{"m": "r", "r": 7}]}
            return {"code": 0, "out": [{"m": "r", "r": 0, "d": task}]}

        if payload["t"] == "SCHDS":
            writes.append(payload["d"])
            if write_status == 0:
                table_id, enabled = payload["d"]
                served["tables"][table_id][1] = enabled
                if enabled:
                    other = table_id ^ 1
                    if other in served["tables"]:
                        served["tables"][other][1] = 0
            return {"code": 0, "out": [{"m": "r", "r": write_status}]}

        raise AssertionError(f"Unexpected schedule payload: {payload}")

    return responder, writes, served


async def _connected_schedule_table_device(device, **kwargs):
    """Connect a mower that keeps schedule tables, on the map with index 1."""
    device._account_type = "mova"
    device._cloud_device.set_connected_state(True)
    await device.connect()
    device._current_map_id = 2
    responder, writes, served = _schedule_table_responder(**kwargs)
    device._cloud_device.action_result = responder
    return writes, served


def _sent_tags(device):
    return [call[2][0]["t"] for call in device._cloud_device.action_calls]


@pytest.mark.asyncio
async def test_refresh_schedules_reads_the_tables_of_the_current_map(device):
    """A mower keeping tables reports the two slots of a map as tables of their own."""
    await _connected_schedule_table_device(device)

    schedules = await device.refresh_schedules()

    assert schedules == [
        {
            "slot": 0,
            "enabled": True,
            "name": "Summer",
            "tasks": [
                {"week_day": "sunday", "type": "zone", "start_time": 600, "zone_ids": [3, 5]},
                {"week_day": "monday", "type": "all_area", "start_time": 540},
                {"week_day": "thursday", "type": "all_area", "start_time": 540},
            ],
            "tasks_stored": True,
        },
        {"slot": 1, "enabled": False, "name": None, "tasks": [], "tasks_stored": False},
    ]
    assert device.schedules == schedules
    table_reads = [call[2][0] for call in device._cloud_device.action_calls if call[2][0]["t"] == "SCHDI"]
    assert table_reads == [{"m": "g", "t": "SCHDI", "d": [2, 3]}]
    assert "SCHDIV3" not in _sent_tags(device)


@pytest.mark.asyncio
async def test_refresh_schedules_decodes_edge_and_cyclic_table_tasks(device):
    """Edge tasks carry (zone, side) pairs, and a cyclic task is the same kind of task."""
    await _connected_schedule_table_device(
        device,
        tables={2: [2, 0, 1, "", [[0, 1], [1, 1]], 7], 3: [3, 0, 1, "", [], 7]},
        tasks={
            (2, 0): [0, 1, 2, 375, [6], [[2, 1]]],
            (2, 1): [1, 1, 8, 480, [3], []],
        },
    )

    schedules = await device.refresh_schedules()

    assert schedules is not None
    assert schedules[0]["tasks"] == [
        {"week_day": "wednesday", "type": "all_area", "start_time": 480},
        {"week_day": "saturday", "type": "edge", "start_time": 375, "edges": [[2, 1]]},
    ]


@pytest.mark.asyncio
async def test_refresh_schedules_leaves_out_a_table_task_that_is_switched_off(device):
    """A task the mower holds switched off does not run, but the table still holds tasks."""
    await _connected_schedule_table_device(
        device,
        tables={2: [2, 0, 1, "", [[0, 1]], 7], 3: [3, 0, 1, "", [], 7]},
        tasks={(2, 0): [0, 0, 0, 540, [1], []]},
    )

    schedules = await device.refresh_schedules()

    assert schedules is not None
    assert schedules[0]["tasks"] == []
    assert schedules[0]["tasks_stored"] is True


@pytest.mark.asyncio
async def test_refresh_changed_schedules_only_reads_back_the_table_tasks_that_moved(device):
    """A task is only read again once the version the table lists for it moved."""
    _, served = await _connected_schedule_table_device(device)
    await device.refresh_schedules()
    device._cloud_device.action_calls.clear()

    await device.refresh_changed_schedules()
    assert _sent_tags(device) == ["SCHDI"]

    served["tables"][2][4] = [[0, 11], [1, 13]]
    served["tasks"][(2, 1)] = [1, 1, 1, 720, [0], [3]]
    device._cloud_device.action_calls.clear()

    schedules = await device.refresh_changed_schedules()

    assert _sent_tags(device) == ["SCHDI", "SCHDC"]
    assert device._cloud_device.action_calls[1][2][0]["d"] == [2, 1]
    assert schedules is not None
    assert {"week_day": "sunday", "type": "zone", "start_time": 720, "zone_ids": [3]} in schedules[0]["tasks"]


@pytest.mark.asyncio
async def test_a_table_task_that_cannot_be_read_leaves_the_rest_of_the_schedule(device):
    """A task the mower does not serve drops out, and the table can still be switched."""
    await _connected_schedule_table_device(
        device,
        tables={2: [2, 0, 1, "", [[0, 1], [5, 1]], 7], 3: [3, 0, 1, "", [], 7]},
        tasks={(2, 0): [0, 1, 0, 540, [1], []]},
    )

    schedules = await device.refresh_schedules()

    assert schedules is not None
    assert schedules[0]["tasks"] == [{"week_day": "monday", "type": "all_area", "start_time": 540}]
    assert schedules[0]["tasks_stored"] is True


@pytest.mark.asyncio
async def test_set_schedule_enabled_switches_a_table_and_reads_the_slots_back(device):
    """Switching a table on addresses it by number, and the mower turns the other one off."""
    writes, _ = await _connected_schedule_table_device(
        device,
        tables={
            2: [2, 1, 1, "Summer", [[0, 11]], 7],
            3: [3, 0, 1, "Winter", [[0, 21]], 7],
        },
        tasks={(2, 0): [0, 1, 0, 540, [1], []], (3, 0): [0, 1, 0, 600, [2], []]},
    )

    schedules = await device.set_schedule_enabled(1, True)

    assert writes == [[3, 1]]
    assert schedules is not None
    assert [schedule["enabled"] for schedule in schedules] == [False, True]
    assert [schedule["enabled"] for schedule in device.schedules or []] == [False, True]


def _mova_document_responder(**kwargs):
    """Serve a MOVA mower that keeps no tables, only the generation two document.

    The table read is answered the way a MOVA 1000 answers it: no status, and 7
    where the tables would be.
    """
    responder, writes, served = _schedule_responder(**kwargs)

    def mova_responder(siid, aiid, parameters, retry_count):
        payload = parameters[0]
        if payload["t"] == "SCHDI":
            return {"aiid": 50, "code": 0, "out": [{"d": 7, "m": "r", "q": 30}], "siid": 2}
        if payload["t"] in ("SCHDIV2", "SCHDDV2", "SCHDSV2"):
            return responder(siid, aiid, [{**payload, "t": payload["t"][:-1] + "3"}], retry_count)
        raise AssertionError(f"Unexpected schedule payload: {payload}")

    return mova_responder, writes, served


async def _connected_mova_document_device(device, **kwargs):
    """Connect a MOVA mower that keeps its schedules as a document."""
    device._account_type = "mova"
    device._cloud_device.set_connected_state(True)
    await device.connect()
    device._current_map_id = 1
    responder, writes, served = _mova_document_responder(**kwargs)
    device._cloud_device.action_result = responder
    return writes, served


@pytest.mark.asyncio
async def test_a_mova_mower_without_tables_has_its_schedules_read_as_a_document(device):
    """A table read the mower turns down falls back to the document, once for the session."""
    await _connected_mova_document_device(
        device,
        plans=[_schedule_plan(0, False), _schedule_plan(1, False)],
        version=65535,
    )

    schedules = await device.refresh_schedules()

    assert schedules == [
        {"slot": 0, "enabled": False, "name": None, "tasks": [], "tasks_stored": False},
        {"slot": 1, "enabled": False, "name": None, "tasks": [], "tasks_stored": False},
    ]
    assert device.schedules == schedules
    assert _sent_tags(device)[:2] == ["SCHDI", "SCHDIV2"]
    assert "SCHDIV3" not in _sent_tags(device)

    device._cloud_device.action_calls.clear()
    await device.refresh_changed_schedules()
    assert _sent_tags(device) == ["SCHDIV2"]


@pytest.mark.asyncio
async def test_a_mova_mower_without_tables_switches_its_schedules_through_the_document(device):
    """Switching a slot on such a mower writes the generation two document state."""
    writes, _ = await _connected_mova_document_device(device)

    schedules = await device.set_schedule_enabled(0, False)

    assert writes == [{"i": 0, "v": 4711, "s": [0, 0]}]
    assert schedules is not None
    assert [schedule["enabled"] for schedule in schedules] == [False, False]
    assert "SCHDSV2" in _sent_tags(device)
    assert "SCHDS" not in _sent_tags(device)


@pytest.mark.asyncio
async def test_a_failed_table_read_does_not_switch_to_the_document(device):
    """Only the reply of a mower that keeps no tables moves the reads to the document."""
    await _connected_schedule_table_device(device)
    device._cloud_device.action_result = lambda *args: {"code": 0, "out": [{"m": "r", "r": 7}]}

    assert await device.refresh_schedules() is None
    assert device._keeps_schedule_tables


@pytest.mark.asyncio
async def test_set_schedule_enabled_refuses_an_empty_table(device):
    """An empty table has nothing to run, so switching it on is refused."""
    writes, _ = await _connected_schedule_table_device(device)

    with pytest.raises(ValueError):
        await device.set_schedule_enabled(1, True)

    assert writes == []


@pytest.mark.asyncio
async def test_set_schedule_enabled_reports_a_table_write_the_mower_refused(device):
    """A refused write leaves the slots as they were."""
    writes, _ = await _connected_schedule_table_device(device, write_status=8)

    assert await device.set_schedule_enabled(0, False) is None
    assert writes == [[2, 0]]


def _unreachable_responder(reason="Device offline: the mower did not answer"):
    """Build an action responder that fails the exchange the way the cloud does."""

    def responder(siid, aiid, parameters, retry_count):
        raise TimeoutError(reason)

    return responder


@pytest.mark.asyncio
async def test_a_dropped_exchange_raises_a_command_error_carrying_the_reason(device):
    """A command that does not complete reports why instead of returning a value."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    device._cloud_device.action_result = _unreachable_responder()

    with pytest.raises(DreameCommandError) as raised:
        await device._send_task_payload("test", {"m": "g", "t": "CFG"})

    assert "Device offline: the mower did not answer" in str(raised.value)
    assert isinstance(raised.value.__cause__, TimeoutError)


@pytest.mark.asyncio
async def test_a_dropped_exchange_is_not_reported_as_a_refused_mowing_command(device):
    """A mowing command that never reached the mower must not look like a refusal."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    device._status_code = DeviceStatus.CHARGING
    device._cloud_device.action_result = _unreachable_responder()

    with pytest.raises(DreameCommandError, match="Device offline"):
        await device.start_mowing_zones([1])


@pytest.mark.asyncio
async def test_a_dropped_exchange_is_not_reported_as_a_refused_settings_write(device):
    """A settings write that never reached the mower reports the reason it gave."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    device._cloud_device.action_result = _unreachable_responder()

    with pytest.raises(DreameCommandError, match="Device offline"):
        await device.set_anti_theft_settings(lift_alarm=True)


@pytest.mark.asyncio
async def test_a_dropped_exchange_is_not_reported_as_a_refused_schedule_write(device):
    """A schedule write reports a dropped exchange rather than a missing schedule."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    device._current_map_id = 1
    device._cloud_device.action_result = _unreachable_responder()

    with pytest.raises(DreameCommandError, match="Device offline"):
        await device.set_schedule_enabled(0, True)


@pytest.mark.asyncio
async def test_a_dropped_exchange_is_not_reported_as_an_unreadable_settings_record(device):
    """Reading the settings tells a dropped exchange from a record it could not parse."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    device._cloud_device.action_result = _unreachable_responder()

    with pytest.raises(DreameCommandError, match="Device offline"):
        await device.get_device_settings()


@pytest.mark.asyncio
async def test_a_plain_action_that_never_completes_raises_a_command_error(device):
    """The payload-free actions report a dropped exchange the same way."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    device._cloud_device.action_result = _unreachable_responder()

    with pytest.raises(DreameCommandError, match="Device offline"):
        await device.pause()


@pytest.mark.asyncio
async def test_a_refused_command_still_comes_back_as_a_falsy_value(device):
    """A mower that answers and refuses is reported by the return value, not an error."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    device._status_code = DeviceStatus.CHARGING
    device._cloud_device.action_result = None

    assert await device.start_mowing_zones([1]) is False


@pytest.mark.asyncio
async def test_an_unreadable_settings_record_still_comes_back_as_none(device):
    """A record the device answered with but that cannot be read stays a None result."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    device._cloud_device.action_result = {"code": 0, "out": [{"r": -1}]}

    assert await device.get_device_settings() is None


@pytest.mark.asyncio
async def test_end_task_sends_stop_only(device):
    """Ending a task stops it; the mower is not sent home."""
    device._cloud_device.set_connected_state(True)
    await device.connect()

    assert await device.end_task() is True

    assert [call[:2] for call in device._cloud_device.action_calls] == [(5, 2)]


@pytest.mark.asyncio
async def test_stop_returning_sends_the_stop_return_payload(device):
    device._cloud_device.set_connected_state(True)
    await device.connect()

    assert await device.stop_returning() is True

    siid, aiid, parameters, _ = device._cloud_device.action_calls[-1]
    assert (siid, aiid) == (2, 50)
    assert parameters == [{"m": "a", "p": 2, "o": 13}]


@pytest.mark.asyncio
async def test_mowing_settings_report_every_setting_of_the_record(device):
    """Each slot of a record is reported under its setting key."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    _load_two_map_vector_map(device)
    device._cloud_device.action_result, _ = _mowing_preference_responder()

    assert await device.refresh_mowing_preferences() is True

    # The record ends before the turning method, so that is left out.
    assert device.mowing_settings == {
        0: {
            "efficiency": "efficient",
            "cutting_height": 6.0,
            "mowing_direction_mode": "fixed",
            "mowing_direction": 0,
            "edge_mowing_auto": True,
            "edge_obstacle_avoidance": True,
            "edge_blade_offset": True,
            "lidar_obstacle_recognition": True,
            "edge_mowing_safe": True,
            "obstacle_height": 20,
            "obstacle_distance": 20,
            "ai_obstacle_recognition": ["humans", "animals", "objects"],
        }
    }


@pytest.mark.asyncio
async def test_set_mowing_settings_writes_every_requested_setting_at_once(device):
    """One call costs one write, and every slot not named stays as it was."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    _load_two_map_vector_map(device)
    device._cloud_device.action_result, writes = _mowing_preference_responder()

    result = await device.set_mowing_settings(
        {
            "efficiency": "standard",
            "cutting_height": 4.5,
            "obstacle_height": 10,
            "obstacle_distance": 15,
            "ai_obstacle_recognition": ["humans", "objects"],
        }
    )

    assert result is True
    assert len(writes) == 1
    expected_record = list(_MOWING_PREFERENCE_RECORD)
    expected_record[0] = 0  # version is zeroed on write
    expected_record[3] = 0
    expected_record[4] = 45
    expected_record[13] = 10
    expected_record[14] = 15
    expected_record[15] = 5  # humans and objects
    assert writes[0] == expected_record
    assert device.mowing_settings[0]["ai_obstacle_recognition"] == ["humans", "objects"]
    assert device.cutting_height == 4.5


@pytest.mark.asyncio
async def test_set_mowing_settings_turns_edge_avoidance_off_without_recognition(device):
    """Avoiding obstacles along the edges needs the LiDAR or the camera."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    _load_two_map_vector_map(device)
    device._cloud_device.action_result, writes = _mowing_preference_responder()

    await device.set_mowing_settings({"lidar_obstacle_recognition": False, "ai_obstacle_recognition": []})

    assert writes[0][9] == 0
    assert writes[0][12] == 0
    assert writes[0][15] == 0


@pytest.mark.asyncio
async def test_set_mowing_settings_keeps_edge_avoidance_while_one_recognises(device):
    """With the camera still recognising obstacles, edge avoidance stays on."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    _load_two_map_vector_map(device)
    device._cloud_device.action_result, writes = _mowing_preference_responder()

    await device.set_mowing_settings({"lidar_obstacle_recognition": False})

    assert writes[0][9] == 1
    assert writes[0][12] == 0


def _learn_lidar_only_model(device):
    """Let the device learn, as it does from the cloud, that it is a model without a camera."""
    device._update_device_state_from_info({"model": "dreame.mower.g2422"})
    assert device.model == "dreame.mower.g2422"


@pytest.mark.asyncio
async def test_mowing_settings_leave_out_ai_recognition_without_a_camera(device):
    """A mower without a camera carries the AI slot but does not act on it, so it is not reported."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    _load_two_map_vector_map(device)
    device._cloud_device.action_result, _ = _mowing_preference_responder()
    _learn_lidar_only_model(device)

    assert await device.refresh_mowing_preferences() is True

    settings = device.mowing_settings[0]
    assert "ai_obstacle_recognition" not in settings
    assert settings["lidar_obstacle_recognition"] is True
    assert settings["obstacle_distance"] == 20


@pytest.mark.asyncio
async def test_set_mowing_settings_refuses_ai_recognition_without_a_camera(device):
    """Asking a mower without a camera for AI recognition writes nothing."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    _load_two_map_vector_map(device)
    device._cloud_device.action_result, writes = _mowing_preference_responder()
    _learn_lidar_only_model(device)

    with pytest.raises(ValueError, match="AI obstacle recognition"):
        await device.set_mowing_settings({"ai_obstacle_recognition": ["humans"]})

    assert writes == []


@pytest.mark.asyncio
async def test_set_mowing_settings_turns_edge_avoidance_off_with_the_lidar_without_a_camera(device):
    """Without a camera the LiDAR is the only recognition, whatever the AI slot holds."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    _load_two_map_vector_map(device)
    device._cloud_device.action_result, writes = _mowing_preference_responder()
    _learn_lidar_only_model(device)

    await device.set_mowing_settings({"lidar_obstacle_recognition": False})

    assert writes[0][9] == 0
    assert writes[0][12] == 0
    assert writes[0][15] == 7  # the slot itself is left as it was


def _learn_fixed_disc_model(device):
    """Let the device learn, as it does from the cloud, that its blade disc cannot shift."""
    device._update_device_state_from_info({"model": "dreame.mower.g2420"})
    assert device.model == "dreame.mower.g2420"


@pytest.mark.asyncio
async def test_settings_leave_out_the_blade_offset_on_a_fixed_disc(device):
    """A fixed blade disc carries the offset slot but does not act on it, so it is not reported."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    _load_two_map_vector_map(device)
    device._cloud_device.action_result, _ = _mowing_preference_responder()
    _learn_fixed_disc_model(device)

    assert await device.refresh_mowing_preferences() is True

    settings = device.mowing_settings[0]
    assert "edge_blade_offset" not in settings
    assert settings["edge_mowing_auto"] is True
    assert settings["ai_obstacle_recognition"] == ["humans", "animals", "objects"]
    assert device.edge_mowing_settings == {"edge_mowing_auto": True, "edge_mowing_safe": True}


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [
    lambda device: device.set_mowing_settings({"edge_blade_offset": True}),
    lambda device: device.set_edge_mowing_settings(blade_offset=False),
])
async def test_setting_the_blade_offset_is_refused_on_a_fixed_disc(device, change):
    """Asking a fixed blade disc to shift writes nothing."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    _load_two_map_vector_map(device)
    device._cloud_device.action_result, writes = _mowing_preference_responder()
    _learn_fixed_disc_model(device)

    with pytest.raises(ValueError, match="edge blade offset"):
        await change(device)

    assert writes == []


@pytest.mark.asyncio
async def test_other_edge_settings_still_change_on_a_fixed_disc(device):
    """Only the blade offset is refused; the slot itself is left as it was."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    _load_two_map_vector_map(device)
    device._cloud_device.action_result, writes = _mowing_preference_responder()
    _learn_fixed_disc_model(device)

    assert await device.set_mowing_settings({"edge_mowing_auto": False}) is True

    assert writes[0][7] == 0
    assert writes[0][10] == 1


@pytest.mark.asyncio
async def test_zone_edge_settings_leave_out_the_blade_offset_on_a_fixed_disc(device):
    """The per-zone records of a fixed blade disc do not report the offset either."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    _load_zoned_vector_map(device)
    device._cloud_device.action_result, _ = _preference_responder(
        mode=1,
        configured_area_ids=(0, 1),
        records={1: list(_MOWING_PREFERENCE_RECORD)},
    )
    _learn_fixed_disc_model(device)

    await device.refresh_zone_mowing_preferences()

    assert device.zone_edge_mowing_settings[1] == {"edge_mowing_auto": True, "edge_mowing_safe": True}


@pytest.mark.asyncio
@pytest.mark.parametrize("settings", [
    {"turning_method": "lawn_care"},  # beyond the end of this record
    {"obstacle_height": 12},
    {"obstacle_distance": 5},
    {"efficiency": "fast"},
    {"ai_obstacle_recognition": ["cats"]},
])
async def test_set_mowing_settings_refuses_what_the_mower_does_not_take(device, settings):
    """A setting the record lacks, or a value it does not take, writes nothing."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    _load_two_map_vector_map(device)
    device._cloud_device.action_result, writes = _mowing_preference_responder()

    with pytest.raises(ValueError):
        await device.set_mowing_settings(settings)

    assert writes == []


@pytest.mark.asyncio
async def test_set_mowing_settings_writes_the_turning_method_of_a_full_record(device):
    """Firmware with the full record carries the turning method."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    _load_two_map_vector_map(device)
    record = [*_MOWING_PREFERENCE_RECORD, 2, 0, 0, 30]
    device._cloud_device.action_result, writes = _mowing_preference_responder(record)

    assert await device.set_mowing_settings({"turning_method": "lawn_care"}) is True

    assert writes[0][19] == 1
    assert device.mowing_settings[0]["turning_method"] == "lawn_care"


@pytest.mark.asyncio
async def test_set_mowing_settings_for_a_zone_writes_that_zones_record(device):
    """A zone's settings go into the zone's own record."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    _load_zoned_vector_map(device)
    device._cloud_device.action_result, calls = _preference_responder(mode=1)

    result = await device.set_mowing_settings({"efficiency": "standard"}, zone_id=2)

    assert result is True
    assert [write[2] for write in calls["writes"]] == [2]
    assert calls["writes"][0][3] == 0
    assert device.mowing_settings[2]["efficiency"] == "standard"


@pytest.mark.asyncio
async def test_switching_to_per_zone_records_gives_zones_without_one_a_copy(device):
    """A zone without a record would fall back to the device defaults."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    _load_zoned_vector_map(device)
    zone_one = list(_MOWING_PREFERENCE_RECORD)
    zone_one[4] = 35
    device._cloud_device.action_result, calls = _preference_responder(
        mode=0, configured_area_ids=(0, 1), records={1: zone_one}
    )

    assert await device.set_mowing_preference_mode(MowingPreferenceMode.PER_ZONE) is True

    # Zone 1 keeps its own record; zones 2 and 3 start from the map-wide one.
    assert [write[2] for write in calls["writes"]] == [2, 3]
    assert all(write[4] == _MOWING_PREFERENCE_RECORD[4] for write in calls["writes"])
    assert calls["modes"] == [{"idx": 0, "value": 1}]
    assert device.mowing_preference_mode == MowingPreferenceMode.PER_ZONE


@pytest.mark.asyncio
async def test_mowing_settings_carry_the_records_of_the_zones(device):
    """A full read reports each zone's own record next to the map-wide one."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    _load_zoned_vector_map(device)
    zone_three = list(_MOWING_PREFERENCE_RECORD)
    zone_three[3] = 0
    device._cloud_device.action_result, _ = _preference_responder(
        mode=1, configured_area_ids=(0, 3), records={3: zone_three}
    )

    await device.refresh_mowing_preferences()
    await device.refresh_zone_mowing_preferences()

    assert sorted(device.mowing_settings) == [0, 3]
    assert device.mowing_settings[0]["efficiency"] == "efficient"
    assert device.mowing_settings[3]["efficiency"] == "standard"


_REAL_OPEN = io.open


@pytest.mark.asyncio
async def test_read_work_totals_reads_the_totals_of_the_log(device):
    device._cloud_device.set_connected_state(True)
    await device.connect()
    device._cloud_device.action_result = {
        "code": 0,
        "out": [{"r": 0, "d": {"area": 17469, "time": 12850, "count": 356, "start": 1704038400}}],
    }

    assert device.read_work_totals() == {"area": 17469, "time": 12850, "count": 356, "start": 1704038400}
    assert device._cloud_device.action_calls[-1][2] == [{"m": "g", "t": "MIHIS"}]


@pytest.mark.asyncio
async def test_work_log_details_come_only_from_listed_tasks(device, tmp_path):
    """A file the log did not list is refused; a kept copy is read without downloading."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    file = "ali_dreame/2026/10/09/X/task.json"
    history = [
        {"piid": 1, "value": 100},
        {"piid": 7, "value": 1},
        {"piid": 8, "value": 1791540000},
        {"piid": 9, "value": file},
    ]
    device._cloud_device.event_history_result = [{"history": json.dumps(history)}]
    device._hass_config_dir = str(tmp_path)
    kept = tmp_path / "dreame_mower" / "cloud_files" / file
    kept.parent.mkdir(parents=True)
    kept.write_text(json.dumps({"start": 1, "end": 2, "time": 1, "areas": 3.5, "mode": 100, "result": 1, "faults": [[5, 56]]}))

    with pytest.raises(ValueError):
        device.read_work_log_details(file)

    entries = device.read_work_log(1704038400)
    assert [entry["file"] for entry in entries] == [file]
    assert device._cloud_device.event_history_calls == [(4, 1, 1704038400, 500)]

    with patch("builtins.open", _REAL_OPEN):
        details = device.read_work_log_details(file)

    assert details["area"] == 3.5
    assert details["result"] == "complete"
    assert details["faults"][0]["code"] == 56
    assert details["faults"][0]["description"]
    with pytest.raises(ValueError):
        device.read_work_log_details("ali_dreame/other.json")

    # A file that does not parse leaves the task without details.
    kept.write_text(json.dumps({"map": None, "faults": None}))
    with patch("builtins.open", _REAL_OPEN):
        assert device.read_work_log_details(file) is None


async def test_work_log_details_stay_readable_for_tasks_of_earlier_reads(device, tmp_path):
    """A later read that lists only newer tasks, or a kept log, leaves older tasks readable."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    device._hass_config_dir = str(tmp_path)
    older, newer, kept = "ali_dreame/older.json", "ali_dreame/newer.json", "ali_dreame/kept.json"

    def listing(start, file):
        history = [{"piid": 1, "value": 100}, {"piid": 7, "value": 1}, {"piid": 8, "value": start}, {"piid": 9, "value": file}]
        return [{"history": json.dumps(history)}]

    device._cloud_device.event_history_result = listing(1791000000, older)
    device.read_work_log(1704038400)
    device._cloud_device.event_history_result = listing(1791540000, newer)
    device.read_work_log(1791000000)
    device.remember_work_log_files([kept])

    for file in (older, newer, kept):
        path = tmp_path / "dreame_mower" / "cloud_files" / file
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"start": 1, "end": 2, "time": 1, "areas": 3.5, "mode": 100, "result": 1}))
        with patch("builtins.open", _REAL_OPEN):
            assert device.read_work_log_details(file)["area"] == 3.5


def test_an_obstacle_photo_is_asked_for_until_the_mower_sends_it(device, tmp_path):
    device._hass_config_dir = str(tmp_path)
    device._ai_obstacles = [{"id": "p", "type": 0, "x": 0, "y": 0, "confidence": 95, "image": "p"}]
    answers = [(None, True), (None, True), (b"\xff\xd8\xff\xd9", False)]
    asked = []

    def get_device_file(filename, kind, timeout):
        asked.append((filename, kind))
        return answers.pop(0)

    device._cloud_device.get_device_file = get_device_file

    with patch("builtins.open", _REAL_OPEN):
        photo = device.read_obstacle_photo("p")

    assert asked == [("p.jpg", "ai_obs")] * 3
    assert photo == {"image": base64.b64encode(b"\xff\xd8\xff\xd9").decode(), "boxes": [], "width": 640, "height": 360}
    # It is kept, outside of what the web server hands out.
    assert (tmp_path / "dreame_mower" / "obstacle_photos" / str(device._device_id) / "p.jpg").read_bytes() == b"\xff\xd8\xff\xd9"


def test_an_obstacle_photo_is_given_up_on(device, tmp_path):
    device._hass_config_dir = str(tmp_path)
    device._ai_obstacles = [{"id": "p", "type": 0, "x": 0, "y": 0, "confidence": 95, "image": "p"}]
    calls = []
    device._cloud_device.get_device_file = lambda filename, kind, timeout: calls.append(1) or (None, True)

    with patch("builtins.open", _REAL_OPEN):
        assert device.read_obstacle_photo("p") is None
        assert len(calls) == 5

        calls.clear()
        device._cloud_device.get_device_file = lambda filename, kind, timeout: calls.append(1) or (None, False)
        assert device.read_obstacle_photo("p") is None
    assert len(calls) == 1


def test_only_photos_of_reported_obstacles_are_fetched(device):
    device._ai_obstacles = [
        {"id": "p", "type": 0, "x": 0, "y": 0, "confidence": 95, "image": "p"},
        {"id": "q", "type": 0, "x": 0, "y": 0, "confidence": 95, "image": "../q"},
    ]

    for image in ("../other", "../q"):
        with pytest.raises(ValueError):
            device.read_obstacle_photo(image)


def test_a_photo_kept_before_is_not_asked_for_again(device, tmp_path):
    device._hass_config_dir = str(tmp_path)
    device._ai_obstacles = [{"id": "p", "type": 0, "x": 0, "y": 0, "confidence": 95, "image": "p"}]
    calls = []
    device._cloud_device.get_device_file = lambda filename, kind, timeout: calls.append(1) or (b"\xff\xd8\xff\xd9", False)

    with patch("builtins.open", _REAL_OPEN):
        first = device.read_obstacle_photo("p")
        assert device.read_obstacle_photo("p") == first

    assert len(calls) == 1


@pytest.mark.asyncio
async def test_photos_of_a_task_in_the_work_log_may_be_fetched(device, tmp_path):
    """An obstacle the mower no longer reports keeps its photo in the task it was met in."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    file = "ali_dreame/2026/10/13/X/task.json"
    history = [{"piid": 1, "value": 100}, {"piid": 7, "value": 1}, {"piid": 8, "value": 1}, {"piid": 9, "value": file}]
    device._cloud_device.event_history_result = [{"history": json.dumps(history)}]
    device._hass_config_dir = str(tmp_path)
    kept = tmp_path / "dreame_mower" / "cloud_files" / file
    kept.parent.mkdir(parents=True)
    kept.write_text(json.dumps({"ai_obstacle": [[[0, 10], [0, 10], 95, 0, "gone", 0, "gone"]]}))
    device._cloud_device.get_device_file = lambda filename, kind, timeout: (b"\xff\xd8\xff\xd9", False)

    with pytest.raises(ValueError):
        device.read_obstacle_photo("gone")

    device.read_work_log(0)
    with patch("builtins.open", _REAL_OPEN):
        device.read_work_log_details(file)
        assert device.read_obstacle_photo("gone") is not None


def test_a_pushed_obstacle_survives_a_list_read_that_missed_it(device):
    """An obstacle pushed while the list was being read is kept."""
    pushed = {"type": "ai", "obs": [[0, 10], [0, 10], 90, 1, "new", 0, "new"]}
    listed = [[[100, 200], [100, 200], 80, 0, "old", 0, "old"]]

    def responder(siid, aiid, parameters, retry_count):
        payload = parameters[0]
        if payload["t"] == "AIOBS":
            device._add_ai_obstacle(pushed)
            return {"code": 0, "out": [{"r": 0, "d": {"obs": listed}}]}
        return {"code": 0, "out": [{"r": 0, "d": {"obstacle": []}}]}

    device._cloud_device.set_connected_state(True)
    device._cloud_device.action_result = responder

    device.refresh_obstacles()

    assert sorted(obstacle["image"] for obstacle in device.ai_obstacles) == ["new", "old"]


def test_a_pushed_obstacle_without_an_id_is_told_apart_by_where_it_is(device):
    device._add_ai_obstacle({"type": "ai", "obs": [[0, 10], [0, 10], 90, 1]})
    device._add_ai_obstacle({"type": "ai", "obs": [[50, 60], [50, 60], 90, 1]})
    device._add_ai_obstacle({"type": "ai", "obs": [[0, 10], [0, 10], 90, 1]})

    assert [(obstacle["x"], obstacle["y"]) for obstacle in device.ai_obstacles] == [(5, 5), (55, 55)]



@pytest.mark.asyncio
async def test_a_task_shows_obstacles_the_mower_dropped_before_it_ended(device, tmp_path):
    """The task's file leaves out an obstacle the mower found gone again."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    device._hass_config_dir = str(tmp_path)
    file = "ali_dreame/2026/10/13/X/task.json"
    history = [{"piid": 1, "value": 100}, {"piid": 7, "value": 1}, {"piid": 8, "value": 1000}, {"piid": 9, "value": file}]
    device._cloud_device.event_history_result = [{"history": json.dumps(history)}]
    kept = tmp_path / "dreame_mower" / "cloud_files" / file
    kept.parent.mkdir(parents=True)
    kept.write_text(json.dumps({"start": 1000, "end": 2000, "ai_obstacle": []}))

    with patch("builtins.open", _REAL_OPEN):
        # Seen while mowing: one during the task, one long after it.
        device._add_ai_obstacle({"type": "ai", "obs": [[0, 10], [0, 10], 95, 0, "1500.1_0", 0, "1500.1_0"]})
        device._add_ai_obstacle({"type": "ai", "obs": [[50, 60], [50, 60], 90, 1, "9000.2_0", 0, "9000.2_0"]})
        # A restart forgets what it held, not what it kept.
        device._seen_ai_obstacles = None
        device.read_work_log(0)
        details = device.read_work_log_details(file)

    assert [obstacle["image"] for obstacle in details["obstacles"]] == ["1500.1_0"]
    assert details["obstacles"][0]["kind"] == "ai"
    assert "1500.1_0" in device._work_log_photos



@pytest.mark.asyncio
async def test_the_work_log_counts_the_photographed_obstacles_of_a_task(device, tmp_path):
    """Counted from what was seen while a task ran, or from its file when at hand."""
    device._cloud_device.set_connected_state(True)
    await device.connect()
    seen_task = [{"piid": 1, "value": 100}, {"piid": 2, "value": 10}, {"piid": 8, "value": 1000}, {"piid": 9, "value": "ali_dreame/a.json"}]
    filed_task = [{"piid": 1, "value": 100}, {"piid": 2, "value": 10}, {"piid": 8, "value": 5000}, {"piid": 9, "value": "ali_dreame/b.json"}]
    device._cloud_device.event_history_result = [{"history": json.dumps(seen_task)}, {"history": json.dumps(filed_task)}]
    filed = tmp_path / "dreame_mower" / "cloud_files" / "ali_dreame" / "b.json"
    filed.parent.mkdir(parents=True)
    filed.write_text(json.dumps({"ai_obstacle": [[[0], [0], 90, 0, "5100.1_0", 0, 1], [[0], [0], 90, 0, "", 0, 2]]}))

    with patch("builtins.open", _REAL_OPEN):
        # Seen during the first task (it ends at 1000 + 10 min), and after it.
        device._add_ai_obstacle({"type": "ai", "obs": [[0, 10], [0, 10], 95, 0, "1590.1_0", 0, "1590.1_0"]})
        device._add_ai_obstacle({"type": "ai", "obs": [[50, 60], [50, 60], 90, 1, "1700.2_0", 0, "1700.2_0"]})
        entries = device.read_work_log(0)

    assert {entry["start"]: entry["photos"] for entry in entries} == {5000: 1, 1000: 1}


def test_obstacles_read_from_the_list_are_remembered(device, tmp_path):
    def responder(siid, aiid, parameters, retry_count):
        if parameters[0]["t"] == "AIOBS":
            return {"code": 0, "out": [{"r": 0, "d": {"obs": [[[0, 10], [0, 10], 80, 0, "1500.1_0", 0, "x"]]}}]}
        return {"code": 0, "out": [{"r": 0, "d": {"obstacle": []}}]}

    device._cloud_device.set_connected_state(True)
    device._cloud_device.action_result = responder

    with patch("builtins.open", _REAL_OPEN):
        device.refresh_obstacles()
        device._seen_ai_obstacles = None
        assert list(device._seen()) == ["1500.1_0"]


def test_the_oldest_obstacles_seen_make_room(device):
    with patch("builtins.open", _REAL_OPEN), patch("custom_components.dreame_mower.dreame.device.AI_OBSTACLES_SEEN_LIMIT", 2):
        for taken in (300, 100, 200):
            device._add_ai_obstacle({"type": "ai", "obs": [[taken, taken], [0, 0], 90, 0, f"{taken}.0_0", 0, f"{taken}.0_0"]})
        device._seen_ai_obstacles = None
        assert sorted(device._seen()) == ["200.0_0", "300.0_0"]


def test_unreadable_obstacles_seen_before_start_over(device, tmp_path, caplog):
    seen = tmp_path / "dreame_mower" / "obstacle_photos" / str(device._device_id) / "seen.json"
    seen.parent.mkdir(parents=True)
    seen.write_text('{"not": "a list"')

    with patch("builtins.open", _REAL_OPEN), caplog.at_level(logging.WARNING):
        assert device._seen() == {}
    assert "start over" in caplog.text


@pytest.mark.asyncio
async def test_a_task_counts_its_listed_and_its_seen_photos_together(device, tmp_path):
    device._cloud_device.set_connected_state(True)
    await device.connect()
    task = [{"piid": 1, "value": 100}, {"piid": 2, "value": 10}, {"piid": 8, "value": 1000}, {"piid": 9, "value": "ali_dreame/a.json"}]
    device._cloud_device.event_history_result = [{"history": json.dumps(task)}]
    filed = tmp_path / "dreame_mower" / "cloud_files" / "ali_dreame" / "a.json"
    filed.parent.mkdir(parents=True)
    filed.write_text(json.dumps({"ai_obstacle": [
        [[0], [0], 90, 0, "1100.1_0", 0, 1],
        [[0], [0], 90, 0, "1200.1_0", 1, 2],  # ignored by the user
    ]}))

    with patch("builtins.open", _REAL_OPEN):
        device._add_ai_obstacle({"type": "ai", "obs": [[0, 10], [0, 10], 95, 0, "1100.1_0", 0, "1100.1_0"]})
        device._add_ai_obstacle({"type": "ai", "obs": [[50, 60], [50, 60], 90, 1, "1300.2_0", 0, "1300.2_0"]})
        entries = device.read_work_log(0)

    assert entries[0]["photos"] == 2


@pytest.mark.asyncio
async def test_a_task_without_a_usable_duration_still_lists(device):
    device._cloud_device.set_connected_state(True)
    await device.connect()
    task = [{"piid": 1, "value": 100}, {"piid": 2, "value": "long"}, {"piid": 8, "value": 1000}]
    device._cloud_device.event_history_result = [{"history": json.dumps(task)}]

    assert device.read_work_log(0)[0]["photos"] == 0


def test_a_task_file_named_outside_its_folder_is_not_read(device):
    device._work_log_files = {"../../secrets.yaml"}

    with pytest.raises(ValueError):
        device.read_work_log_details("../../secrets.yaml")


def test_obstacles_seen_before_that_lack_a_place_are_left_out(device, tmp_path):
    seen = tmp_path / "dreame_mower" / "obstacle_photos" / str(device._device_id) / "seen.json"
    seen.parent.mkdir(parents=True)
    seen.write_text(json.dumps([
        {"image": "1.0_0", "x": 1, "y": 2, "type": 0},
        {"image": "2.0_0", "x": "far", "y": 2, "type": 0},
        {"image": "3.0_0", "y": 2, "type": 0},
        {"image": 4, "x": 1, "y": 2, "type": 0},
    ]))

    with patch("builtins.open", _REAL_OPEN):
        assert list(device._seen()) == ["1.0_0"]


def test_a_kept_photo_comes_while_another_is_being_fetched(device, tmp_path):
    device._ai_obstacles = [{"id": "p", "type": 0, "x": 0, "y": 0, "confidence": 95, "image": "p"}]
    kept = tmp_path / "dreame_mower" / "obstacle_photos" / str(device._device_id) / "p.jpg"
    kept.parent.mkdir(parents=True)
    kept.write_bytes(b"\xff\xd8\xff\xd9")
    result = {}

    def read():
        with patch("builtins.open", _REAL_OPEN):
            result["photo"] = device.read_obstacle_photo("p")

    device._photo_lock.acquire()
    try:
        reader = threading.Thread(target=read)
        reader.start()
        reader.join(timeout=5)
        assert not reader.is_alive()
    finally:
        device._photo_lock.release()
    assert result["photo"]["image"] == base64.b64encode(b"\xff\xd8\xff\xd9").decode()


def _answering(device, answers=None):
    """A mower that confirms each 2:50 action with a TASK report, as it does."""
    sent = []

    def responder(siid, aiid, parameters, retry_count):
        payload = parameters[0]
        sent.append(payload)
        answer = {"o": payload["o"], "exe": True, "status": True, "error": 0}
        answer.update((answers or {}).get(payload["o"], {}))
        device._deliver_task_answer({"t": "TASK", "d": answer})
        return {"code": 0, "out": [{"r": 0}]}

    device._cloud_device.set_connected_state(True)
    device._cloud_device.action_result = responder
    device.fetch_vector_map = Mock()
    return sent


@pytest.mark.asyncio
async def test_a_map_change_is_made_in_the_edit_mode(device):
    sent = _answering(device, {215: {"id": 101}})

    zone_id = await device.set_no_go_zone("rectangle", [[-3800, -6000], [-3400, -5600]])

    assert zone_id == 101
    assert [payload["o"] for payload in sent] == [204, 215, 201]
    assert sent[2]["p"] == 1
    device.fetch_vector_map.assert_called_once()


@pytest.mark.asyncio
async def test_the_edit_mode_is_left_when_the_mower_refuses_a_change(device):
    sent = _answering(device, {214: {"status": False, "error": -3}})

    with pytest.raises(ValueError, match="within one zone"):
        await device.set_spot_area([0, 0, 1000, 1000])

    assert [payload["o"] for payload in sent] == [204, 214, 201]


@pytest.mark.asyncio
async def test_the_map_is_not_changed_while_the_mower_works(device):
    sent = _answering(device)

    with patch.object(type(device), "mowing_session_active", new_callable=PropertyMock, return_value=True):
        with pytest.raises(ValueError, match="not mowing"):
            await device.delete_map_item("no_go_zone", 101)

    assert sent == []


@pytest.mark.asyncio
async def test_an_unconfirmed_change_is_reported(device):
    device._cloud_device.set_connected_state(True)
    device._cloud_device.action_result = {"code": 0, "out": [{"r": 0}]}
    device.fetch_vector_map = Mock()

    with patch("custom_components.dreame_mower.dreame.device.MAP_EDIT_ANSWER_SECONDS", 0.05):
        with pytest.raises(DreameCommandError, match="did not confirm"):
            await device.rename_zone(1, "Front")


@pytest.mark.asyncio
async def test_zones_are_split_and_merged_with_the_ids_the_mower_gives(device):
    _answering(device, {220: {"ids": [3, 4]}, 221: {"id": 5}})

    assert await device.split_zone(1, [0, 0, 1000, 0]) == [3, 4]
    assert await device.merge_zones([3, 4]) == 5


@pytest.mark.asyncio
async def test_maps_are_renamed_and_deleted_without_the_edit_mode(device):
    sent = _answering(device)
    _load_two_map_vector_map(device)

    # The deleted map leaves the mower's list a moment after it confirmed.
    device._read_map_slots = Mock(side_effect=[[{"index": 0}, {"index": 1}], [{"index": 0}]])

    await device.rename_map(2, "Back")
    with patch("custom_components.dreame_mower.dreame.device.MAP_SLOTS_SETTLE_SECONDS", 0):
        await device.delete_map(2)

    assert [(payload["o"], payload["d"]) for payload in sent] == [(210, {"idx": 1, "name": "Back"}), (207, {"idx": 1})]
    assert device._read_map_slots.call_count == 2
    assert device.fetch_vector_map.call_count == 2  # after the rename, and once the delete shows



@pytest.mark.asyncio
async def test_a_refusal_is_told_even_when_leaving_the_edit_mode_fails(device):
    """Why the change failed is what the user needs to hear."""
    sent = []

    def responder(siid, aiid, parameters, retry_count):
        payload = parameters[0]
        sent.append(payload["o"])
        if payload["o"] != 201:  # the exit goes unconfirmed
            answer = {"o": payload["o"], "status": payload["o"] != 214, "error": -3 if payload["o"] == 214 else 0}
            device._deliver_task_answer({"t": "TASK", "d": answer})
        return {"code": 0, "out": [{"r": 0}]}

    device._cloud_device.set_connected_state(True)
    device._cloud_device.action_result = responder
    device.fetch_vector_map = Mock()

    with patch("custom_components.dreame_mower.dreame.device.MAP_EDIT_ANSWER_SECONDS", 0.05):
        with pytest.raises(ValueError, match="within one zone"):
            await device.set_spot_area([0, 0, 1000, 1000])

    assert sent == [204, 214, 201]


@pytest.mark.asyncio
async def test_the_edit_mode_is_left_when_entering_it_went_unconfirmed(device):
    sent = []

    def responder(siid, aiid, parameters, retry_count):
        sent.append(parameters[0]["o"])
        return {"code": 0, "out": [{"r": 0}]}

    device._cloud_device.set_connected_state(True)
    device._cloud_device.action_result = responder
    device.fetch_vector_map = Mock()

    with patch("custom_components.dreame_mower.dreame.device.MAP_EDIT_ANSWER_SECONDS", 0.05):
        with pytest.raises(DreameCommandError, match="map edit start"):
            await device.rename_zone(1, "Front")

    assert sent == [204, 201]


@pytest.mark.asyncio
async def test_a_confirmation_of_another_action_is_not_taken_for_the_one_waited_for(device):
    sent = []

    def responder(siid, aiid, parameters, retry_count):
        sent.append(parameters[0]["o"])
        device._deliver_task_answer({"t": "TASK", "d": {"o": 100, "status": True}})
        return {"code": 0, "out": [{"r": 0}]}

    device._cloud_device.set_connected_state(True)
    device._cloud_device.action_result = responder

    with patch("custom_components.dreame_mower.dreame.device.MAP_EDIT_ANSWER_SECONDS", 0.05):
        with pytest.raises(DreameCommandError, match="did not confirm"):
            await device._command("map edit start", {"m": "a", "p": 0, "o": 204})


@pytest.mark.asyncio
async def test_a_map_is_not_renamed_while_the_mower_works(device):
    sent = _answering(device)
    _load_two_map_vector_map(device)

    with patch.object(type(device), "mowing_session_active", new_callable=PropertyMock, return_value=True):
        with pytest.raises(ValueError, match="not mowing"):
            await device.rename_map(2, "Back")

    assert sent == []



def test_the_map_list_tells_which_maps_have_a_backup(device):
    """A slot row is [index, is current, holds a map, has a backup]."""
    def responder(siid, aiid, parameters, retry_count):
        payload = parameters[0]
        if payload["t"] == "MAPL":
            return {"code": 0, "out": [{"r": 0, "d": [[0, 1, 1, 0], [1, 0, 1, 1], [2, 0, 0, 1]]}]}
        return {"code": 0, "out": [{"r": 0, "d": {"hash": "h", "size": 10}}]}

    device._cloud_device.set_connected_state(True)
    device._cloud_device.action_result = responder

    slots = device._read_map_slots()

    assert [slot["index"] for slot in slots] == [0, 1]
    # A deleted map's slot can keep its backup too.
    assert device._map_backups == {1, 2}



@pytest.mark.asyncio
async def test_a_backed_up_map_is_marked_as_such(device):
    _answering(device)
    _load_two_map_vector_map(device)
    device._current_map_id = 1

    await device.backup_map()

    assert [entry["has_backup"] for entry in device.available_maps] == [True, False]


def test_a_finished_patrol_does_not_finish_the_mowing_task(device):
    """A patrol has no lawn to finish: the mowing progress stays as it was."""
    device._pose_coverage_handler._progress_percent = 40.0
    patrol = {
        'method': 'event_occured',
        'params': {
            'siid': 4,
            'eiid': 1,
            'arguments': [{'piid': 1, 'value': 108}, {'piid': 7, 'value': 1}, {'piid': 10, 'value': 1}, {'piid': 12, 'value': 0}],
        },
    }

    device._handle_message(patrol)

    assert device.mowing_progress_percent == 40.0
    assert not device._mission_completed_event.is_set()


@pytest.mark.asyncio
async def test_errors_the_mower_reports_are_cleared(device):
    """Errors are cleared before warnings; a reminder to replace the blades and a finished task are left."""
    sent = []

    def responder(siid, aiid, parameters, retry_count):
        sent.append(parameters[0])
        return {"code": 0, "out": [{"r": 0}]}

    device._cloud_device.set_connected_state(True)
    device._cloud_device.action_result = responder
    # 28 blades worn, 31 failed to return, 37 path impassable, 48 task finished.
    device._misc_handler._property_1_1_handler._active_codes = frozenset({28, 31, 37, 48})

    assert device.current_problem == device._device_code_handler.describe(37)
    assert await device.clear_errors() is True
    assert [payload["d"]["fault"] for payload in sent] == [37, 31]
    assert all(payload["o"] == 11 for payload in sent)

    device._misc_handler._property_1_1_handler._active_codes = frozenset({28, 48})
    assert device.current_problem is None


@pytest.mark.asyncio
async def test_an_error_the_mower_keeps_is_reported(device):
    device._cloud_device.set_connected_state(True)
    device._cloud_device.action_result = lambda *args: None
    device._misc_handler._property_1_1_handler._active_codes = frozenset({9})

    assert await device.clear_errors() is False


def test_before_the_first_heartbeat_the_announced_error_is_the_problem(device):
    device._misc_handler._property_1_1_handler._active_codes = None
    device._device_code_handler.parse_value(9)
    assert device.current_problem == "Bumper error"


def test_the_current_code_is_the_one_that_matters_most_of_those_set(device):
    """An error before a warning, a warning before a reminder, a reminder before a notice."""
    handler = device._misc_handler._property_1_1_handler
    # 28 blades worn, 31 failed to return, 37 path impassable, 48 task finished.
    handler._active_codes = frozenset({28, 31, 37, 48})
    assert device.current_code == 37
    handler._active_codes = frozenset({28, 31, 48})
    assert device.current_code == 31
    handler._active_codes = frozenset({28, 48})
    assert device.current_code == 28
    handler._active_codes = frozenset()
    assert device.current_code == 0


def test_a_reminder_comes_before_a_lower_notice(device):
    # 0 is a notice on this model, 28 a reminder to replace the blades.
    device._misc_handler._property_1_1_handler._active_codes = frozenset({0, 28})
    assert device.current_code == 28


def test_the_current_code_follows_the_heartbeat_not_the_announced_code(device):
    """An announced code is no current code: it neither counts before the first heartbeat nor lingers after it."""
    device._misc_handler._property_1_1_handler._active_codes = None
    device._device_code_handler.parse_value(31)
    assert device.current_code is None

    device._misc_handler._property_1_1_handler._active_codes = frozenset()
    assert device.current_code == 0


def test_code_details_name_describe_and_type_a_code(device):
    assert device.code_details(31) == {
        "name": "BACK_CHARGE_FAILED",
        "description": "Failed to return for charging",
        "type": "warning",
    }
    assert device.code_details(9)["type"] == "error"
    assert device.code_details(0)["type"] == "info"
    assert device.code_details(250) == {
        "name": "Unknown Code 250",
        "description": "Unknown device code: 250",
        "type": "info",
    }



def _ai_obstacle(obstacle_id):
    return {"id": obstacle_id, "type": 99, "x": 0, "y": 0, "confidence": 90, "image": None, "bounds": [0, 0, 1, 1], "ignorable": True}


@pytest.mark.asyncio
async def test_an_ignored_obstacle_leaves_the_map(device):
    sent = []

    def responder(siid, aiid, parameters, retry_count):
        sent.append(parameters[0])
        return {"code": 0, "out": [{"m": "r", "obs": {"error": 0, "id": "7", "res": 1}, "r": 0}]}

    device._cloud_device.set_connected_state(True)
    device._cloud_device.action_result = responder
    device._ai_obstacles = [_ai_obstacle("1791887465.551000_0"), _ai_obstacle(8)]

    await device.ignore_ai_obstacle("1791887465.551000_0")

    assert sent == [{"m": "s", "t": "AIOBS", "d": {"id": "1791887465.551000_0", "type": "ignore"}}]
    assert [obstacle["id"] for obstacle in device.ai_obstacles] == [8]


@pytest.mark.asyncio
async def test_an_obstacle_the_mower_does_not_know_is_not_ignored(device):
    device._cloud_device.set_connected_state(True)
    device._cloud_device.action_result = lambda *args: {"code": 0, "out": [{"m": "r", "obs": {"error": 2, "id": "9", "res": 0}, "r": -3}]}
    device._ai_obstacles = [_ai_obstacle(9)]

    with pytest.raises(ValueError, match="does not know this obstacle"):
        await device.ignore_ai_obstacle(9)
    assert len(device.ai_obstacles) == 1


@pytest.mark.asyncio
async def test_an_obstacle_is_not_ignored_while_the_mower_mows(device):
    sent = []
    device._cloud_device.set_connected_state(True)
    device._cloud_device.action_result = lambda *args: sent.append(args) or None
    device._misc_handler._property_1_1_handler._robot_state = {"main_state": 4, "sub_state": 35}

    with pytest.raises(ValueError, match="does not mow"):
        await device.ignore_ai_obstacle(9)
    assert sent == []


@pytest.mark.asyncio
@pytest.mark.parametrize("known,asked", [(8, "8"), ("987654", 987654)])
async def test_an_obstacle_is_ignored_by_the_id_the_mower_gave_it(device, known, asked):
    """However the id comes in, the mower gets it back as it gave it."""
    sent = []

    def responder(siid, aiid, parameters, retry_count):
        sent.append(parameters[0])
        return {"code": 0, "out": [{"m": "r", "obs": {"error": 0, "id": str(known), "res": 1}, "r": 0}]}

    device._cloud_device.set_connected_state(True)
    device._cloud_device.action_result = responder
    # An obstacle without the mower's id, numbered by its place in the list.
    unnamed = {**_ai_obstacle(8), "ignorable": False}
    device._ai_obstacles = [_ai_obstacle(known), unnamed]

    await device.ignore_ai_obstacle(asked)

    assert sent[0]["d"]["id"] == known
    assert device.ai_obstacles == [unnamed]


@pytest.mark.asyncio
async def test_an_obstacle_the_mower_gives_no_answer_for_is_reported(device):
    device._cloud_device.set_connected_state(True)
    device._cloud_device.action_result = lambda *args: {"code": 0, "out": [{"m": "r", "r": 0}]}
    device._ai_obstacles = [_ai_obstacle(9)]

    with pytest.raises(ValueError, match="did not ignore"):
        await device.ignore_ai_obstacle(9)
    assert len(device.ai_obstacles) == 1


@pytest.mark.asyncio
async def test_a_deleted_map_comes_back_from_the_backup_in_its_empty_slot(device):
    sent = _answering(device)
    _load_two_map_vector_map(device)
    # Slots 1 and 2 hold the maps; slot 3 keeps only the backup of a deleted one.
    device._map_backups = {1, 2}
    device._held_map_slots = {0, 1}

    assert device.deleted_maps == [3]
    # Still empty when checked with the mower, then holding the map once restored.
    device._read_map_slots = Mock(side_effect=[[{"index": 0}, {"index": 1}], [{"index": 0}, {"index": 1}, {"index": 2}]])
    await device.restore_deleted_map(3)

    assert [(payload["o"], payload.get("d")) for payload in sent] == [(204, None), (209, {"idx": 2}), (201, None)]
    assert device._read_map_slots.call_count == 2
    assert device.fetch_vector_map.call_count == 2  # after the edit, and once the map shows


@pytest.mark.asyncio
async def test_the_maps_are_read_back_even_when_the_list_never_shows_the_change(device):
    _answering(device)
    _load_two_map_vector_map(device)
    device._read_map_slots = Mock(return_value=[{"index": 0}, {"index": 1}])

    with patch("custom_components.dreame_mower.dreame.device.MAP_SLOTS_SETTLE_SECONDS", 0):
        await device.delete_map(2)

    assert device._read_map_slots.call_count == 5
    device.fetch_vector_map.assert_called_once()


@pytest.mark.asyncio
async def test_a_slot_without_a_deleted_maps_backup_is_not_restored(device):
    sent = _answering(device)
    _load_two_map_vector_map(device)
    device._map_backups = {1}  # the backup of a map that is still there
    device._held_map_slots = {0, 1}

    assert device.deleted_maps == []
    with pytest.raises(ValueError, match="holds no backup of a deleted map"):
        await device.restore_deleted_map(2)
    assert sent == []



def test_a_map_that_could_not_be_read_is_not_taken_for_a_deleted_one(device):
    """Only the mower's list of its slots tells a deleted map; the maps read may lack one."""
    device._vector_map = SimpleNamespace(available_maps=[SimpleNamespace(map_id=1, map_index=0, name="Front", total_area=25.0)])
    device._map_backups = {1}
    device._held_map_slots = {0, 1}

    assert device.deleted_maps == []


def test_the_backups_of_a_mower_without_any_map_are_still_offered(device):
    device._vector_map = None
    device._map_backups = {0}
    device._held_map_slots = set()

    assert device.deleted_maps == [1]


@pytest.mark.asyncio
async def test_a_slot_that_holds_a_map_again_is_not_restored_into(device):
    """A backup put back into a slot that holds a map would overwrite that map."""
    sent = _answering(device)
    _load_two_map_vector_map(device)
    device._map_backups = {2}
    device._held_map_slots = {0, 1}

    def mower_slots():
        device._held_map_slots = {0, 1, 2}
        return [{"index": 0}, {"index": 1}, {"index": 2}]

    device._read_map_slots = Mock(side_effect=mower_slots)

    with pytest.raises(ValueError, match="holds no backup of a deleted map"):
        await device.restore_deleted_map(3)
    assert sent == []


@pytest.mark.asyncio
async def test_a_failing_read_of_the_slots_does_not_undo_a_delete(device):
    _answering(device)
    _load_two_map_vector_map(device)
    device._read_map_slots = Mock(side_effect=[TimeoutError("slow link"), [{"index": 0}]])

    with patch("custom_components.dreame_mower.dreame.device.MAP_SLOTS_SETTLE_SECONDS", 0):
        await device.delete_map(2)

    assert device._read_map_slots.call_count == 2
    device.fetch_vector_map.assert_called_once()


@pytest.mark.asyncio
async def test_an_offline_mower_is_not_asked_for_its_slots_after_a_delete(device):
    _answering(device)
    _load_two_map_vector_map(device)
    device._read_map_slots = Mock()
    device._online = False

    await device.delete_map(2)

    device._read_map_slots.assert_not_called()
    device.fetch_vector_map.assert_called_once()


def test_an_offline_mower_is_not_asked_for_its_point_clouds(device):
    from custom_components.dreame_mower.dreame.point_cloud import PointCloudError

    device._cloud_device.set_connected_state(True)
    device._online = False

    with pytest.raises(PointCloudError, match="offline"):
        device.read_point_cloud_names()

    assert device._cloud_device.action_calls == []


def test_an_online_mower_lists_its_point_clouds(device):
    device._cloud_device.set_connected_state(True)
    device._online = True
    device._cloud_device.action_result = lambda *_: {"out": [{"d": {"name": ["ali_dreame/a/map0.bin", ""]}}]}

    assert device.read_point_cloud_names() == ["ali_dreame/a/map0.bin", None]
    assert device._cloud_device.action_calls[0][2] == [{"m": "g", "t": "OBJ", "d": {"type": "3dmap"}}]



@pytest.mark.asyncio
@pytest.mark.parametrize("point_id,heading,sent", [(1, None, 0.5), (1, 180.0, 1.0), (None, None, 0.0)])
async def test_a_moved_maintenance_point_keeps_the_way_it_faces(device, point_id, heading, sent):
    from custom_components.dreame_mower.dreame.map_data_parser import MowerMaintenancePoint

    payloads = _answering(device, {224: {"id": 1}})
    device._vector_map = SimpleNamespace(
        maintenance_points=[MowerMaintenancePoint(point_id=1, x=-2270, y=30, heading=90.0)], available_maps=[], maps=None
    )

    await device.set_maintenance_point(-2000, 30, heading, point_id)

    (change,) = [payload for payload in payloads if payload["o"] == 224]
    assert change["d"]["points"][2] == sent


def test_a_map_whose_headings_could_not_be_read_is_read_again_next_time(device):
    """The stored copy stands in, but the next check asks the mower once more."""
    fixture = _device_map_fixture()
    _connect_with_stored_maps(device, fixture["cache"])
    device._cloud_device.action_result, reads = _map_responder(fixture["map_list"], _fixture_documents(fixture), failing=("MAPD",))

    assert device.fetch_vector_map() is True

    assert [point.heading for point in device.vector_map.maintenance_points] == [None]
    assert device._map_hashes[0] == ""  # so refresh_changed_vector_map reads it again


@pytest.mark.asyncio
async def test_a_point_whose_heading_is_not_known_is_read_before_it_is_moved(device):
    from custom_components.dreame_mower.dreame.map_data_parser import MowerMaintenancePoint

    payloads = _answering(device, {224: {"id": 1}})
    device._vector_map = SimpleNamespace(
        maintenance_points=[MowerMaintenancePoint(point_id=1, x=-2270, y=30)], available_maps=[], maps=None, map_index=0
    )
    fresh = SimpleNamespace(maintenance_points=[MowerMaintenancePoint(point_id=1, x=-2270, y=30, heading=270.0)], md5sum="h")
    device._read_device_map = Mock(return_value=fresh)

    await device.set_maintenance_point(-2000, 30, None, 1)

    (change,) = [payload for payload in payloads if payload["o"] == 224]
    assert change["d"]["points"][2] == 1.5


@pytest.mark.asyncio
async def test_a_point_is_not_turned_when_its_heading_cannot_be_read(device):
    from custom_components.dreame_mower.dreame.map_data_parser import MowerMaintenancePoint

    payloads = _answering(device, {224: {"id": 1}})
    device._vector_map = SimpleNamespace(
        maintenance_points=[MowerMaintenancePoint(point_id=1, x=-2270, y=30)], available_maps=[], maps=None, map_index=0
    )
    device._read_device_map = Mock(return_value=None)

    with pytest.raises(ValueError, match="give its heading"):
        await device.set_maintenance_point(-2000, 30, None, 1)
    assert payloads == []



@pytest.mark.parametrize("resume,expected", [(None, {}), (True, {"need_bp": True}), (False, {"need_bp": False})])
def test_a_start_tells_the_mower_whether_to_go_on_from_the_stop_point(device, resume, expected):
    """Left out, the mower is told nothing; otherwise it is told either way."""
    all_area = device._build_all_area_task_payload(2, resume)
    zones = device._build_zone_task_payload([1, 3], resume)

    assert all_area == {"m": "a", "p": 0, "o": 100, "d": {"region_id": [2], "area_id": [], **expected}}
    assert zones == {"m": "a", "p": 0, "o": 102, "d": {"region": [1, 3], **expected}}


@pytest.mark.asyncio
async def test_a_zone_start_from_the_stop_point_reaches_the_mower(device):
    device._cloud_device.set_connected_state(True)
    device._vector_map = None

    assert await device.start_mowing(MowingMode.ZONE, zone_ids=[1], from_stop_point=True) is True

    _siid, _aiid, parameters, _retry = device._cloud_device.action_calls[-1]
    assert parameters == [{"m": "a", "p": 0, "o": 102, "d": {"region": [1], "need_bp": True}}]


@pytest.mark.asyncio
async def test_an_all_area_start_without_a_map_is_not_told_where_to_begin(device):
    device._cloud_device.set_connected_state(True)
    device._vector_map = None
    device._current_map_id = None
    device.refresh_current_map_id = Mock()
    device.start_mowing_generic = AsyncMock(return_value=True)

    assert await device.start_mowing_all_area(from_stop_point=True) is False
    device.start_mowing_generic.assert_not_called()


@pytest.mark.asyncio
async def test_a_setting_of_the_record_is_written_under_its_key(device):
    sent = []

    def responder(siid, aiid, parameters, retry_count):
        sent.append(parameters[0])
        return {"code": 0, "out": [{"d": {"value": 1}, "m": "r", "r": 0}]}

    device._cloud_device.set_connected_state(True)
    device._cloud_device.action_result = responder

    assert await device.set_device_setting("CLS", {"value": 1}) == {"value": 1}
    assert sent == [{"m": "s", "t": "CLS", "d": {"value": 1}}]



@pytest.mark.asyncio
async def test_a_setting_the_mower_refuses_is_not_taken_for_written(device):
    device._cloud_device.set_connected_state(True)
    device._cloud_device.action_result = lambda *args: {"code": 0, "out": [{"d": {"value": 0}, "m": "r", "r": 1}]}

    assert await device.set_device_setting("CLS", {"value": 1}) is None


@pytest.mark.asyncio
async def test_a_setting_confirmed_without_an_echo_counts_as_written(device):
    device._cloud_device.set_connected_state(True)
    device._cloud_device.action_result = lambda *args: {"code": 0, "out": [{"m": "r", "q": 62, "r": 0}]}

    assert await device.set_device_setting("BP", {"on": True, "day": 3}) == {}



@pytest.mark.asyncio
async def test_a_setting_answered_without_an_out_list_is_read_as_before(device):
    device._cloud_device.set_connected_state(True)
    device._cloud_device.action_result = lambda *args: {"d": {"value": 1}}

    assert await device.set_device_setting("CLS", {"value": 1}) == {"value": 1}


@pytest.mark.asyncio
@pytest.mark.parametrize("answer, called", [({"r": 0}, True), (None, False)])
async def test_the_mower_is_asked_to_call_out(device, answer, called):
    device._send_task_payload = AsyncMock(return_value=answer)

    assert await device.find_robot() is called
    device._send_task_payload.assert_awaited_once_with("find robot", {"m": "a", "p": 1, "o": 9})


def test_update_online_status_refreshes_the_link_signal(device):
    """The polled heartbeat updates the Wi-Fi and cellular readings."""
    notified: list[tuple[str, object]] = []
    device.register_property_callback(lambda name, value: notified.append((name, value)))
    value = [206, 0, 2, 0, 0, 0, 0, 0, 0, 0, 0, 53, 229, 36, 135, 0, 128, 169, 186, 0, 128, 206]
    device._cloud_device.get_properties_result = [{"siid": 1, "piid": 1, "code": 0, "value": value}]

    asyncio.get_event_loop().run_until_complete(device.async_update_online_status())

    assert device.wifi_signal_dbm == -87
    assert device.cellular_signal_dbm == -70
    assert ("property_1_1_signal", (-87, -70)) in notified
