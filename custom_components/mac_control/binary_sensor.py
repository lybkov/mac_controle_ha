from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import (
    APP_STATE_NOT_INSTALLED,
    APP_STATE_RUNNING,
    APP_STATE_UNKNOWN,
    CONF_APP_NAMES,
    CONF_HOST,
    CONF_NAME,
    DOMAIN,
)
from .coordinator import MacControlCoordinator


def _device_info(entry: ConfigEntry) -> DeviceInfo:
    return DeviceInfo(
        identifiers={(DOMAIN, entry.entry_id)},
        name=entry.data.get(CONF_NAME, entry.data[CONF_HOST]),
        manufacturer="Apple",
        model="macOS (SSH)",
    )


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    coordinator: MacControlCoordinator = hass.data[DOMAIN][entry.entry_id]
    app_names = entry.options.get(CONF_APP_NAMES, entry.data.get(CONF_APP_NAMES, {}))

    entities: list[BinarySensorEntity] = [
        MacAvailableBinarySensor(coordinator, entry),
        MacOperationRunningBinarySensor(coordinator, entry),
        MacControlBlockedBinarySensor(coordinator, entry),
    ]
    for bid in coordinator.selected_apps:
        entities.append(MacAppRunningBinarySensor(coordinator, entry, bid, app_names.get(bid, bid)))
    async_add_entities(entities)


class MacAvailableBinarySensor(CoordinatorEntity[MacControlCoordinator], BinarySensorEntity):
    _attr_has_entity_name = True
    _attr_translation_key = "mac_available"
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY

    def __init__(self, coordinator: MacControlCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_available"
        self._attr_device_info = _device_info(entry)

    @property
    def is_on(self) -> bool | None:
        return self.coordinator.data.available if self.coordinator.data else False


class MacOperationRunningBinarySensor(CoordinatorEntity[MacControlCoordinator], BinarySensorEntity):
    _attr_has_entity_name = True
    _attr_translation_key = "operation_running"
    _attr_device_class = BinarySensorDeviceClass.RUNNING

    def __init__(self, coordinator: MacControlCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_operation_running"
        self._attr_device_info = _device_info(entry)

    @property
    def is_on(self) -> bool | None:
        return self.coordinator.data.operation_running if self.coordinator.data else False


class MacControlBlockedBinarySensor(CoordinatorEntity[MacControlCoordinator], BinarySensorEntity):
    _attr_has_entity_name = True
    _attr_translation_key = "control_blocked"
    _attr_device_class = BinarySensorDeviceClass.PROBLEM

    def __init__(self, coordinator: MacControlCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_control_blocked"
        self._attr_device_info = _device_info(entry)

    @property
    def is_on(self) -> bool:
        return self.coordinator.operation_manager.host_state.uncertain

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        hs = self.coordinator.operation_manager.host_state
        return {
            "control_state": hs.control_state,
            "reason": hs.reason,
            "operation_id": hs.operation_id,
            "last_command_type": hs.last_command_type,
            "updated_at": hs.updated_at,
        }


class MacAppRunningBinarySensor(CoordinatorEntity[MacControlCoordinator], BinarySensorEntity):
    _attr_has_entity_name = True
    _attr_device_class = BinarySensorDeviceClass.RUNNING

    def __init__(self, coordinator: MacControlCoordinator, entry: ConfigEntry, bundle_id: str, app_name: str) -> None:
        super().__init__(coordinator)
        self._bundle_id = bundle_id
        self._attr_unique_id = f"{entry.entry_id}_app_{bundle_id}"
        self._attr_name = app_name
        self._attr_device_info = _device_info(entry)

    @property
    def available(self) -> bool:
        if not super().available or not self.coordinator.data or not self.coordinator.data.available:
            return False
        return self.coordinator.data.get_app_state(self._bundle_id) not in (
            APP_STATE_UNKNOWN,
            APP_STATE_NOT_INSTALLED,
        )

    @property
    def is_on(self) -> bool | None:
        if not self.coordinator.data:
            return None
        state = self.coordinator.data.get_app_state(self._bundle_id)
        if state in (APP_STATE_UNKNOWN, APP_STATE_NOT_INSTALLED):
            return None
        return state == APP_STATE_RUNNING
