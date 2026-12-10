"""Test device MQTT message handling.

This test module focuses on testing the device-level integration of MQTT message handling.
It verifies that real-world MQTT messages (as reported in issues) are correctly processed
through the full device stack.

Key aspects tested:
- _handle_mqtt_property_update: Direct property update handling
- _handle_message: Full MQTT message flow including properties_changed wrapper
- Property notifications: Verifies callbacks are triggered correctly
- Parametrized tests: Easy to add new message types from future issues

When adding new message types, add them to the parametrized tests to ensure they
are properly handled.
"""

import json
from datetime import datetime, timezone

import pytest
from unittest.mock import Mock, patch

from custom_components.dreame_mower.dreame.cloud.cloud_device import DreameMowerCloudDevice
from custom_components.dreame_mower.dreame.device import DreameMowerDevice, DreameSwbotDevice


class TestDeviceMqttPropertyUpdate:
    """Test _handle_mqtt_property_update with real MQTT messages."""

    @pytest.fixture
    def device(self):
        """Create a device instance for testing."""
        with patch('custom_components.dreame_mower.dreame.device.DreameMowerCloudDevice'):
            device = DreameMowerDevice(
                device_id="test_device",
                username="test_user",
                password="test_pass",
                account_type="mi",
                country="de",
                hass_config_dir="/tmp"
            )
            return device

    @pytest.fixture
    def property_notifications(self):
        """Create a list to capture property notifications."""
        notifications = []
        
        def callback(property_name, value):
            notifications.append((property_name, value))
        
        return notifications, callback

    @pytest.mark.parametrize(
        "mqtt_message,expected_property,expected_value_check",
        [
            (# Battery update
                {
                    "id": 100,
                    "method": "properties_changed",
                    "params": [{"did": "-1******95", "piid": 1, "siid": 3, "value": 85}]
                },
                "battery_percent",
                lambda v: v == 85
            ),
            (# Status update
                {
                    "id": 101,
                    "method": "properties_changed",
                    "params": [{"did": "-1******95", "piid": 1, "siid": 2, "value": 13}]
                },
                "status",
                lambda v: v == 13
            ),
            (  # Issue #51: 1:4 13-byte pose format (mova.mower.g2529d fw 4.3.6_0169)
                {
                    "id": 244,
                    "method": "properties_changed",
                    "params": [{"did": "-1******76", "piid": 4, "siid": 1, "value": [206, 24, 253, 239, 251, 255, 116, 17, 253, 207, 252, 255, 206]}]
                },
                "mowing_coordinates",
                # 20-bit pose: x=-744, y=-66 (scaled by _POSE_SCALE=10)
                lambda v: v["x"] == -7440 and v["y"] == -660
            ),
            (  # Issue #50: 1:4 13-byte pose format (mova.mower.g2529d fw 4.3.6_0169)
                {
                    "id": 361,
                    "method": "properties_changed",
                    "params": [{"did": "-1******76", "piid": 4, "siid": 1, "value": [206, 152, 1, 224, 7, 0, 123, 149, 1, 192, 7, 0, 206]}]
                },
                "mowing_coordinates",
                # 20-bit pose: x=408, y=126 (scaled by _POSE_SCALE=10)
                lambda v: v["x"] == 4080 and v["y"] == 1260
            ),
            (  # Issue #49: 1:4 13-byte pose format (mova.mower.g2529d fw 4.3.6_0169)
                {
                    "id": 362,
                    "method": "properties_changed",
                    "params": [{"did": "-1******76", "piid": 4, "siid": 1, "value": [206, 123, 1, 224, 7, 0, 131, 131, 1, 224, 7, 0, 206]}]
                },
                "mowing_coordinates",
                # 20-bit pose: x=379, y=126 (scaled by _POSE_SCALE=10)
                lambda v: v["x"] == 3790 and v["y"] == 1260
            ),
            (  # Issue #40: 3:2 charging status 16 = charging paused low temperature (mova.mower.g2529b)
                {
                    "id": 200,
                    "method": "properties_changed",
                    "params": [{"did": "-1******54", "piid": 2, "siid": 3, "value": 16}]
                },
                "charging_status",
                lambda v: v == "charging_paused_low_temperature"
            ),
            (  # Issue #167: 2:1 device status 15 = charging paused high temperature (mova.mower.g2405c)
                {
                    "id": 201,
                    "method": "properties_changed",
                    "params": [{"did": "-1******55", "piid": 1, "siid": 2, "value": 15}]
                },
                "status",
                lambda v: v == 15
            ),
            (  # Issue #98: 1:2 firmware install state 4 = firmware_download_failed (dreame.mower.p2255 fw 4.3.6_1542)
                {
                    "id": 101,
                    "method": "properties_changed",
                    "params": [{"did": "-1******07", "piid": 2, "siid": 1, "value": 4}]
                },
                "firmware_install_state",
                lambda v: v == 4
            ),
        ],
    )
    def test_full_mqtt_messages_parametrized(
        self, device, property_notifications, mqtt_message, expected_property, expected_value_check
    ):
        """Test handling complete MQTT messages with properties_changed wrapper.
        
        This parametrized test covers real-world MQTT messages including:
        - Issue #135: Sixth variant obstacle avoidance setting
        - Battery updates
        - Status updates
        - DND schedule updates
        
        All tests use the complete MQTT message format as received from the device,
        including the id, method, and params wrapper.
        """
        notifications, callback = property_notifications
        device.register_property_callback(callback)
        
        # Process through the full message handler
        device._handle_message(mqtt_message)
        
        # Verify at least one notification was sent
        assert len(notifications) > 0, f"No notifications sent for message: {mqtt_message}"
        
        # Find the expected property in notifications
        property_names = [name for name, _ in notifications]
        assert expected_property in property_names, \
            f"Expected property '{expected_property}' not found in notifications: {property_names}"
        
        # Verify the value using the check function
        notify_dict = {name: value for name, value in notifications}
        value = notify_dict[expected_property]
        assert expected_value_check(value), \
            f"Value check failed for property '{expected_property}': {value}"


