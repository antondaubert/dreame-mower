"""Minimal sensor platform for Dreame Mower Implementation."""

from __future__ import annotations

from datetime import datetime
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.components.sensor import RestoreSensor, SensorEntity, SensorDeviceClass, SensorStateClass
from homeassistant.const import PERCENTAGE, SIGNAL_STRENGTH_DECIBELS_MILLIWATT, EntityCategory, UnitOfArea, UnitOfTime, UnitOfVolume

from .const import DATA_COORDINATOR, DOMAIN
from .coordinator import DreameMowerCoordinator
from .dreame.device import CONSUMABLE_COUNTER_TOTAL_MINUTES, DreameSwbotDevice
from .dreame.property.property_misc import TASK_STATUS_OPTIONS
from .entity import DreameMowerEntity
from .config_flow import DEVICE_TYPE_SWBOT

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Dreame Mower sensors from config entry."""
    coordinator: DreameMowerCoordinator = hass.data[DOMAIN][entry.entry_id][DATA_COORDINATOR]
    
    if coordinator.device_type == DEVICE_TYPE_SWBOT:
        sensors = [
            DreameMowerBatterySensor(coordinator),
            DreameMowerStatusSensor(coordinator),
            DreameMowerAccountSensor(coordinator),
            DreameSwbotRemainingTimeSensor(coordinator),
            DreameSwbotLastRunSensor(
                coordinator, "last_cleaning_duration", "duration_minutes", "mdi:timer-check-outline",
                SensorDeviceClass.DURATION, UnitOfTime.MINUTES,
            ),
            DreameSwbotLastRunSensor(
                coordinator, "last_cleaning_filtered_water", "filtered_water_liters", "mdi:water-sync",
                SensorDeviceClass.WATER, UnitOfVolume.LITERS,
            ),
            DreameSwbotLastRunSensor(
                coordinator, "last_cleaning_battery_used", "battery_used_percent", "mdi:battery-minus-outline",
                None, PERCENTAGE,
            ),
            DreameSwbotLastRunSensor(
                coordinator, "last_cleaning_end", "ended_at", "mdi:calendar-check",
                SensorDeviceClass.TIMESTAMP, None,
            ),
            DreameSwbotLastRunSensor(
                coordinator, "last_cleaning_area", "area_sqm", "mdi:texture-box",
                SensorDeviceClass.AREA, UnitOfArea.SQUARE_METERS,
            ),
            DreameSwbotTotalSensor(
                coordinator, "total_cleaned_area", "area_sqm", "mdi:texture-box",
                SensorDeviceClass.AREA, UnitOfArea.SQUARE_METERS,
            ),
            DreameSwbotTotalSensor(
                coordinator, "total_cleaning_time", "minutes", "mdi:timer-outline",
                SensorDeviceClass.DURATION, UnitOfTime.MINUTES,
            ),
            DreameSwbotTotalSensor(
                coordinator, "total_cleaning_runs", "runs", "mdi:counter", None, None,
            ),
            DreameSwbotFaultSensor(coordinator),
            DreameMowerSignalSensor(coordinator, "wifi_signal", "mdi:wifi"),
        ]
    else:
        # Full mower sensor set
        sensors = [
            DreameMowerBatterySensor(coordinator),
            DreameMowerStatusSensor(coordinator),
            DreameMowerAccountSensor(coordinator),
            DreameMowerChargingStatusSensor(coordinator),
            DreameMowerDeviceCodeSensor(coordinator),
            DreameMowerTaskSensor(coordinator),
            DreameMowerSignalSensor(coordinator, "wifi_signal", "mdi:wifi"),
            DreameMowerSignalSensor(coordinator, "cellular_signal", "mdi:signal-cellular-3"),
            DreameMowerProgressSensor(coordinator),
            DreameMowerConsumableHealthSensor(coordinator, "blade", 0, CONSUMABLE_COUNTER_TOTAL_MINUTES["blade"], "mdi:scissors-cutting"),
            DreameMowerConsumableHealthSensor(coordinator, "brush", 1, CONSUMABLE_COUNTER_TOTAL_MINUTES["brush"], "mdi:brush"),
            DreameMowerConsumableHealthSensor(coordinator, "robot", 2, CONSUMABLE_COUNTER_TOTAL_MINUTES["robot"], "mdi:robot"),
        ]

        # The rain protection end exists only on mowers that offer rain protection.
        @callback
        def add_rain_end() -> None:
            if coordinator.supports_rain_protection:
                async_add_entities([DreameMowerRainProtectionEndSensor(coordinator)])
            else:
                _LOGGER.debug(
                    "Skipping the rain protection end sensor: device %s reported no rain settings",
                    coordinator.device_name,
                )

        coordinator.async_when_probed(add_rain_end)

    async_add_entities(sensors)


class DreameMowerBatterySensor(DreameMowerEntity, SensorEntity):
    """Battery level sensor for Dreame Mower."""

    def __init__(self, coordinator: DreameMowerCoordinator) -> None:
        """Initialize the battery sensor."""
        super().__init__(coordinator, "battery")
        self._attr_device_class = SensorDeviceClass.BATTERY
        self._attr_state_class = SensorStateClass.MEASUREMENT
        self._attr_native_unit_of_measurement = PERCENTAGE
        self._attr_icon = "mdi:battery"

    @property
    def native_value(self) -> int | None:
        """Return the battery level."""
        return self.coordinator.device_battery_percent


class DreameMowerStatusSensor(DreameMowerEntity, SensorEntity):
    """Status sensor for Dreame Mower."""

    def __init__(self, coordinator: DreameMowerCoordinator) -> None:
        """Initialize the status sensor."""
        super().__init__(coordinator, "status")
        self._attr_icon = "mdi:robot-mower"
        self._attr_translation_key = "status"

    @property
    def native_value(self) -> str | None:
        """Return the mower status."""
        return self.coordinator.device_status


class DreameSwbotRemainingTimeSensor(DreameMowerEntity, SensorEntity):
    """How long the pool robot's task still takes, as the robot reports it."""

    _attr_translation_key = "remaining_cleaning_time"
    _attr_icon = "mdi:timer-sand"
    _attr_device_class = SensorDeviceClass.DURATION
    _attr_native_unit_of_measurement = UnitOfTime.MINUTES

    def __init__(self, coordinator: DreameMowerCoordinator) -> None:
        """Initialize the remaining time sensor."""
        super().__init__(coordinator, "remaining_cleaning_time")

    @property
    def native_value(self) -> int | None:
        """Return the remaining minutes of the running task."""
        device = self.coordinator.device
        return device.remaining_minutes if isinstance(device, DreameSwbotDevice) else None


