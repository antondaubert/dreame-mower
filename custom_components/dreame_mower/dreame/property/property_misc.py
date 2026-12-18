"""Handlers for the heartbeat (1:1) and the settings change announcement (2:51)."""

from __future__ import annotations

import json
import logging
from typing import Any, Callable
from ..const import PROPERTY_1_1, SETTINGS_CHANGE_PROPERTY

# Heartbeat (prop 1:1) decoded constants
_MAIN_STATE_MOWING = 4
PROPERTY_1_1_TASK_STATUS_NAME = "property_1_1_task_status"
PROPERTY_1_1_SIGNAL_NAME = "property_1_1_signal"
PROPERTY_1_1_ACTIVE_CODES_NAME = "property_1_1_active_codes"
PROPERTY_1_1_ROBOT_STATE_NAME = "property_1_1_robot_state"

# Byte 14 of the heartbeat says where the mower stands: bits 0-1 whether it
# knows where it is, bits 2-4 its way to and from the station, bit 6 that it
# is leaving the station.
_ROBOT_STATE_INDEX = 14
_LOCATION_STATES = {0: "idle", 1: "relocating", 2: "locating_failed", 3: "located"}
_DOCKING_STATES = {
    0: "in_station",
    1: "out_of_station",
    2: "pause_docking",
    3: "finish_docking",
    4: "docking_failed",
    5: "docking_in_base",
}
_LEAVING_STATION_BIT = 0x40
# Byte 15 says, while the mower mows, the task's mode (bits 1 and up) and
# whether a schedule started it (bit 0).
_WORK_MODE_INDEX = 15
# Byte 11 carries the battery level, with bit 7 set while the mower charges.
_BATTERY_INDEX = 11
_CHARGING_BIT = 0x80
# A heartbeat with this sub-state and one of these station states describes
# no real state of the mower; it is passed over.
_SPURIOUS_SUB_STATE = 0x28
_SPURIOUS_STATION_STATES = frozenset({4, 7})
SETTINGS_CHANGED_PROPERTY_NAME = "device_settings_changed"

# The heartbeat carries the codes the device currently reports as a bitmask in
# bytes 1 to 10: bit N of byte i stands for code i * 8 + N, the same numbering
# the device code property (2:2) uses. Unlike that property, which announces a
# code once as it happens, the bitmask is live state — a bit stays set for as
# long as the condition holds and clears on its own once it no longer does.
_ACTIVE_CODE_BITMASK_START = 1
_ACTIVE_CODE_BITMASK_END = 11
_BITS_PER_BYTE = 8
# Bit 79 is set in every heartbeat regardless of what the device reports, so it
# carries no condition and is left out.
_ACTIVE_CODE_SENTINEL_BIT = 79

# Mowing task status decoded from the heartbeat byte 13 (subState). The raw byte
# encodes the task status as (subState - base); the resulting index maps to the
# task-status enum below. The status is only meaningful while the main state is
# "mowing"; in any other main state there is no active mowing task ("idle").
#
# "returning_to_dock" is a transient state the robot passes through while driving
# back to the dock — both after completing a run (finished → returning_to_dock →
# exit → idle) and after an interruption (mowing → returning_to_dock → paused).
# An interrupted task comes to rest at "paused", which is the resumable state.
_TASK_STATUS_SUBSTATE_BASE = 33
_TASK_STATUS_BY_INDEX: dict[int, str] = {
    0: "idle",
    1: "starting",
    2: "mowing",
    3: "paused",
    4: "finished",
    5: "failed",
    6: "exit",
    7: "returning_to_dock",
}
# Ordered tuple of every possible task-status value, for sensor enum options.
TASK_STATUS_OPTIONS: tuple[str, ...] = tuple(_TASK_STATUS_BY_INDEX.values())

# Task statuses that mean no mowing session is in progress. Every other decoded
# status (starting/mowing/paused/finished/failed/returning_to_dock) means a
# session is active and the live map should keep running — including while the
# task is paused at the dock. The session only ends at "exit"/"idle".
_INACTIVE_TASK_STATUSES = frozenset({"idle", "exit"})

# The heartbeat reports the cellular (Link) module's signal strength in byte 18
# as a signed byte. The value doubles as the module's state: 127 means no module
# is fitted, a negative value (raw byte 128 or above) means the module is fitted
# and its data plan is valid, and anything else means it is fitted but its plan
# no longer is. The off-map alarm and the mower's location reports only work
# while the plan is valid, which is what makes the state worth decoding.
_LINK_MODULE_RSSI_INDEX = 18
_LINK_MODULE_ABSENT_RSSI = 127
_LINK_MODULE_VALID_PLAN_RSSI = 128