class TestDeviceMqttSilentlyAcknowledged:
    """Test properties that are silently acknowledged."""

    @pytest.fixture
    def device(self):
        """Create a device instance for testing."""
        with patch('custom_components.dreame_mower.dreame.device.DreameMowerCloudDevice'):
            device = DreameMowerDevice(
                device_id="test_device",
                username="test_user",
                password="test_pass",
                account_type="mi",
                country="de",
                hass_config_dir="/tmp"
            )
            return device

    @pytest.mark.parametrize(
        "mqtt_message,description",
        [
            (  # Issue #12: 2:63 error/status code on mova.mower.g2405a
                {
                    "id": 108,
                    "method": "properties_changed",
                    "params": [{"did": "-1******29", "piid": 63, "siid": 2, "value": -33101}]
                },
                "issue #12: 2:63 value -33101"
            ),
            (  # Issue #25: 2:54 unknown property, only value seen is 100
                {
                    "id": 109,
                    "method": "properties_changed",
                    "params": [{"did": "-1******29", "piid": 54, "siid": 2, "value": 100}]
                },
                "issue #25: 2:54 value 100"
            ),
            (  # Issue #32: 2:55 AI obstacle detection notification
                {
                    "id": 110,
                    "method": "properties_changed",
                    "params": [{"did": "-1******29", "piid": 55, "siid": 2, "value": {"type": "ai", "obs": [1, 2, 3, 4, 5]}}]
                },
                "issue #32: 2:55 AI obstacle detection"
            ),
            (  # 1:1 alt-sentinel 20-byte variant on dreame.swbot.g2509 fw 4.3.6_0603
                {
                    "id": 494595,
                    "method": "properties_changed",
                    "params": [{"piid": 1, "siid": 1, "value": [1,0,0,0,0,0,0,0,0,229,188,0,0,0,0,0,0,8,91,2]}]
                },
                "1:1 20-byte alt-sentinel variant (dreame.swbot.g2509)"
            ),
            (  # Issue #38 (also #34, #35): 2:67 4-integer array observed after MOWING_COMPLETED
                {
                    "id": 1767,
                    "method": "properties_changed",
                    "params": [{"did": "-1******61", "piid": 67, "siid": 2, "value": [0, 0, 0, 0]}]
                },
                "issue #38: 2:67 value [0, 0, 0, 0] after MOWING_COMPLETED (mova.mower.g2420a fw 4.3.6_0325)"
            ),
            (  # Issue #36: 2:67 non-zero 4-integer array variant after MOWING_COMPLETED
                {
                    "id": 1087,
                    "method": "properties_changed",
                    "params": [{"did": "-1******94", "piid": 67, "siid": 2, "value": [19, 5, 0, 0]}]
                },
                "issue #36: 2:67 value [19, 5, 0, 0] after MOWING_COMPLETED (mova.mower.g2529c fw 4.3.6_0169)"
            ),
            (  # Issue #48: 2:66 2-integer array on mova.mower.g2529d
                {
                    "id": 398,
                    "method": "properties_changed",
                    "params": [{"did": "-1******76", "piid": 66, "siid": 2, "value": [97, 220]}]
                },
                "issue #48: 2:66 value [97, 220] (mova.mower.g2529d fw 4.3.6_0169)"
            ),
            (  # Issue #52: 2:53 unknown property, only value seen is 100 (mova.mower.g2405a)
                {
                    "id": 981,
                    "method": "properties_changed",
                    "params": [{"did": "-1******45", "piid": 53, "siid": 2, "value": 100}]
                },
                "issue #52: 2:53 value 100 (mova.mower.g2405a fw 4.3.6_0450)"
            ),
            (  # Issue #64: 1:54 device metadata payload on dreame.mower.g2541e
                {
                    "id": 128,
                    "method": "properties_changed",
                    "params": [{
                        "did": "-1******21",
                        "piid": 54,
                        "siid": 1,
                        "value": {
                            "active_time": "2026-03-21 00:00:00",
                            "did": "-1******21",
                            "expire_time": "2029-03-21 00:00:00",
                            "num": "89****************10",
                            "sn": "G2**************32"
                        }
                    }]
                },
                "issue #64: 1:54 device metadata payload (dreame.mower.g2541e fw 4.3.6_0337)"
            ),
            (  # Issue #82: 1:55 integer value on dreame.mower.g2541e
                {
                    "id": 1189,
                    "method": "properties_changed",
                    "params": [{
                        "did": "-1******82",
                        "piid": 55,
                        "realTime": "2026-04-05 14:39:24.648403",
                        "siid": 1,
                        "value": 1
                    }]
                },
                "issue #82: 1:55 value 1 (dreame.mower.g2541e fw 4.3.6_0407)"
            ),
            (  # Issue #78: 6:3 [bool, int] array on dreame.mower.g2541e
                {
                    "id": 107,
                    "method": "properties_changed",
                    "params": [{
                        "did": "-1******82",
                        "piid": 3,
                        "realTime": "2026-04-02 00:29:29.547574",
                        "siid": 6,
                        "value": [False, -128]
                    }]
                },
                "issue #78: 6:3 value [False, -128] (dreame.mower.g2541e fw 4.3.6_0407)"
            ),
            (  # Issue #71: 6:1 integer on dreame.mower.g2541e
                {
                    "id": 1002,
                    "method": "properties_changed",
                    "params": [{
                        "did": "-1******82",
                        "piid": 1,
                        "realTime": "2026-04-01 15:25:25.264213",
                        "siid": 6,
                        "value": 200
                    }]
                },
                "issue #71: 6:1 value 200 (dreame.mower.g2541e fw 4.3.6_0407)"
            ),
            (  # 2:65 dm::TASK_SLAM_RELOCATE (mova.mower.g2420a fw 4.3.6_0325)
                {
                    "id": 2068,
                    "method": "properties_changed",
                    "params": [{"did": "-1******61", "piid": 65, "siid": 2, "value": "dm::TASK_SLAM_RELOCATE"}]
                },
                "2:65 dm::TASK_SLAM_RELOCATE (mova.mower.g2420a fw 4.3.6_0325)"
            ),
            (  # 2:65 dm::TASK_NAV_DIVIDE_REGION (dreame.mower.g2408 fw 4.3.6_0447)
                {
                    "id": 341,
                    "method": "properties_changed",
                    "params": [{"did": "-1******95", "piid": 65, "siid": 2, "value": "dm::TASK_NAV_DIVIDE_REGION"}]
                },
                "2:65 dm::TASK_NAV_DIVIDE_REGION (dreame.mower.g2408 fw 4.3.6_0447)"
            ),
            (  # 2:65 dm::TASK_NAV_CRUISE_POINT (mova.mower.g2529b fw 4.3.6_0169)
                {
                    "id": 201,
                    "method": "properties_changed",
                    "params": [{"did": "-1******36", "piid": 65, "siid": 2, "value": "dm::TASK_NAV_CRUISE_POINT"}]
                },
                "2:65 dm::TASK_NAV_CRUISE_POINT (mova.mower.g2529b fw 4.3.6_0169)"
            ),
            (  # 2:65 dm::TASK_SLAM_RELOCATE_OFFDOCK (dreame.mower.p2255 fw 4.3.6_1542)
                {
                    "id": 206,
                    "method": "properties_changed",
                    "params": [{"did": "-1******55", "piid": 65, "siid": 2, "value": "dm::TASK_SLAM_RELOCATE_OFFDOCK"}]
                },
                "2:65 dm::TASK_SLAM_RELOCATE_OFFDOCK (dreame.mower.p2255 fw 4.3.6_1542)"
            ),
            (  # 2:65 TASK_NAV_CHECK without dm:: prefix (dreame.mower.g2541e fw 4.3.6_0407)
                {
                    "id": 651,
                    "method": "properties_changed",
                    "params": [{"did": "-1******99", "piid": 65, "siid": 2, "value": "TASK_NAV_CHECK"}]
                },
                "2:65 TASK_NAV_CHECK without dm:: prefix (dreame.mower.g2541e fw 4.3.6_0407)"
            ),
            (  # 5:100 unknown property (dreame.mower.g2568a fw 4.3.6_0212)
                {
                    "id": 122,
                    "method": "properties_changed",
                    "params": [{"did": "-1******34", "piid": 100, "siid": 5, "value": 5}]
                },
                "5:100 unknown property (dreame.mower.g2568a fw 4.3.6_0212)"
            ),
            (  # 5:100 string value with time_diff suffix (mova.mower.g2529d fw 4.3.6_0231)
                {
                    "id": 299,
                    "method": "properties_changed",
                    "params": [{"did": "-1******76", "piid": 100, "siid": 5, "value": "6 time_diff=-0.995"}]
                },
                "5:100 string value with time_diff suffix (mova.mower.g2529d fw 4.3.6_0231)"
            ),
            (  # 2:56 multi-zone status array with inactive (-1) entries (mova.mower.g2529b fw 4.3.6_0169)
                {
                    "id": 325,
                    "method": "properties_changed",
                    "params": [{"did": "-1******39", "piid": 56, "siid": 2, "value": {"status": [[1,-1],[2,0],[3,-1],[4,-1]]}}]
                },
                "2:56 multi-zone status array with inactive (-1) entries (mova.mower.g2529b fw 4.3.6_0169)"
            ),
        ],
    )
    def test_silently_acknowledged_mqtt_messages(self, device, mqtt_message, description):
        """Verify silently-acknowledged properties count as handled."""
        for param in mqtt_message["params"]:
            assert device._handle_mqtt_property_update(param) is True, f"[{description}] not handled"


