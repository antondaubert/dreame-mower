"""Test minimal sensor entities."""

from datetime import datetime, timezone

import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.core import HomeAssistant
from homeassistant.const import CONF_NAME, CONF_PASSWORD, CONF_USERNAME
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.dreame_mower.const import DOMAIN
from custom_components.dreame_mower.coordinator import DreameMowerCoordinator
from custom_components.dreame_mower.sensor import (
    DreameMowerAccountSensor,
    DreameMowerBatterySensor,
    DreameMowerChargingStatusSensor,
    DreameMowerDeviceCodeSensor,
    DreameMowerTaskSensor,
    DreameMowerStatusSensor,
    DreameMowerProgressSensor,
    DreameMowerRainProtectionEndSensor,
    DreameMowerSignalSensor,
    DreameSwbotRemainingTimeSensor,
)
from custom_components.dreame_mower.config_flow import (
    CONF_ACCOUNT_TYPE,
    CONF_COUNTRY,
    CONF_MAC,
    CONF_DID,
)
from custom_components.dreame_mower.dreame.const import DeviceStatus


@pytest.fixture
def mock_coordinator():
    """Create a mock coordinator for testing."""
    coordinator = MagicMock(spec=DreameMowerCoordinator)
    coordinator.device_connected = True
    coordinator.device_online = True
    coordinator.last_update_success = True
    coordinator.device_mac = "aa:bb:cc:dd:ee:ff"
    coordinator.device_battery_percent = 85  # Default battery level
    coordinator.device_status = "Charging complete"  # Default status
    coordinator.device_status_code = DeviceStatus.CHARGING_COMPLETE
    coordinator.mowing_progress_percent = None
    coordinator.current_area_sqm = None
    coordinator.total_area_sqm = None
    coordinator.mower_coordinates = None
    coordinator.mower_heading = None
    return coordinator


@pytest.fixture
def device_id():
    """Return a test device ID."""
    return "test_device_123"


async def test_battery_sensor_initialization(mock_coordinator, device_id):
    """Test battery sensor initialization."""
    sensor = DreameMowerBatterySensor(mock_coordinator)
    
    assert sensor.coordinator == mock_coordinator
    assert sensor._entity_description_key == "battery"
    assert sensor.unique_id == "aa:bb:cc:dd:ee:ff_battery"


async def test_battery_sensor_native_value_available(mock_coordinator, device_id):
    """Test battery sensor returns value when available."""
    mock_coordinator.device_connected = True
    mock_coordinator.last_update_success = True
    
    # Configure the mock to return the battery percentage
    mock_coordinator.device_battery_percent = 85
    
    sensor = DreameMowerBatterySensor(mock_coordinator)
    
    assert sensor.available is True
    assert sensor.native_value == 85


async def test_battery_sensor_native_value_unavailable(mock_coordinator, device_id):
    """Test battery sensor returns None when unavailable."""
    mock_coordinator.device_connected = False
    mock_coordinator.last_update_success = False
    
    # Configure the mock to return None for battery percentage
    mock_coordinator.device_battery_percent = None
    
    sensor = DreameMowerBatterySensor(mock_coordinator)
    
    assert sensor.available is False
    assert sensor.native_value is None


async def test_status_sensor_initialization(mock_coordinator, device_id):
    """Test status sensor initialization."""
    sensor = DreameMowerStatusSensor(mock_coordinator)
    
    assert sensor.coordinator == mock_coordinator
    assert sensor._entity_description_key == "status"
    assert sensor.unique_id == "aa:bb:cc:dd:ee:ff_status"


async def test_status_sensor_native_value_available(mock_coordinator, device_id):
    """Test status sensor returns status when available."""
    mock_coordinator.device_connected = True
    mock_coordinator.last_update_success = True
    
    sensor = DreameMowerStatusSensor(mock_coordinator)
    
    assert sensor.available is True
    assert sensor.native_value == "Charging complete"


async def test_status_sensor_is_unavailable_while_the_mower_is(mock_coordinator, device_id):
    """An unreachable mower leaves the status to Home Assistant's unavailable."""
    mock_coordinator.device_connected = False
    mock_coordinator.last_update_success = False
    
    sensor = DreameMowerStatusSensor(mock_coordinator)
    
    assert sensor.available is False