class DreameSwbotLastRunSensor(DreameMowerEntity, RestoreSensor):
    """One figure of the pool robot's last cleaning run.

    The robot reports them once, when the run ends, so the value is kept
    across restarts.
    """

    # Whole numbers; an area or volume would otherwise show two decimals.
    _attr_suggested_display_precision = 0

    def __init__(
        self,
        coordinator: DreameMowerCoordinator,
        key: str,
        field: str,
        icon: str,
        device_class: SensorDeviceClass | None,
        unit: str | None,
    ) -> None:
        """Initialize the last run sensor."""
        super().__init__(coordinator, key)
        self._attr_translation_key = key
        self._attr_icon = icon
        self._attr_device_class = device_class
        self._attr_native_unit_of_measurement = unit
        self._field = field
        self._restored: Any = None

    async def async_added_to_hass(self) -> None:
        """Take up the value from before the restart."""
        await super().async_added_to_hass()
        last = await self.async_get_last_sensor_data()
        if last is not None:
            self._restored = last.native_value

    @property
    def native_value(self) -> Any:
        """Return the figure of the last run, or the one restored."""
        device = self.coordinator.device
        last_run = device.last_run if isinstance(device, DreameSwbotDevice) else None
        if last_run is not None:
            return last_run.get(self._field)
        return self._restored


class DreameSwbotTotalSensor(DreameMowerEntity, SensorEntity):
    """One of the pool robot's totals over all its runs."""

    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_suggested_display_precision = 0

    def __init__(
        self,
        coordinator: DreameMowerCoordinator,
        key: str,
        field: str,
        icon: str,
        device_class: SensorDeviceClass | None,
        unit: str | None,
    ) -> None:
        """Initialize the total sensor."""
        super().__init__(coordinator, key)
        self._attr_translation_key = key
        self._attr_icon = icon
        self._attr_device_class = device_class
        self._attr_native_unit_of_measurement = unit
        self._field = field

    @property
    def native_value(self) -> int | None:
        """Return the total."""
        device = self.coordinator.device
        totals = device.totals if isinstance(device, DreameSwbotDevice) else None
        return totals.get(self._field) if totals else None


class DreameSwbotFaultSensor(DreameMowerEntity, SensorEntity):
    """The pool robot's fault, as its heartbeat reports it; all of them as an attribute."""

    _attr_translation_key = "pool_fault"
    _attr_icon = "mdi:alert-circle-outline"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = ["none", *DreameSwbotDevice.FAULT_KEYS]

    def __init__(self, coordinator: DreameMowerCoordinator) -> None:
        """Initialize the fault sensor."""
        super().__init__(coordinator, "pool_fault")

    def _faults(self) -> list[str] | None:
        device = self.coordinator.device
        return device.faults if isinstance(device, DreameSwbotDevice) else None

    @property
    def native_value(self) -> str | None:
        """Return the first fault, "none" without one."""
        faults = self._faults()
        if faults is None:
            return None
        return faults[0] if faults else "none"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """List every fault when more than one is reported."""
        return {"faults": self._faults() or []}


