from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import APP_STATE_RUNNING, CONF_HOST, CONF_NAME, DOMAIN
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
    entities: list[SensorEntity] = [
        MacRunningAppsCountSensor(coordinator, entry),
        MacLastOperationSensor(coordinator, entry),
    ]
    if coordinator.prlctl_path:
        entities.extend(
            [
                MacRunningVMsCountSensor(coordinator, entry),
                MacSuspendedVMsCountSensor(coordinator, entry),
            ]
        )
    async_add_entities(entities)


class MacRunningAppsCountSensor(CoordinatorEntity[MacControlCoordinator], SensorEntity):
    _attr_has_entity_name = True
    _attr_translation_key = "running_apps_count"

    def __init__(self, coordinator: MacControlCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_running_apps_count"
        self._attr_device_info = _device_info(entry)

    @property
    def available(self) -> bool:
        return bool(super().available and self.coordinator.data and self.coordinator.data.available)

    @property
    def native_value(self) -> int | None:
        if not self.coordinator.data:
            return None
        return sum(1 for st in self.coordinator.data.app_states.values() if st == APP_STATE_RUNNING)


class MacRunningVMsCountSensor(CoordinatorEntity[MacControlCoordinator], SensorEntity):
    _attr_has_entity_name = True
    _attr_translation_key = "running_vms_count"

    def __init__(self, coordinator: MacControlCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_running_vms_count"
        self._attr_device_info = _device_info(entry)

    @property
    def available(self) -> bool:
        return bool(
            super().available
            and self.coordinator.data
            and self.coordinator.data.available
            and self.coordinator.data.vms_available
        )

    @property
    def native_value(self) -> int | None:
        if not self.coordinator.data:
            return None
        return sum(1 for vm in self.coordinator.data.vms if vm.status == "running")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        if not self.coordinator.data:
            return {}
        return {"vms_updated_at": self.coordinator.data.vms_updated_at}


class MacSuspendedVMsCountSensor(CoordinatorEntity[MacControlCoordinator], SensorEntity):
    _attr_has_entity_name = True
    _attr_translation_key = "suspended_vms_count"

    def __init__(self, coordinator: MacControlCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_suspended_vms_count"
        self._attr_device_info = _device_info(entry)

    @property
    def available(self) -> bool:
        return bool(
            super().available
            and self.coordinator.data
            and self.coordinator.data.available
            and self.coordinator.data.vms_available
        )

    @property
    def native_value(self) -> int | None:
        if not self.coordinator.data:
            return None
        return sum(1 for vm in self.coordinator.data.vms if vm.status == "suspended")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        if not self.coordinator.data:
            return {}
        return {"vms_updated_at": self.coordinator.data.vms_updated_at}


class MacLastOperationSensor(CoordinatorEntity[MacControlCoordinator], SensorEntity):
    _attr_has_entity_name = True
    _attr_translation_key = "last_operation"

    def __init__(self, coordinator: MacControlCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_last_operation"
        self._attr_device_info = _device_info(entry)

    @property
    def native_value(self) -> str | None:
        if not self.coordinator.data:
            return None
        return self.coordinator.data.last_operation.status

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        if not self.coordinator.data:
            return {}
        op = self.coordinator.data.last_operation
        return {
            "timestamp": op.timestamp,
            "duration_sec": op.duration_sec,
            "closed_apps": op.closed_apps,
            "suspended_vms": op.suspended_vms,
            "failed_app": op.failed_app,
            "error": op.error,
        }