async def test_progress_sensor_value(mock_coordinator):
    """Test progress sensor returns rounded progress value."""
    mock_coordinator.mowing_progress_percent = 55.678
    mock_coordinator.current_area_sqm = 120.5
    mock_coordinator.total_area_sqm = 220.0

    sensor = DreameMowerProgressSensor(mock_coordinator)
    assert sensor.native_value == 55.7
    assert sensor.device_class is None
    assert sensor.native_unit_of_measurement == "%"
    assert sensor.extra_state_attributes == {
        "current_area_sqm": 120.5,
        "total_area_sqm": 220.0,
        "progress_percent": 55.7,
        "x": None,
        "y": None,
        "heading": None,
    }


async def test_progress_sensor_reports_the_mower_position_and_heading(mock_coordinator):
    """The mower's position and heading are attributes, for cards other than the map card."""
    mock_coordinator.mower_coordinates = (12340, -5670)
    mock_coordinator.mower_heading = 87.5

    attributes = DreameMowerProgressSensor(mock_coordinator).extra_state_attributes

    assert (attributes["x"], attributes["y"], attributes["heading"]) == (12340, -5670, 87.5)


async def test_progress_sensor_reports_a_position_at_the_origin(mock_coordinator):
    """A mower at (0, 0) is somewhere, not at an unknown position."""
    mock_coordinator.mower_coordinates = (0, 0)
    mock_coordinator.mower_heading = 0.0

    attributes = DreameMowerProgressSensor(mock_coordinator).extra_state_attributes

    assert (attributes["x"], attributes["y"], attributes["heading"]) == (0, 0, 0.0)


async def test_progress_sensor_none(mock_coordinator):
    """Test progress sensor returns None when no progress data."""
    mock_coordinator.mowing_progress_percent = None
    sensor = DreameMowerProgressSensor(mock_coordinator)
    assert sensor.native_value is None



async def test_rain_protection_end_sensor_reports_when_mowing_resumes(mock_coordinator):
    """While rain holds the mower back the sensor names the time it may resume."""
    resumes_at = datetime(2026, 8, 8, 18, 0, tzinfo=timezone.utc)
    mock_coordinator.rain_protection_active = True
    mock_coordinator.rain_protection_end_time = resumes_at

    sensor = DreameMowerRainProtectionEndSensor(mock_coordinator)

    assert sensor.unique_id == "aa:bb:cc:dd:ee:ff_rain_protection_end"
    assert sensor.native_value == resumes_at


async def test_rain_protection_end_sensor_is_unknown_while_the_mower_is_free(mock_coordinator):
    """An end time that has passed must not linger as the sensor state."""
    mock_coordinator.rain_protection_active = False
    mock_coordinator.rain_protection_end_time = datetime(2026, 8, 8, 6, 0, tzinfo=timezone.utc)

    sensor = DreameMowerRainProtectionEndSensor(mock_coordinator)

    assert sensor.native_value is None


async def test_account_sensor_names_the_account_of_the_connection(mock_coordinator):
    """The sensor states which account the device is reached through."""
    mock_coordinator.account_username = "someone@example.com"
    mock_coordinator.account_type = "mova"
    mock_coordinator.account_country = "eu"

    sensor = DreameMowerAccountSensor(mock_coordinator)

    assert sensor.unique_id == "aa:bb:cc:dd:ee:ff_account"
    assert sensor.native_value == "someone@example.com"
    assert sensor.extra_state_attributes == {
        "account_type": "mova",
        "country": "eu",
    }


async def test_account_sensor_stays_available_while_the_device_is_not(mock_coordinator):
    """The account is known from the configuration, so an offline device keeps it readable."""
    mock_coordinator.device_connected = False
    mock_coordinator.device_online = False
    mock_coordinator.account_username = "someone@example.com"

    sensor = DreameMowerAccountSensor(mock_coordinator)

    assert sensor.available is True
    assert sensor.native_value == "someone@example.com"