class DreameMowerAccountSensor(DreameMowerEntity, SensorEntity):
    """The account the device is reached through.

    A device can be reached through either a Dreamehome or a MOVAhome account,
    and a household often has more than one account to choose from. The sensor
    names the one this device is set up with, which is also the account whose
    app shows the same changes as the integration.
    """

    def __init__(self, coordinator: DreameMowerCoordinator) -> None:
        """Initialize the account sensor."""
        super().__init__(coordinator, "account")
        self._attr_icon = "mdi:account"
        self._attr_entity_category = EntityCategory.DIAGNOSTIC
        self._attr_translation_key = "account"

    @property
    def available(self) -> bool:
        """Return True regardless of the connection.

        The account is what the connection was set up with, so it is known even
        while the device is unreachable — which is when it is worth reading.
        """
        return True

    @property
    def native_value(self) -> str:
        """Return the account the connection was established with."""
        return self.coordinator.account_username

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return which cloud the account belongs to and where it is registered."""
        return {
            "account_type": self.coordinator.account_type,
            "country": self.coordinator.account_country,
        }


class DreameMowerChargingStatusSensor(DreameMowerEntity, SensorEntity):
    """Charging status sensor for Dreame Mower (3:2)."""

    def __init__(self, coordinator: DreameMowerCoordinator) -> None:
        """Initialize the charging status sensor."""
        super().__init__(coordinator, "charging_status")
        self._attr_icon = "mdi:lightning-bolt"
        self._attr_entity_category = EntityCategory.DIAGNOSTIC
        self._attr_translation_key = "charging_status"

    @property
    def native_value(self) -> str | None:
        """Return the charging status mapped text."""
        return self.coordinator.device_charging_status


class DreameMowerDeviceCodeSensor(DreameMowerEntity, SensorEntity):
    """The code that matters most of those the mower reports now.

    Read from the heartbeat, which says which codes are set for as long as
    their condition holds: an error before a warning, and both before a
    maintenance reminder or a notice. 0 while no code is set; as some models
    use 0 for a code of their own, only the codes attribute tells the two
    apart, and a 0 that stands for no code has no name, description or type.
    """

    def __init__(self, coordinator: DreameMowerCoordinator) -> None:
        """Initialize the device code sensor."""
        super().__init__(coordinator, "device_code")
        self._attr_entity_category = EntityCategory.DIAGNOSTIC
        self._attr_translation_key = "device_code"

    @property
    def native_value(self) -> int | None:
        """Return the current device code."""
        return self.coordinator.device_code

    @property
    def icon(self) -> str:
        """Return icon based on device code type."""
        details = self._details()
        code_type = details.get("type")
        if code_type == "error":
            return "mdi:alert-circle"
        if code_type == "warning":
            return "mdi:alert"
        return "mdi:information-outline"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the code's name, description and type, and every code set now."""
        code = self.coordinator.device_code
        if code is None:
            return {}
        return {"code": code, **self._details(), "codes": self.coordinator.device_active_codes}

    def _details(self) -> dict[str, str]:
        """Return the current code's name, description and type; none while no code is set."""
        code = self.coordinator.device_code
        if code is None or not self.coordinator.device_active_codes:
            return {}
        return self.coordinator.device_code_details(code)


