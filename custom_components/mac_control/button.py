from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import CONF_APP_NAMES, CONF_HOST, CONF_NAME, DOMAIN
from .coordinator import MacControlCoordinator
from .exceptions import ConcurrentOperationError, MacControlError, UncertainStateError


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

    entities: list[ButtonEntity] = [
        MacQuitSelectedAppsButton(coordinator, entry),
        MacRefreshStateButton(coordinator, entry),
        MacRecoverControlButton(coordinator, entry),
    ]
    for bid in coordinator.selected_apps:
        entities.append(MacQuitSingleAppButton(coordinator, entry, bid, app_names.get(bid, bid)))
    async_add_entities(entities)


class MacQuitSelectedAppsButton(CoordinatorEntity[MacControlCoordinator], ButtonEntity):
    _attr_has_entity_name = True
    _attr_translation_key = "quit_selected_apps"

    def __init__(self, coordinator: MacControlCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_quit_selected_apps"
        self._attr_device_info = _device_info(entry)

    async def async_press(self) -> None:
        try:
            await self.coordinator.async_shutdown_apps(self.coordinator.selected_apps)
        except ConcurrentOperationError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="concurrent_operation",
            ) from err
        except UncertainStateError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="uncertain_state",
            ) from err
        except MacControlError as err:
            raise HomeAssistantError(str(err)) from err


class MacRefreshStateButton(CoordinatorEntity[MacControlCoordinator], ButtonEntity):
    _attr_has_entity_name = True
    _attr_translation_key = "refresh_state"

    def __init__(self, coordinator: MacControlCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_refresh_state"
        self._attr_device_info = _device_info(entry)

    async def async_press(self) -> None:
        await self.coordinator.async_request_refresh()


class MacRecoverControlButton(CoordinatorEntity[MacControlCoordinator], ButtonEntity):
    _attr_has_entity_name = True
    _attr_translation_key = "recover_control"

    def __init__(self, coordinator: MacControlCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_recover_control"
        self._attr_device_info = _device_info(entry)

    async def async_press(self) -> None:
        try:
            ok, reason = await self.coordinator.async_recover_control()
        except ConcurrentOperationError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="concurrent_operation",
            ) from err
        if not ok:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="recovery_failed",
                translation_placeholders={"reason": reason or "unknown"},
            )


class MacQuitSingleAppButton(CoordinatorEntity[MacControlCoordinator], ButtonEntity):
    _attr_has_entity_name = True
    _attr_translation_key = "quit_single_app"

    def __init__(self, coordinator: MacControlCoordinator, entry: ConfigEntry, bundle_id: str, app_name: str) -> None:
        super().__init__(coordinator)
        self._bundle_id = bundle_id
        self._attr_unique_id = f"{entry.entry_id}_quit_{bundle_id}"
        self._attr_translation_placeholders = {"app_name": app_name}
        self._attr_device_info = _device_info(entry)

    async def async_press(self) -> None:
        try:
            await self.coordinator.async_shutdown_apps([self._bundle_id])
        except ConcurrentOperationError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="concurrent_operation",
            ) from err
        except UncertainStateError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="uncertain_state",
            ) from err
        except MacControlError as err:
            raise HomeAssistantError(str(err)) from err