async def test_signal_sensors_report_each_link_in_dbm(mock_coordinator):
    """The Wi-Fi and cellular sensors each read their own link's signal."""
    mock_coordinator.wifi_signal_dbm = -87
    mock_coordinator.cellular_signal_dbm = -70
    wifi = DreameMowerSignalSensor(mock_coordinator, "wifi_signal", "mdi:wifi")
    cellular = DreameMowerSignalSensor(mock_coordinator, "cellular_signal", "mdi:signal-cellular-3")

    assert wifi.native_value == -87
    assert cellular.native_value == -70
    assert wifi.unique_id == "aa:bb:cc:dd:ee:ff_wifi_signal"
    assert wifi.native_unit_of_measurement == "dBm"


async def test_charging_status_sensor_reports_the_charging_status(mock_coordinator):
    mock_coordinator.device_charging_status = "charging_completed"
    sensor = DreameMowerChargingStatusSensor(mock_coordinator)

    assert sensor.unique_id == "aa:bb:cc:dd:ee:ff_charging_status"
    assert sensor.native_value == "charging_completed"


async def test_task_sensor_reports_the_task_status_and_its_details(mock_coordinator):
    mock_coordinator.device_task_status = "paused"
    mock_coordinator.current_task_data = {"type": 1, "coverage_target": 100, "area_id": 2}
    sensor = DreameMowerTaskSensor(mock_coordinator)

    assert sensor.unique_id == "aa:bb:cc:dd:ee:ff_current_task"
    assert sensor.native_value == "paused"
    assert {"finished", "failed", "exit", "paused"} <= set(sensor.options)
    assert sensor.extra_state_attributes == {
        "task_type": 1,
        "coverage_target": 100,
        "area_id": 2,
        "region_id": None,
        "elapsed_time": None,
    }


async def test_task_sensor_has_no_details_without_a_task(mock_coordinator):
    mock_coordinator.device_task_status = "idle"
    mock_coordinator.current_task_data = None

    assert DreameMowerTaskSensor(mock_coordinator).extra_state_attributes == {}


async def test_device_code_sensor_reports_the_current_code_with_its_details(mock_coordinator):
    mock_coordinator.device_code = 31
    mock_coordinator.device_active_codes = [28, 31]
    mock_coordinator.device_code_details = MagicMock(return_value={
        "name": "BACK_CHARGE_FAILED",
        "description": "Failed to return for charging",
        "type": "warning",
    })
    sensor = DreameMowerDeviceCodeSensor(mock_coordinator)

    assert sensor.unique_id == "aa:bb:cc:dd:ee:ff_device_code"
    assert sensor.native_value == 31
    assert sensor.icon == "mdi:alert"
    assert sensor.extra_state_attributes == {
        "code": 31,
        "name": "BACK_CHARGE_FAILED",
        "description": "Failed to return for charging",
        "type": "warning",
        "codes": [28, 31],
    }
    mock_coordinator.device_code_details.assert_called_with(31)


async def test_device_code_sensor_is_unknown_before_the_first_heartbeat(mock_coordinator):
    mock_coordinator.device_code = None
    sensor = DreameMowerDeviceCodeSensor(mock_coordinator)

    assert sensor.native_value is None
    assert sensor.icon == "mdi:information-outline"
    assert sensor.extra_state_attributes == {}


async def test_device_code_sensor_names_no_code_while_none_is_set(mock_coordinator):
    """0 for no code is no code of the model, even where the model gives 0 a meaning of its own."""
    mock_coordinator.device_code = 0
    mock_coordinator.device_active_codes = []
    mock_coordinator.device_code_details = MagicMock(return_value={"name": "ROBOT_LIFTED", "description": "Robot lifted", "type": "error"})
    sensor = DreameMowerDeviceCodeSensor(mock_coordinator)

    assert sensor.native_value == 0
    assert sensor.icon == "mdi:information-outline"
    assert sensor.extra_state_attributes == {"code": 0, "codes": []}
    mock_coordinator.device_code_details.assert_not_called()


async def test_device_code_sensor_shows_an_error_as_one(mock_coordinator):
    mock_coordinator.device_code = 9
    mock_coordinator.device_active_codes = [9]
    mock_coordinator.device_code_details = MagicMock(return_value={"name": "CRASH_PLATE", "description": "Bumper error", "type": "error"})

    assert DreameMowerDeviceCodeSensor(mock_coordinator).icon == "mdi:alert-circle"