class DreameMowerTaskSensor(DreameMowerEntity, SensorEntity):
    """Current mowing-task status for Dreame Mower.

    The value is decoded from the device heartbeat (prop 1:1). It reflects
    whether a task is in progress, paused, or interrupted by docking — and
    therefore whether pressing start will resume an unfinished task or
    begin a new one.
    """

    def __init__(self, coordinator: DreameMowerCoordinator) -> None:
        """Initialize the task sensor."""
        super().__init__(coordinator, "current_task")
        self._attr_icon = "mdi:clipboard-play"
        self._attr_entity_category = EntityCategory.DIAGNOSTIC
        self._attr_translation_key = "current_task"
        self._attr_device_class = SensorDeviceClass.ENUM
        self._attr_options = list(TASK_STATUS_OPTIONS)

    @property
    def native_value(self) -> str | None:
        """Return the current mowing task status."""
        return self.coordinator.device_task_status

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return supplementary task details from the device task descriptor.

        These come from the task descriptor (2:50) rather than the heartbeat;
        the device omits the optional fields (area/region/elapsed) while a task
        is paused or docked, so they may be ``None`` in those states.
        """
        attributes: dict[str, Any] = {}
        task_data = self.coordinator.current_task_data
        if task_data:
            attributes.update({
                "task_type": task_data.get("type"),
                "coverage_target": task_data.get("coverage_target"),
                "area_id": task_data.get("area_id"),
                "region_id": task_data.get("region_id"),
                "elapsed_time": task_data.get("elapsed_time"),
            })
        return attributes


class DreameMowerSignalSensor(DreameMowerEntity, SensorEntity):
    """Signal strength of one of the mower's links, from its heartbeat.

    Recorded alongside the mower's position (the mowing progress sensor's x and
    y), it shows where on the lawn each link weakens.
    """

    def __init__(self, coordinator: DreameMowerCoordinator, key: str, icon: str) -> None:
        """Initialize the signal sensor for the "wifi_signal" or "cellular_signal" link."""
        super().__init__(coordinator, key)
        self._key = key
        self._attr_device_class = SensorDeviceClass.SIGNAL_STRENGTH
        self._attr_state_class = SensorStateClass.MEASUREMENT
        self._attr_native_unit_of_measurement = SIGNAL_STRENGTH_DECIBELS_MILLIWATT
        self._attr_entity_category = EntityCategory.DIAGNOSTIC
        self._attr_icon = icon
        self._attr_translation_key = key

    @property
    def native_value(self) -> int | None:
        """Return the signal strength in dBm."""
        if self._key == "wifi_signal":
            return self.coordinator.wifi_signal_dbm
        return self.coordinator.cellular_signal_dbm


class DreameMowerProgressSensor(DreameMowerEntity, SensorEntity):
    """Mowing progress sensor for Dreame Mower."""

    def __init__(self, coordinator: DreameMowerCoordinator) -> None:
        """Initialize the progress sensor."""
        super().__init__(coordinator, "mowing_progress")
        self._attr_state_class = SensorStateClass.MEASUREMENT
        self._attr_native_unit_of_measurement = PERCENTAGE
        self._attr_icon = "mdi:percent"
        self._attr_translation_key = "mowing_progress"

    @property
    def native_value(self) -> float | None:
        """Return the mowing progress percentage."""
        progress = self.coordinator.mowing_progress_percent
        if progress is not None:
            return round(progress, 1)
        return None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the areas, and where the mower is and which way it faces.

        x and y are map units (mm, y up), as the map card draws them.
        """
        progress = self.coordinator.mowing_progress_percent
        coordinates = self.coordinator.mower_coordinates
        return {
            "current_area_sqm": self.coordinator.current_area_sqm,
            "total_area_sqm": self.coordinator.total_area_sqm,
            "progress_percent": round(progress, 1) if progress is not None else None,
            "x": coordinates[0] if coordinates else None,
            "y": coordinates[1] if coordinates else None,
            "heading": self.coordinator.mower_heading,
        }


class DreameMowerRainProtectionEndSensor(DreameMowerEntity, SensorEntity):
    """When rain protection lets the mower work again.

    The mower only reports a time while rain protection is holding it back; the
    sensor is unknown at any other time.
    """

    _attr_translation_key = "rain_protection_end"
    _attr_icon = "mdi:weather-sunny-alert"

    def __init__(self, coordinator: DreameMowerCoordinator) -> None:
        """Initialize the rain protection end sensor."""
        super().__init__(coordinator, "rain_protection_end")
        self._attr_device_class = SensorDeviceClass.TIMESTAMP

    @property
    def native_value(self) -> datetime | None:
        """Return when the mower may resume, or None while rain is not holding it back."""
        if not self.coordinator.rain_protection_active:
            return None
        return self.coordinator.rain_protection_end_time


_CONSUMABLE_ITEM_INDEX = {"blade": 0, "brush": 1, "robot": 2}


class DreameMowerConsumableHealthSensor(DreameMowerEntity, SensorEntity):
    """Remaining-life health sensor for one CMS consumable item."""

    def __init__(
        self,
        coordinator: DreameMowerCoordinator,
        item: str,
        index: int,
        total_minutes: int,
        icon: str,
    ) -> None:
        super().__init__(coordinator, f"consumable_{item}_health")
        self._item = item
        self._index = index
        self._total_minutes = total_minutes
        self._attr_state_class = SensorStateClass.MEASUREMENT
        self._attr_native_unit_of_measurement = PERCENTAGE
        self._attr_icon = icon
        self._attr_translation_key = f"consumable_{item}_health"

    def _used_minutes(self) -> int | None:
        values = self.coordinator.consumable_values
        if values is None or len(values) <= self._index:
            return None
        return max(0, min(int(values[self._index]), self._total_minutes))

    @property
    def native_value(self) -> float | None:
        used = self._used_minutes()
        if used is None:
            return None
        remaining = self._total_minutes - used
        return round((remaining / self._total_minutes) * 100, 1)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        used = self._used_minutes()
        if used is None:
            return {}
        remaining = self._total_minutes - used
        return {
            "used_hours": round(used / 60, 1),
            "remaining_hours": round(remaining / 60, 1),
            "total_hours": round(self._total_minutes / 60, 1),
        }