# Frame delimiter at both ends of the heartbeat payload.
_HEARTBEAT_SENTINEL = 0xCE

# Byte 17 is the Wi-Fi link's signal strength as a signed byte: a negative value
# above -128 is the RSSI in dBm. Any other value is taken as no reading (the
# connectivity poll already treats zero as no Wi-Fi uplink).
_WIFI_RSSI_INDEX = 17

# The 22-byte heartbeat (dreame.mower.g2541e, A3 AWD Pro) and the 21-byte one
# (mova.mower.g2529e) frame the payload with the sentinel at both ends and carry
# the signal bytes at the same offsets.
_HEARTBEAT_LENGTHS_WITH_SIGNAL = (20, 21, 22)


def signal_dbm(raw: int | None) -> int | None:
    """Return a signal byte as dBm, or None when it carries no reading.

    -128 dBm (raw 128), the lowest a signed byte goes, lies far below any usable
    link, so it is taken as a placeholder rather than a reading.
    """
    if raw is None or raw <= 128:
        return None
    return raw - 256

_LOGGER = logging.getLogger(__name__)


class Property11Handler:
    """Handler for property 1:1, the mower's heartbeat.

    Its 20-byte form carries the mowing task status, the codes the mower
    currently reports, where it stands and what it does, and the state of the
    cellular module.
    """
    
    def __init__(self) -> None:
        """Initialize property handler."""
        self._task_status: str | None = None
        self._active_codes: frozenset[int] | None = None
        self._link_module_rssi: int | None = None
        self._wifi_rssi: int | None = None
        self._robot_state: dict[str, Any] | None = None

    def parse_value(self, value: list[int], notify_callback: Callable[[str, Any], None] | None = None) -> bool:
        """Parse and log property 1:1 value."""
        try:
            if not isinstance(value, list):
                _LOGGER.warning("Property 1:1 unexpected type: %s, value: %s", type(value), value)
                return False

            # Known format: 20-byte array with sentinel 0xCE at positions 0 and 19
            if len(value) == 20 and value[0] == 206 and value[19] == 206:
                raw_battery = value[11]  # byte 11: raw battery state with charging flag
                main_state = (value[12] & 0x0F) - 1  # byte 12: (mainState+1) | (seq<<4)
                sub_state = value[13]  # byte 13: subState
                _LOGGER.debug(
                    "Property 1:1 received - raw_battery: %d, main_state: %d, sub_state: %d",
                    raw_battery, main_state, sub_state,
                )
                self._update_task_status(main_state, sub_state, notify_callback)
                self._update_active_codes(value, notify_callback)
                self._update_robot_state(value, main_state, sub_state, notify_callback)
                self.update_signal(value, notify_callback)
            elif len(value) == 24:
                # 24-byte variant of mova.mower.g2405c
                _LOGGER.debug("Property 1:1 received (24-byte variant): %s", value)
            elif len(value) == 22:
                # 22-byte variant of the A3 AWD Pro
                _LOGGER.debug("Property 1:1 received (22-byte variant): %s", value)
                self.update_signal(value, notify_callback)
            elif len(value) == 21 and value[0] == _HEARTBEAT_SENTINEL and value[-1] == _HEARTBEAT_SENTINEL:
                # 21-byte variant of mova.mower.g2529e
                _LOGGER.debug("Property 1:1 received (21-byte variant): %s", value)
                self.update_signal(value, notify_callback)
            elif len(value) == 20:
                # 20-byte variant without the 0xCE frame, sent by the pool robots
                _LOGGER.debug("Property 1:1 received (20-byte alt-sentinel variant): %s", value)
            else:
                _LOGGER.warning("Property 1:1 unrecognised format (len=%d): %s", len(value), value)
                return False

            return True

        except Exception as ex:
            _LOGGER.error("Failed to parse property 1:1: %s", ex)
            return False

    def update_signal(
        self,
        value: Any,
        notify_callback: Callable[[str, Any], None] | None,
    ) -> bool:
        """Update the link signal bytes from a heartbeat, notifying on change.

        Also fed by the cloud connectivity poll, so the readings refresh even
        when the mower pushes no heartbeat over MQTT.
        """
        if (
            not isinstance(value, list)
            or len(value) not in _HEARTBEAT_LENGTHS_WITH_SIGNAL
            or value[0] != _HEARTBEAT_SENTINEL
            or value[-1] != _HEARTBEAT_SENTINEL
        ):
            return False

        before = (self.wifi_signal_dbm, self.cellular_signal_dbm)
        self._wifi_rssi = int(value[_WIFI_RSSI_INDEX])
        self._link_module_rssi = int(value[_LINK_MODULE_RSSI_INDEX])
        after = (self.wifi_signal_dbm, self.cellular_signal_dbm)
        if after != before and notify_callback is not None:
            notify_callback(PROPERTY_1_1_SIGNAL_NAME, after)
        return True

    def _update_task_status(
        self,
        main_state: int,
        sub_state: int,
        notify_callback: Callable[[str, Any], None] | None,
    ) -> None:
        """Update the decoded task status and derived resumable flag, notifying on change."""
        if main_state == _MAIN_STATE_MOWING:
            status = _TASK_STATUS_BY_INDEX.get(sub_state - _TASK_STATUS_SUBSTATE_BASE)
        else:
            # No mowing task in progress in any other main state.
            status = "idle"
        if status != self._task_status:
            self._task_status = status
            if notify_callback is not None:
                notify_callback(PROPERTY_1_1_TASK_STATUS_NAME, status)

    @staticmethod
    def _decode_active_codes(value: list[int]) -> frozenset[int]:
        """Decode the codes the heartbeat currently reports as set."""
        active_codes = set()
        bitmask = value[_ACTIVE_CODE_BITMASK_START:_ACTIVE_CODE_BITMASK_END]
        for byte_index, byte in enumerate(bitmask):
            for bit in range(_BITS_PER_BYTE):
                if byte & (1 << bit):
                    code = byte_index * _BITS_PER_BYTE + bit
                    if code != _ACTIVE_CODE_SENTINEL_BIT:
                        active_codes.add(code)
        return frozenset(active_codes)

    def _update_active_codes(
        self,
        value: list[int],
        notify_callback: Callable[[str, Any], None] | None,
    ) -> None:
        """Update the codes the device currently reports, notifying on change."""
        active_codes = self._decode_active_codes(value)
        if active_codes == self._active_codes:
            return

        _LOGGER.debug(
            "Heartbeat active codes changed: %s -> %s",
            sorted(self._active_codes) if self._active_codes is not None else None,
            sorted(active_codes),
        )
        self._active_codes = active_codes
        if notify_callback is not None:
            notify_callback(PROPERTY_1_1_ACTIVE_CODES_NAME, active_codes)

    def _update_robot_state(
        self,
        value: list[int],
        main_state: int,
        sub_state: int,
        notify_callback: Callable[[str, Any], None] | None,
    ) -> None:
        """Update where the mower stands and what it does, notifying on change."""
        station = value[_ROBOT_STATE_INDEX]
        if sub_state == _SPURIOUS_SUB_STATE and station & 0x1F in _SPURIOUS_STATION_STATES:
            return
        work = value[_WORK_MODE_INDEX]
        state = {
            "main_state": main_state,
            "sub_state": sub_state,
            "location": _LOCATION_STATES[station & 0x03],
            "docking": _DOCKING_STATES.get((station >> 2) & 0x07, "unknown"),
            "leaving_station": bool(station & _LEAVING_STATION_BIT),
            "work_mode": work >> 1 if main_state == _MAIN_STATE_MOWING else None,
            "scheduled": bool(work & 1) if main_state == _MAIN_STATE_MOWING else None,
            "charging": bool(value[_BATTERY_INDEX] & _CHARGING_BIT),
        }
        if state == self._robot_state:
            return
        self._robot_state = state
        if notify_callback is not None:
            notify_callback(PROPERTY_1_1_ROBOT_STATE_NAME, dict(state))

    @property
    def robot_state(self) -> dict[str, Any] | None:
        """Return where the mower stands and what it does (None until a heartbeat is seen)."""
        return dict(self._robot_state) if self._robot_state is not None else None

    @property
    def active_codes(self) -> frozenset[int] | None:
        """Return the codes the device currently reports (None until a heartbeat is seen)."""
        return self._active_codes

    @property
    def task_status(self) -> str | None:
        """Return the decoded mowing task status (None until a heartbeat is seen)."""
        return self._task_status

    @property
    def mowing_session_active(self) -> bool:
        """Return True while a mowing session is in progress (drives the live map)."""
        return (
            self._task_status is not None
            and self._task_status not in _INACTIVE_TASK_STATUSES
        )

    @property
    def link_module_installed(self) -> bool | None:
        """Return whether a cellular module is fitted (None until a heartbeat is seen)."""
        if self._link_module_rssi is None:
            return None
        return self._link_module_rssi != _LINK_MODULE_ABSENT_RSSI

    @property
    def link_module_plan_valid(self) -> bool | None:
        """Return whether the fitted module's data plan is valid (None until a heartbeat is seen)."""
        if self._link_module_rssi is None:
            return None
        return self._link_module_rssi >= _LINK_MODULE_VALID_PLAN_RSSI

    @property
    def wifi_signal_dbm(self) -> int | None:
        """Return the Wi-Fi signal in dBm (None off Wi-Fi or until a heartbeat is seen)."""
        return signal_dbm(self._wifi_rssi)

    @property
    def cellular_signal_dbm(self) -> int | None:
        """Return the cellular signal in dBm (None without a module on a valid plan)."""
        return signal_dbm(self._link_module_rssi)