async def test_pool_robot_remaining_time_sensor_reports_the_task_minutes(mock_coordinator):
    from custom_components.dreame_mower.dreame.device import DreameSwbotDevice

    mock_coordinator.device = MagicMock(spec=DreameSwbotDevice)
    mock_coordinator.device.remaining_minutes = 42
    sensor = DreameSwbotRemainingTimeSensor(mock_coordinator)

    assert sensor.unique_id == "aa:bb:cc:dd:ee:ff_remaining_cleaning_time"
    assert sensor.native_value == 42
    assert sensor.native_unit_of_measurement == "min"


async def test_pool_robot_remaining_time_sensor_is_unknown_for_other_devices(mock_coordinator):
    mock_coordinator.device = MagicMock()
    sensor = DreameSwbotRemainingTimeSensor(mock_coordinator)

    assert sensor.native_value is None


def _last_run_sensors(coordinator):
    from custom_components.dreame_mower.sensor import DreameSwbotLastRunSensor
    from homeassistant.components.sensor import SensorDeviceClass

    return {
        "duration": DreameSwbotLastRunSensor(
            coordinator, "last_cleaning_duration", "duration_minutes", "mdi:timer-check-outline",
            SensorDeviceClass.DURATION, "min",
        ),
        "water": DreameSwbotLastRunSensor(
            coordinator, "last_cleaning_filtered_water", "filtered_water_liters", "mdi:water-sync",
            SensorDeviceClass.WATER, "L",
        ),
        "end": DreameSwbotLastRunSensor(
            coordinator, "last_cleaning_end", "ended_at", "mdi:calendar-check",
            SensorDeviceClass.TIMESTAMP, None,
        ),
        "battery": DreameSwbotLastRunSensor(
            coordinator, "last_cleaning_battery_used", "battery_used_percent", "mdi:battery-minus-outline",
            None, "%",
        ),
    }


async def test_pool_robot_last_run_sensors_report_the_summary(mock_coordinator):
    from custom_components.dreame_mower.dreame.device import DreameSwbotDevice

    ended = datetime(2026, 12, 9, 21, 30, 22, tzinfo=timezone.utc)
    mock_coordinator.device = MagicMock(spec=DreameSwbotDevice)
    mock_coordinator.device.last_run = {
        "duration_minutes": 72,
        "filtered_water_liters": 32346,
        "battery_used_percent": 39,
        "ended_at": ended,
    }
    sensors = _last_run_sensors(mock_coordinator)

    assert sensors["duration"].unique_id == "aa:bb:cc:dd:ee:ff_last_cleaning_duration"
    assert sensors["duration"].native_value == 72
    assert sensors["water"].native_value == 32346
    assert sensors["water"].native_unit_of_measurement == "L"
    assert sensors["end"].native_value == ended


async def test_pool_robot_last_run_sensors_keep_the_value_from_before_a_restart(mock_coordinator):
    from custom_components.dreame_mower.dreame.device import DreameSwbotDevice
    from homeassistant.components.sensor import SensorExtraStoredData

    ended = datetime(2026, 12, 9, 21, 30, 22, tzinfo=timezone.utc)
    mock_coordinator.device = MagicMock(spec=DreameSwbotDevice)
    mock_coordinator.device.last_run = None
    sensors = _last_run_sensors(mock_coordinator)
    stored = {"duration": 72, "end": ended, "battery": 39}
    for name, value in stored.items():
        sensor = sensors[name]
        # Stored and read back the way Home Assistant keeps it.
        data = SensorExtraStoredData.from_dict(SensorExtraStoredData(value, None).as_dict())
        sensor.async_get_last_sensor_data = AsyncMock(return_value=data)
        sensor.hass = MagicMock()
        with patch("custom_components.dreame_mower.sensor.DreameMowerEntity.async_added_to_hass", AsyncMock()):
            await sensor.async_added_to_hass()

    assert sensors["duration"].native_value == 72
    assert sensors["end"].native_value == ended
    assert sensors["battery"].native_value == 39
    assert sensors["water"].native_value is None

    # A new run replaces what was restored.
    mock_coordinator.device.last_run = {
        "duration_minutes": 15, "filtered_water_liters": None, "battery_used_percent": 8, "ended_at": None,
    }
    assert sensors["duration"].native_value == 15
    assert sensors["battery"].native_value == 8