class TestDreameSwbotDeviceMqtt:
    """Tests for DreameSwbotDevice MQTT message handling (dreame.swbot.* series)."""

    @pytest.fixture
    def pool_device(self):
        """Create a DreameSwbotDevice instance for testing."""
        with patch('custom_components.dreame_mower.dreame.device.DreameMowerCloudDevice'):
            device = DreameSwbotDevice(
                device_id="test_swbot",
                username="test_user",
                password="test_pass",
                account_type="mi",
                country="de",
                hass_config_dir="/tmp"
            )
            return device

    @pytest.mark.parametrize(
        "mqtt_message,description",
        [
            (  # dreame.swbot.g2509 fw 4.3.6_0603 — capability array pushed every ~60s
                {
                    "id": 494846,
                    "method": "properties_changed",
                    "params": [{"piid": 1, "siid": 1, "value": [1, 0, 0, 0, 0, 0, 0, 0, 0, 229, 188, 0, 0, 0, 0, 0, 0, 8, 91, 2]}]
                },
                "1:1 capability array (dreame.swbot.g2509)"
            ),
            (  # Battery update
                {
                    "id": 100,
                    "method": "properties_changed",
                    "params": [{"piid": 1, "siid": 3, "value": 85}]
                },
                "battery 85%"
            ),
            (  # Status update
                {
                    "id": 101,
                    "method": "properties_changed",
                    "params": [{"piid": 1, "siid": 2, "value": 13}]
                },
                "status 13"
            ),
        ],
    )
    def test_pool_robot_silently_handled(self, pool_device, mqtt_message, description):
        """Verify DreameSwbotDevice handles known messages."""
        for param in mqtt_message["params"]:
            assert pool_device._handle_mqtt_property_update(param) is True, f"[{description}] not handled"

    def test_pool_robot_battery_value(self, pool_device):
        """Verify battery value is correctly extracted from 3:1 property."""
        notifications = []
        pool_device.register_property_callback(lambda name, value: notifications.append((name, value)))

        pool_device._handle_message({
            "id": 100,
            "method": "properties_changed",
            "params": [{"piid": 1, "siid": 3, "value": 72}]
        })

        assert pool_device.battery_percent == 72
        assert ("battery_percent", 72) in notifications

    def test_pool_robot_status_value(self, pool_device):
        """Verify status value is correctly extracted from 2:1 property."""
        notifications = []
        pool_device.register_property_callback(lambda name, value: notifications.append((name, value)))

        pool_device._handle_message({
            "id": 101,
            "method": "properties_changed",
            "params": [{"piid": 1, "siid": 2, "value": 6}]
        })

        assert pool_device.status_code == 6
        assert ("status", 6) in notifications

    def test_pool_robot_1_1_decodes_charging_and_notifies(self, pool_device):
        """Verify 1:1 heartbeat decodes charging flag from byte 9 and emits status notification."""
        notifications = []
        pool_device.register_property_callback(lambda name, value: notifications.append((name, value)))

        # data[9] = 202 (0b11001010): bit7=1 → charging, bits0-6=74 → battery 74%
        pool_device._handle_message({
            "id": 494846,
            "method": "properties_changed",
            "params": [{"piid": 1, "siid": 1, "value": [1, 0, 0, 0, 0, 0, 0, 0, 0, 202, 191, 0, 0, 0, 0, 0, 0, 8, 189, 2]}]
        })

        assert pool_device._swbot_charging is True
        assert pool_device.battery_percent == 74
        assert pool_device.status == "charging"
        # Battery and status notifications emitted
        assert ("battery_percent", 74) in notifications
        assert ("status", pool_device.status_code) in notifications

    def test_pool_robot_1_1_discharging(self, pool_device):
        """Verify 1:1 with bit 7 clear → not charging, status = idle."""
        # data[9] = 74 (0b01001010): bit7=0 → not charging, bits0-6=74 → battery 74%
        pool_device._handle_message({
            "id": 1,
            "method": "properties_changed",
            "params": [{"piid": 1, "siid": 1, "value": [1, 0, 0, 0, 0, 0, 0, 0, 0, 74, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0]}]
        })

        assert pool_device._swbot_charging is False
        assert pool_device.status == "idle"

    @staticmethod
    def _heartbeat(battery_byte: int, task_byte: int = 0, remaining: int = 0) -> dict:
        """A 1:1 heartbeat: byte 9 charging/battery, bytes 11-12 remaining minutes, byte 13 task."""
        value = [1, 0, 0, 0, 0, 0, 0, 0, 0, battery_byte, 190,
                 remaining & 0xFF, remaining >> 8, task_byte, 0, 0, 0, 8, 189, 2]
        return {"id": 1, "method": "properties_changed", "params": [{"piid": 1, "siid": 1, "value": value}]}

    @staticmethod
    def _status(code: int) -> dict:
        return {"id": 2, "method": "properties_changed", "params": [{"piid": 1, "siid": 2, "value": code}]}

    def test_pool_robot_status_cleaning_before_any_heartbeat(self, pool_device):
        """Until a heartbeat arrives, status code 4 stands for cleaning."""
        pool_device._handle_message(self._status(4))

        assert pool_device.status_code == 4
        assert pool_device.status == "cleaning"

    def test_pool_robot_heartbeat_without_task_overrides_a_stale_cleaning_status(self, pool_device):
        """Taken out mid-task and put on its charger, the robot reports no task while 2:1 still says 4."""
        notifications = []
        pool_device._handle_message(self._status(4))
        pool_device.register_property_callback(lambda name, value: notifications.append((name, value)))

        pool_device._handle_message(self._heartbeat(0x80 | 7))

        assert pool_device.status_code == 4
        assert pool_device.status == "charging"
        assert ("status", 4) in notifications

    def test_pool_robot_heartbeat_task_means_cleaning(self, pool_device):
        """A task id in byte 13 means cleaning, whatever 2:1 says."""
        pool_device._handle_message(self._status(0))
        pool_device._handle_message(self._heartbeat(80, task_byte=0x21))

        assert pool_device.status == "cleaning"

    def test_pool_robot_heartbeat_task_start_raises_started(self, pool_device):
        """A task id appearing after a heartbeat without one is a started task, announced once."""
        notifications = []
        pool_device.register_property_callback(lambda name, value: notifications.append((name, value)))

        def starts() -> int:
            return len([v for name, v in notifications if name == "device_code_info" and v["code"] == "CLEAN_START"])

        pool_device._handle_message(self._heartbeat(80))
        pool_device._handle_message(self._heartbeat(80, task_byte=0x21))
        pool_device._handle_message(self._heartbeat(79, task_byte=0x21))
        assert starts() == 1

        # The status the app sets for the same start is no second start.
        pool_device._handle_message(self._status(4))
        assert starts() == 1

    def test_pool_robot_new_task_id_without_idle_between_is_a_start(self, pool_device):
        """The end of the previous task may fall into a time the robot was offline."""
        notifications = []
        pool_device._handle_message(self._heartbeat(80, task_byte=0x21))
        pool_device.register_property_callback(lambda name, value: notifications.append((name, value)))

        pool_device._handle_message(self._heartbeat(80, task_byte=0x22))

        assert [v["code"] for name, v in notifications if name == "device_code_info"] == ["CLEAN_START"]

    def test_pool_robot_task_end_announces_the_status(self, pool_device):
        """A task id going back to 0 ends cleaning; the status change is announced."""
        notifications = []
        pool_device._handle_message(self._heartbeat(0x80 | 50, task_byte=0x21))
        assert pool_device.status == "cleaning"
        pool_device.register_property_callback(lambda name, value: notifications.append((name, value)))

        pool_device._handle_message(self._heartbeat(0x80 | 50))

        assert pool_device.status == "charging"
        assert [name for name, _ in notifications if name == "status"] == ["status"]

    async def test_pool_robot_task_read_at_setup_is_no_start(self, pool_device):
        """Setup reads the heartbeat; a task already running then is not announced as started."""
        notifications = []
        pool_device.register_property_callback(lambda name, value: notifications.append((name, value)))
        pool_device._cloud_device.get_device_info = Mock(return_value={"latestStatus": 0})
        pool_device._cloud_device.get_properties = Mock(return_value=[
            {"siid": 1, "piid": 1, "code": 0, "value": self._heartbeat(80, task_byte=0x21)["params"][0]["value"]},
        ])

        await pool_device.fetch_device_info()

        assert pool_device.status == "cleaning"
        assert not [v for name, v in notifications if name == "device_code_info"]

    def _run_threads_inline(self):
        """Run the threads the device starts at once, in the test's thread."""
        def thread(target, daemon=None):
            return Mock(start=target)
        return patch("custom_components.dreame_mower.dreame.device.threading.Thread", side_effect=thread)

    async def test_pool_robot_reconnect_reads_the_heartbeat(self, pool_device):
        """A new session reads the state instead of waiting for the next heartbeat."""
        pool_device._cloud_device.get_device_info = Mock(return_value={"latestStatus": 4})
        pool_device._cloud_device.get_properties = Mock(return_value=[
            {"siid": 1, "piid": 1, "code": 0, "value": self._heartbeat(80, task_byte=0x21)["params"][0]["value"]},
        ])
        await pool_device.fetch_device_info()
        assert pool_device.status == "cleaning"
        pool_device._cloud_device.get_properties = Mock(return_value=[
            {"siid": 1, "piid": 1, "code": 0, "value": self._heartbeat(0x80 | 60)["params"][0]["value"]},
        ])

        with self._run_threads_inline():
            pool_device._handle_connected()

        assert pool_device.status == "charging"
        assert pool_device.battery_percent == 60

    def test_pool_robot_first_session_leaves_the_read_to_setup(self, pool_device):
        pool_device._cloud_device.get_properties = Mock()
        with self._run_threads_inline():
            pool_device._handle_connected()
        pool_device._cloud_device.get_properties.assert_not_called()

    async def test_pool_robot_failed_read_after_reconnect_is_quiet(self, pool_device, caplog):
        """Under water the robot is offline: the cloud answers 80001, which is no warning."""
        cloud = DreameMowerCloudDevice("user", "pass", "us", "dreame", "test_swbot")
        cloud._cloud_base._api_call = Mock(return_value={"code": 80001, "msg": "device offline"})
        pool_device._cloud_device = cloud
        pool_device._swbot_state_read = True

        with self._run_threads_inline():
            pool_device._handle_connected()

        cloud._cloud_base._api_call.assert_called_once()
        assert not [r for r in caplog.records if r.levelname in ("WARNING", "ERROR")]

    def test_pool_robot_read_answer_older_than_a_push_is_dropped(self, pool_device):
        """A heartbeat pushed while the read is under way is newer than the read's answer."""
        stale = self._heartbeat(80)["params"][0]["value"]

        def read(*args, **kwargs):
            pool_device._handle_message(self._heartbeat(80, task_byte=0x21))
            return [{"siid": 1, "piid": 1, "code": 0, "value": stale}]

        pool_device._cloud_device.get_properties = Mock(side_effect=read)
        pool_device._read_swbot_1_1()

        assert pool_device.status == "cleaning"

    def test_pool_robot_rereads_do_not_pile_up(self, pool_device):
        """While one read is under way, a further session starts none."""
        pool_device._swbot_state_read = True
        pool_device._cloud_device.get_properties = Mock(return_value=None)
        pool_device._swbot_reread_lock.acquire()
        try:
            with self._run_threads_inline():
                pool_device._handle_connected()
        finally:
            pool_device._swbot_reread_lock.release()
        pool_device._cloud_device.get_properties.assert_not_called()

    _RUN_SUMMARY = {
        "id": 3,
        "method": "event_occured",
        "params": {
            "siid": 4,
            "eiid": 1,
            "arguments": [
                {"piid": 100, "value": 2},
                {"piid": 9, "value": "ali_dreame/2026/01/01/account/-1_000000000.json"},
                {"piid": 1, "value": 3},
                {"piid": 2, "value": 72},
                {"piid": 3, "value": 2949},
                {"piid": 7, "value": 0},
                {"piid": 8, "value": 1796847557},
                {"piid": 62, "value": 352600},
                {"piid": 63, "value": 12005},
                {"piid": 64, "value": 125},
                {"piid": 101, "value": 1796851822},
                {"piid": 102, "value": 323461632},
                {"piid": 103, "value": 39},
            ],
        },
    }

    def test_pool_robot_run_summary_is_kept(self, pool_device):
        """The summary at the end of a run gives duration, area, filtered water, battery used and end time."""
        notifications = []
        pool_device.register_property_callback(lambda name, value: notifications.append((name, value)))
        assert pool_device.last_run is None

        pool_device._handle_message(self._RUN_SUMMARY)

        assert pool_device.last_run == {
            "duration_minutes": 72,
            "area_sqm": 29,
            "filtered_water_liters": 32346,
            "battery_used_percent": 39,
            "ended_at": datetime(2026, 12, 9, 21, 30, 22, tzinfo=timezone.utc),
        }
        assert ("swbot_last_run", pool_device.last_run) in notifications

    def test_pool_robot_run_summary_carries_the_totals(self, pool_device):
        notifications = []
        pool_device.register_property_callback(lambda name, value: notifications.append((name, value)))
        assert pool_device.totals is None

        pool_device._handle_message(self._RUN_SUMMARY)

        assert pool_device.totals == {"area_sqm": 3526, "minutes": 12005, "runs": 125}
        assert ("swbot_totals", pool_device.totals) in notifications

    def test_pool_robot_summary_without_totals_keeps_the_known_ones(self, pool_device):
        pool_device._handle_message(self._RUN_SUMMARY)
        pool_device._handle_message({
            "id": 3, "method": "event_occured",
            "params": {"siid": 4, "eiid": 1, "arguments": [{"piid": 2, "value": 15}]},
        })

        assert pool_device.totals == {"area_sqm": 3526, "minutes": 12005, "runs": 125}

    def test_pool_robot_older_summary_does_not_replace_the_last_run(self, pool_device):
        """A record read from the cloud after a newer run was pushed is passed over."""
        pool_device._handle_message(self._RUN_SUMMARY)
        notifications = []
        pool_device.register_property_callback(lambda name, value: notifications.append((name, value)))

        pool_device._handle_swbot_run_summary([
            {"piid": 2, "value": 105}, {"piid": 64, "value": 124}, {"piid": 101, "value": 1796851822 - 86400},
        ])

        assert pool_device.last_run["duration_minutes"] == 72
        assert pool_device.totals["runs"] == 125
        assert notifications == []

    @staticmethod
    def _history_record(arguments: list) -> dict:
        return {"history": json.dumps(arguments), "time": 1796851822}

    def test_pool_robot_last_run_read_from_the_cloud_history(self, pool_device):
        arguments = self._RUN_SUMMARY["params"]["arguments"]
        pool_device._cloud_device.get_event_history = Mock(return_value=[self._history_record(arguments)])

        with patch("custom_components.dreame_mower.dreame.device.time.time", return_value=1800000000):
            pool_device.read_last_run_from_history()

        pool_device._cloud_device.get_event_history.assert_called_once_with(4, 1, 1800000000 - 180 * 86400, 1)
        assert pool_device.last_run["duration_minutes"] == 72
        assert pool_device.last_run["area_sqm"] == 29
        assert pool_device.totals == {"area_sqm": 3526, "minutes": 12005, "runs": 125}

    @pytest.mark.parametrize("records", [None, [], [{"history": "not json"}], [{"history": None}], ["junk"]])
    def test_pool_robot_history_without_a_readable_run_leaves_it_unknown(self, pool_device, records):
        pool_device._cloud_device.get_event_history = Mock(return_value=records)

        pool_device.read_last_run_from_history()

        assert pool_device.last_run is None
        assert pool_device.totals is None

    def test_pool_robot_history_older_than_a_pushed_run_is_passed_over(self, pool_device):
        pool_device._handle_message(self._RUN_SUMMARY)
        older = [{"piid": 2, "value": 105}, {"piid": 101, "value": 1796851822 - 86400}]
        pool_device._cloud_device.get_event_history = Mock(return_value=[self._history_record(older)])

        pool_device.read_last_run_from_history()

        assert pool_device.last_run["duration_minutes"] == 72

    def test_pool_robot_history_without_an_end_time_does_not_replace_a_pushed_run(self, pool_device):
        pool_device._handle_message(self._RUN_SUMMARY)
        undated = [{"piid": 2, "value": 105}, {"piid": 64, "value": 124}]
        pool_device._cloud_device.get_event_history = Mock(return_value=[self._history_record(undated)])

        pool_device.read_last_run_from_history()

        assert pool_device.last_run["duration_minutes"] == 72
        assert pool_device.totals["runs"] == 125

    def test_pool_robot_run_pushed_during_the_history_read_wins(self, pool_device):
        """The cloud answers with the run before; meanwhile the robot reports the one just ended."""
        previous = [{"piid": 2, "value": 105}, {"piid": 101, "value": 1796851822 - 86400}]

        def read(*args):
            pool_device._handle_message(self._RUN_SUMMARY)
            return [self._history_record(previous)]

        pool_device._cloud_device.get_event_history = Mock(side_effect=read)
        pool_device.read_last_run_from_history()

        assert pool_device.last_run["duration_minutes"] == 72

    def test_pool_robot_run_summary_takes_none_of_the_mowing_handling(self, pool_device, caplog):
        """No mowing progress, no mission file download for a pool robot."""
        caplog.set_level("DEBUG")
        pool_device._mission_completion_handler.download_data_file = Mock()

        pool_device._handle_message(self._RUN_SUMMARY)

        pool_device._mission_completion_handler.download_data_file.assert_not_called()
        assert not pool_device._mission_completed_event.is_set()
        assert "Mission ended early" not in caplog.text

    def test_pool_robot_run_summary_with_missing_figures(self, pool_device):
        pool_device._handle_message({
            "id": 3, "method": "event_occured",
            "params": {"siid": 4, "eiid": 1, "arguments": [{"piid": 2, "value": 15}]},
        })

        assert pool_device.last_run == {
            "duration_minutes": 15,
            "area_sqm": None,
            "filtered_water_liters": None,
            "battery_used_percent": None,
            "ended_at": None,
        }

    @pytest.mark.parametrize("ended", [10**20, -5, float("nan"), float("inf")])
    def test_pool_robot_run_summary_with_a_bad_end_time_keeps_the_rest(self, pool_device, ended):
        pool_device._handle_message({
            "id": 3, "method": "event_occured",
            "params": {"siid": 4, "eiid": 1, "arguments": [
                {"piid": 2, "value": 72}, {"piid": 101, "value": ended}, {"piid": 102, "value": float("nan")},
            ]},
        })

        assert pool_device.last_run["duration_minutes"] == 72
        assert pool_device.last_run["ended_at"] is None
        assert pool_device.last_run["filtered_water_liters"] is None

    @pytest.mark.parametrize("eiid", [100, 101])
    def test_pool_robot_run_records_on_siid_100_are_no_warning(self, pool_device, caplog, eiid):
        pool_device._handle_message({
            "id": 4, "method": "event_occured",
            "params": {"siid": 100, "eiid": eiid, "arguments": [{"piid": 0, "value": 1796847557}]},
        })

        assert not [r for r in caplog.records if r.levelname in ("WARNING", "ERROR")]
        assert "Unhandled" not in caplog.text

    def test_pool_robot_task_running_at_the_first_heartbeat_is_no_start(self, pool_device):
        """A task already running when the first heartbeat arrives did not just start."""
        notifications = []
        pool_device.register_property_callback(lambda name, value: notifications.append((name, value)))

        pool_device._handle_message(self._heartbeat(80, task_byte=0x21))

        assert pool_device.status == "cleaning"
        assert not [v for name, v in notifications if name == "device_code_info"]

    def test_pool_robot_heartbeat_above_100_keeps_the_reported_battery(self, pool_device):
        """A heartbeat value above 100 is no battery level; the level 3:1 reports stands."""
        pool_device._handle_message({
            "id": 3, "method": "properties_changed", "params": [{"piid": 1, "siid": 3, "value": 61}],
        })
        pool_device._handle_message(self._heartbeat(0x80 | 101))

        assert pool_device.battery_percent == 61

    def test_pool_robot_charging_above_100_is_charging_complete(self, pool_device):
        pool_device._handle_message(self._heartbeat(0x80 | 101))
        assert pool_device.status == "charging_complete"

        pool_device._handle_message(self._heartbeat(0x80 | 99))
        assert pool_device.status == "charging"

    def test_pool_robot_full_battery_is_announced(self, pool_device):
        pool_device._handle_message(self._heartbeat(0x80 | 99))
        notifications = []
        pool_device.register_property_callback(lambda name, value: notifications.append((name, value)))

        pool_device._handle_message(self._heartbeat(0x80 | 101))

        assert [name for name, _ in notifications if name == "status"] == ["status"]

    def test_pool_robot_above_100_off_the_charger_is_idle(self, pool_device):
        pool_device._handle_message(self._heartbeat(101))
        assert pool_device.status == "idle"

    def test_pool_robot_task_wins_over_charging_complete(self, pool_device):
        pool_device._handle_message(self._heartbeat(0x80 | 101, task_byte=0x21))
        assert pool_device.status == "cleaning"

    @staticmethod
    def _heartbeat_with(**bytes_at: int) -> dict:
        message = TestDreameSwbotDeviceMqtt._heartbeat(80)
        value = message["params"][0]["value"]
        for key, byte in bytes_at.items():
            value[int(key.removeprefix("b"))] = byte
        return message

    def test_pool_robot_no_fault(self, pool_device):
        assert pool_device.faults is None
        pool_device._handle_message(self._heartbeat(80))
        assert pool_device.faults == []

    @pytest.mark.parametrize(
        "bytes_at,faults",
        [
            ({"b1": 0x01}, ["left_wheel"]),
            ({"b1": 0x80}, ["discharge_high_temperature"]),
            ({"b2": 0x02}, ["charge_high_temperature"]),
            ({"b2": 0x20}, ["charging"]),
            ({"b3": 0x01}, ["power_adapter"]),
            ({"b1": 0x0C, "b2": 0x40}, ["left_pump", "right_pump", "imu"]),
        ],
    )
    def test_pool_robot_faults_from_bytes_1_to_3(self, pool_device, bytes_at, faults):
        notifications = []
        pool_device.register_property_callback(lambda name, value: notifications.append((name, value)))

        pool_device._handle_message(self._heartbeat_with(**bytes_at))
        pool_device._handle_message(self._heartbeat_with(**bytes_at))

        assert pool_device.faults == faults
        assert notifications.count(("swbot_faults", faults)) == 1

    def test_pool_robot_unassigned_fault_bits_are_ignored(self, pool_device):
        pool_device._handle_message(self._heartbeat_with(b2=0x10, b3=0xFE))
        assert pool_device.faults == []

    def test_pool_robot_cleared_fault_is_announced(self, pool_device):
        pool_device._handle_message(self._heartbeat_with(b1=0x01))
        notifications = []
        pool_device.register_property_callback(lambda name, value: notifications.append((name, value)))

        pool_device._handle_message(self._heartbeat(80))

        assert pool_device.faults == []
        assert ("swbot_faults", []) in notifications

    @pytest.mark.parametrize("byte,dbm", [(190, -66), (229, -27), (255, -1)])
    def test_pool_robot_wifi_signal_from_byte_10(self, pool_device, byte, dbm):
        notifications = []
        pool_device.register_property_callback(lambda name, value: notifications.append((name, value)))
        assert pool_device.wifi_signal_dbm is None

        pool_device._handle_message(self._heartbeat_with(b10=byte))
        pool_device._handle_message(self._heartbeat_with(b10=byte))

        assert pool_device.wifi_signal_dbm == dbm
        assert notifications.count(("swbot_wifi_signal", dbm)) == 1

    @pytest.mark.parametrize("byte", [0, 20, 127, 128])
    def test_pool_robot_wifi_byte_without_a_reading(self, pool_device, byte):
        """As on the mowers: only a negative value above -128 is a reading."""
        pool_device._handle_message(self._heartbeat_with(b10=190))
        notifications = []
        pool_device.register_property_callback(lambda name, value: notifications.append((name, value)))

        pool_device._handle_message(self._heartbeat_with(b10=byte))
        pool_device._handle_message(self._heartbeat_with(b10=byte))

        assert pool_device.wifi_signal_dbm is None
        assert notifications.count(("swbot_wifi_signal", None)) == 1

    def test_pool_robot_short_heartbeat_leaves_the_wifi_signal_unknown(self, pool_device):
        pool_device._handle_message({
            "id": 1, "method": "properties_changed",
            "params": [{"piid": 1, "siid": 1, "value": [1, 0, 0, 0, 0, 0, 0, 0, 0, 0x80 | 50]}],
        })
        assert pool_device.wifi_signal_dbm is None

    def test_pool_robot_remaining_minutes(self, pool_device):
        """Bytes 11-12 carry the remaining minutes of the task, low byte first."""
        notifications = []
        pool_device.register_property_callback(lambda name, value: notifications.append((name, value)))
        assert pool_device.remaining_minutes is None

        pool_device._handle_message(self._heartbeat(80, task_byte=0x21, remaining=300))
        pool_device._handle_message(self._heartbeat(79, task_byte=0x21, remaining=300))

        assert pool_device.remaining_minutes == 300
        assert notifications.count(("swbot_remaining_minutes", 300)) == 1

    def test_pool_robot_zero_remaining_minutes_read_as_unknown(self, pool_device):
        """A robot that doesn't count down sends 0 all through a task: no figure, not '0 min'."""
        pool_device._handle_message(self._heartbeat(80, task_byte=0x21, remaining=300))
        pool_device._handle_message(self._heartbeat(80, task_byte=0x21, remaining=0))

        assert pool_device.remaining_minutes is None

    def test_pool_robot_short_heartbeat_leaves_the_task_unknown(self, pool_device):
        """A heartbeat too short to hold the task keeps 2:1 deciding."""
        pool_device._handle_message(self._status(4))
        pool_device._handle_message({
            "id": 1,
            "method": "properties_changed",
            "params": [{"piid": 1, "siid": 1, "value": [1, 0, 0, 0, 0, 0, 0, 0, 0, 0x80 | 50]}],
        })

        assert pool_device.status == "cleaning"
        assert pool_device.remaining_minutes is None

    def test_pool_robot_status_idle_when_no_charging_info(self, pool_device):
        """Status defaults to idle when no 1:1 data received yet and not cleaning."""
        # Fresh device has _swbot_charging=None and status_code=0
        assert pool_device._swbot_charging is None
        assert pool_device.status == "idle"

    def test_pool_robot_event_clean_finish(self, pool_device):
        """siid 20 / eiid 1 (CLEAN_FINISH) raises an info notification."""
        notifications = []
        pool_device.register_property_callback(lambda name, value: notifications.append((name, value)))

        pool_device._handle_message({
            "id": 200,
            "method": "event_occured",
            "params": {"siid": 20, "piid": 0, "eiid": 1, "arguments": []},
        })

        info = [v for name, v in notifications if name == "device_code_info"]
        assert len(info) == 1
        assert info[0]["code"] == "CLEAN_FINISH"

    def test_pool_robot_event_low_battery(self, pool_device):
        """siid 20 / eiid 2 (LOW_BATTERY) raises a warning notification."""
        notifications = []
        pool_device.register_property_callback(lambda name, value: notifications.append((name, value)))

        pool_device._handle_message({
            "id": 201,
            "method": "event_occured",
            "params": {"siid": 20, "piid": 0, "eiid": 2, "arguments": []},
        })

        warnings = [v for name, v in notifications if name == "device_code_warning"]
        assert len(warnings) == 1
        assert warnings[0]["code"] == "LOW_BATTERY"

    def test_pool_robot_event_string_siid_eiid(self, pool_device):
        """Event ids arriving as strings are coerced and still handled (defensive)."""
        notifications = []
        pool_device.register_property_callback(lambda name, value: notifications.append((name, value)))

        pool_device._handle_message({
            "id": 202,
            "method": "event_occured",
            "params": {"siid": "20", "piid": "0", "eiid": "1"},
        })

        assert any(name == "device_code_info" for name, _ in notifications)

    def test_pool_robot_status_cleaning_raises_started(self, pool_device):
        """A status transition into cleaning (4) derives a 'started' info notification."""
        notifications = []
        pool_device.register_property_callback(lambda name, value: notifications.append((name, value)))

        pool_device._handle_message({
            "id": 400,
            "method": "properties_changed",
            "params": [{"piid": 1, "siid": 2, "value": 4}],
        })

        info = [v for name, v in notifications if name == "device_code_info"]
        assert len(info) == 1
        assert info[0]["code"] == "CLEAN_START"

    def test_pool_robot_started_not_repeated_while_cleaning(self, pool_device):
        """The 'started' notification only fires on entry to cleaning, not on later cleaning updates."""
        notifications = []
        pool_device.register_property_callback(lambda name, value: notifications.append((name, value)))

        cleaning = {
            "id": 401,
            "method": "properties_changed",
            "params": [{"piid": 1, "siid": 2, "value": 4}],
        }
        idle = {
            "id": 402,
            "method": "properties_changed",
            "params": [{"piid": 1, "siid": 2, "value": 1}],
        }
        pool_device._handle_message(cleaning)
        pool_device._handle_message(cleaning)  # repeated, no transition
        pool_device._handle_message(idle)
        pool_device._handle_message(cleaning)  # re-entry, fires again

        starts = [v for name, v in notifications if name == "device_code_info" and v["code"] == "CLEAN_START"]
        assert len(starts) == 2