class SettingsChangeHandler:
    """Handler for generic settings change acknowledgment property (2:51).

    The device announces every settings change here, whoever made it. The value
    it carries is the changed setting on its own, without anything naming which
    setting that is — a bare list of numbers is as consistent with the rain
    settings as with the do-not-disturb window. It therefore only says *that*
    something changed, which is the cue to read the settings record back.
    """

    def parse_value(
        self,
        value: Any,
        notify_callback: Callable[[str, Any], None] | None = None,
    ) -> bool:
        """Parse a settings change acknowledgment and announce it."""
        try:
            if not isinstance(value, dict):
                _LOGGER.warning("Invalid settings change value type: %s, value: %s", type(value), value)
                return False

            # Log the settings change as info with JSON content
            _LOGGER.info("Settings change acknowledged (2:51): %s", json.dumps(value))
            if notify_callback is not None:
                notify_callback(SETTINGS_CHANGED_PROPERTY_NAME, value)
            return True

        except Exception as ex:
            _LOGGER.error("Failed to parse settings change acknowledgment: %s, value: %s", ex, value)
            return False


class MiscPropertyHandler:
    """Unified handler for all miscellaneous properties."""
    
    def __init__(self) -> None:
        """Initialize misc property handler."""
        self._property_1_1_handler = Property11Handler()
        self._settings_change_handler = SettingsChangeHandler()
    
    @staticmethod
    def matches(siid: int, piid: int) -> bool:
        """Check if a property is a miscellaneous property."""
        return PROPERTY_1_1.matches(siid, piid) or SETTINGS_CHANGE_PROPERTY.matches(siid, piid)
    
    @property
    def task_status(self) -> str | None:
        """Return the decoded mowing task status from the heartbeat."""
        return self._property_1_1_handler.task_status

    @property
    def mowing_session_active(self) -> bool:
        """Return True while a mowing session is in progress."""
        return self._property_1_1_handler.mowing_session_active

    @property
    def active_codes(self) -> frozenset[int] | None:
        """Return the codes the device currently reports in its heartbeat."""
        return self._property_1_1_handler.active_codes

    @property
    def robot_state(self) -> dict[str, Any] | None:
        """Return where the mower stands and what it does, from the heartbeat."""
        return self._property_1_1_handler.robot_state

    @property
    def link_module_installed(self) -> bool | None:
        """Return whether the mower reports a cellular module fitted."""
        return self._property_1_1_handler.link_module_installed

    @property
    def link_module_plan_valid(self) -> bool | None:
        """Return whether the cellular module's data plan is still valid."""
        return self._property_1_1_handler.link_module_plan_valid

    @property
    def wifi_signal_dbm(self) -> int | None:
        """Return the Wi-Fi signal in dBm reported by the heartbeat."""
        return self._property_1_1_handler.wifi_signal_dbm

    @property
    def cellular_signal_dbm(self) -> int | None:
        """Return the cellular signal in dBm reported by the heartbeat."""
        return self._property_1_1_handler.cellular_signal_dbm

    def update_signal(self, value: Any, notify_callback: Callable[[str, Any], None]) -> bool:
        """Update the link signal readings from a polled heartbeat."""
        return self._property_1_1_handler.update_signal(value, notify_callback)

    def handle_property_update(self, siid: int, piid: int, value: Any, notify_callback: Callable[[str, Any], None]) -> bool:
        """Handle miscellaneous property updates."""
        try:
            if PROPERTY_1_1.matches(siid, piid):
                return self._property_1_1_handler.parse_value(value, notify_callback)
            elif SETTINGS_CHANGE_PROPERTY.matches(siid, piid):
                return self._settings_change_handler.parse_value(value, notify_callback)
            else:
                # Property not handled by this handler
                return False
                
        except Exception as ex:
            _LOGGER.error("Failed to handle misc property %d:%d:%s: %s", siid, piid, value, ex)
            return False