async def test_pool_robot_last_run_area(mock_coordinator):
    from custom_components.dreame_mower.dreame.device import DreameSwbotDevice
    from custom_components.dreame_mower.sensor import DreameSwbotLastRunSensor
    from homeassistant.components.sensor import SensorDeviceClass

    mock_coordinator.device = MagicMock(spec=DreameSwbotDevice)
    mock_coordinator.device.last_run = {"area_sqm": 29}
    sensor = DreameSwbotLastRunSensor(
        mock_coordinator, "last_cleaning_area", "area_sqm", "mdi:texture-box", SensorDeviceClass.AREA, "m²",
    )

    assert sensor.native_value == 29
    assert sensor.suggested_display_precision == 0


def _total_sensors(coordinator):
    from custom_components.dreame_mower.sensor import DreameSwbotTotalSensor

    return {
        field: DreameSwbotTotalSensor(coordinator, key, field, "mdi:counter", None, None)
        for key, field in (
            ("total_cleaned_area", "area_sqm"), ("total_cleaning_time", "minutes"), ("total_cleaning_runs", "runs"),
        )
    }


async def test_pool_robot_total_sensors(mock_coordinator):
    from custom_components.dreame_mower.dreame.device import DreameSwbotDevice
    from homeassistant.components.sensor import SensorStateClass

    mock_coordinator.device = MagicMock(spec=DreameSwbotDevice)
    mock_coordinator.device.totals = {"area_sqm": 3526, "minutes": 12005, "runs": None}
    sensors = _total_sensors(mock_coordinator)

    assert sensors["area_sqm"].unique_id == "aa:bb:cc:dd:ee:ff_total_cleaned_area"
    assert sensors["area_sqm"].native_value == 3526
    assert sensors["minutes"].native_value == 12005
    assert sensors["runs"].native_value is None
    assert sensors["runs"].state_class == SensorStateClass.TOTAL_INCREASING
    assert sensors["area_sqm"].suggested_display_precision == 0


async def test_pool_robot_total_sensors_unknown_before_a_run_record(mock_coordinator):
    from custom_components.dreame_mower.dreame.device import DreameSwbotDevice

    mock_coordinator.device = MagicMock(spec=DreameSwbotDevice)
    mock_coordinator.device.totals = None

    assert all(sensor.native_value is None for sensor in _total_sensors(mock_coordinator).values())


@pytest.mark.parametrize(
    "faults,state,attribute",
    [
        (None, None, []),
        ([], "none", []),
        (["left_pump"], "left_pump", ["left_pump"]),
        (["left_pump", "imu"], "left_pump", ["left_pump", "imu"]),
    ],
)
async def test_pool_robot_fault_sensor(mock_coordinator, faults, state, attribute):
    from custom_components.dreame_mower.dreame.device import DreameSwbotDevice
    from custom_components.dreame_mower.sensor import DreameSwbotFaultSensor

    mock_coordinator.device = MagicMock(spec=DreameSwbotDevice)
    mock_coordinator.device.faults = faults
    sensor = DreameSwbotFaultSensor(mock_coordinator)

    assert sensor.native_value == state
    assert sensor.extra_state_attributes == {"faults": attribute}
    assert sensor.options == ["none", *DreameSwbotDevice.FAULT_KEYS]


def test_pool_robot_fault_states_are_translated():
    """Every state the fault sensor can take has a name in every language."""
    import json
    from pathlib import Path
    from custom_components.dreame_mower.dreame.device import DreameSwbotDevice

    translations = Path(__file__).parents[3] / "custom_components" / "dreame_mower" / "translations"
    for path in sorted(translations.glob("*.json")):
        sensors = json.loads(path.read_text(encoding="utf-8"))["entity"]["sensor"]
        assert set(sensors["pool_fault"]["state"]) == {"none", *DreameSwbotDevice.FAULT_KEYS}, path.name
        assert {"cleaning", "idle", "charging_complete"} <= set(sensors["status"]["state"]), path.name
