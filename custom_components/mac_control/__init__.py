from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import (
    CONF_APP_NAMES,
    CONF_APP_QUIT_TIMEOUT,
    CONF_COMMAND_TIMEOUT,
    CONF_CONNECT_TIMEOUT,
    CONF_HOST,
    CONF_HOST_KEY,
    CONF_NAME,
    CONF_PARALLELS_RECHECK_DELAY,
    CONF_PASSWORD,
    CONF_PORT,
    CONF_PRLCTL_PATH,
    CONF_SCAN_INTERVAL,
    CONF_SELECTED_APPS,
    CONF_TOTAL_TIMEOUT,
    CONF_USERNAME,
    CONTROL_READY,
    DEFAULT_APP_QUIT_TIMEOUT,
    DEFAULT_COMMAND_TIMEOUT,
    DEFAULT_CONNECT_TIMEOUT,
    DEFAULT_PARALLELS_RECHECK_DELAY,
    DEFAULT_PORT,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_TOTAL_TIMEOUT,
    DOMAIN,
    MIN_PARALLELS_RECHECK_DELAY,
    PLATFORMS,
)
from .coordinator import MacControlCoordinator
from .discovery import AppDiscovery
from .models import HostControlState
from .operation_manager import OperationManager
from .ssh_client import MacSSHClient
from .state_store import HostStateStore


def _get_host_bundle(hass: HomeAssistant, entry: ConfigEntry) -> tuple[HostControlState, HostStateStore]:
    hosts = hass.data.setdefault(DOMAIN, {}).setdefault("hosts", {})
    stores = hass.data[DOMAIN].setdefault("stores", {})
    host_key = entry.unique_id or entry.entry_id
    if host_key not in hosts:
        hosts[host_key] = HostControlState(host_id=host_key)
    if host_key not in stores:
        stores[host_key] = HostStateStore(hass, host_key)
    return hosts[host_key], stores[host_key]


async def async_migrate_entry(hass: HomeAssistant, config_entry: ConfigEntry) -> bool:
    """Migrate v1 entries to v2 (strict data vs options separation)."""
    if config_entry.version == 1:
        data = dict(config_entry.data)
        options = dict(config_entry.options)
        for key in (CONF_HOST, CONF_PORT, CONF_USERNAME, CONF_PASSWORD, CONF_PRLCTL_PATH):
            if key in options:
                data[key] = options.pop(key)
        for key in (CONF_SELECTED_APPS, CONF_APP_NAMES):
            if key in data:
                val = data.pop(key)
                options.setdefault(key, val)
        if CONF_PARALLELS_RECHECK_DELAY in options:
            options[CONF_PARALLELS_RECHECK_DELAY] = max(
                MIN_PARALLELS_RECHECK_DELAY, int(options[CONF_PARALLELS_RECHECK_DELAY])
            )
        hass.config_entries.async_update_entry(config_entry, data=data, options=options, version=2)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Mac Control from a config entry."""
    hass.data.setdefault(DOMAIN, {})
    data = entry.data
    opts = entry.options

    host = data[CONF_HOST]
    port = int(data.get(CONF_PORT, DEFAULT_PORT))
    username = data[CONF_USERNAME]
    password = data[CONF_PASSWORD]
    prlctl_path = data.get(CONF_PRLCTL_PATH)

    connect_timeout = float(opts.get(CONF_CONNECT_TIMEOUT, DEFAULT_CONNECT_TIMEOUT))
    command_timeout = float(opts.get(CONF_COMMAND_TIMEOUT, DEFAULT_COMMAND_TIMEOUT))
    app_quit_timeout = float(opts.get(CONF_APP_QUIT_TIMEOUT, DEFAULT_APP_QUIT_TIMEOUT))
    total_timeout = float(opts.get(CONF_TOTAL_TIMEOUT, DEFAULT_TOTAL_TIMEOUT))
    recheck_delay = max(
        float(MIN_PARALLELS_RECHECK_DELAY),
        float(opts.get(CONF_PARALLELS_RECHECK_DELAY, DEFAULT_PARALLELS_RECHECK_DELAY)),
    )
    scan_interval = int(opts.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL))
    selected_apps = list(opts.get(CONF_SELECTED_APPS, []))

    host_state, state_store = _get_host_bundle(hass, entry)
    if not host_state.lock.locked():
        await state_store.async_load_into(host_state)

    ssh = MacSSHClient(
        host=host,
        port=port,
        username=username,
        password=password,
        host_key_openssh=data[CONF_HOST_KEY],
        connect_timeout=connect_timeout,
    )
    discovery = AppDiscovery()
    op_manager = OperationManager(
        ssh=ssh,
        prlctl_path=prlctl_path,
        command_timeout=command_timeout,
        app_quit_timeout=app_quit_timeout,
        total_timeout=total_timeout,
        parallels_recheck_delay=recheck_delay,
        host_state=host_state,
        state_store=state_store,
    )
    coordinator = MacControlCoordinator(
        hass=hass,
        entry=entry,
        name=data.get(CONF_NAME, host),
        ssh=ssh,
        discovery=discovery,
        operation_manager=op_manager,
        selected_apps=selected_apps,
        prlctl_path=prlctl_path,
        scan_interval=scan_interval,
        command_timeout=command_timeout,
    )

    try:
        await coordinator.async_config_entry_first_refresh()
        hass.data[DOMAIN][entry.entry_id] = coordinator
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except Exception:
        hass.data[DOMAIN].pop(entry.entry_id, None)
        await ssh.close()
        raise

    entry.async_on_unload(entry.add_update_listener(_async_reload_entry))
    return True


async def _async_reload_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry and close SSH connection only if platforms unloaded cleanly."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if not unload_ok:
        return False
    coordinator: MacControlCoordinator | None = hass.data.get(DOMAIN, {}).pop(entry.entry_id, None)
    if coordinator is not None:
        await coordinator.ssh.close()
    return True


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Preserve persistent protective lock if host is not ready; remove only when ready."""
    hosts = hass.data.get(DOMAIN, {}).get("hosts", {})
    stores = hass.data.get(DOMAIN, {}).get("stores", {})
    host_key = entry.unique_id or entry.entry_id
    host_state: HostControlState | None = hosts.get(host_key)
    store: HostStateStore | None = stores.get(host_key)

    if host_state is not None:
        if host_state.lock.locked() or host_state.control_state != CONTROL_READY:
            return
    else:
        probe = HostControlState(host_id=host_key)
        temp_store = HostStateStore(hass, host_key)
        await temp_store.async_load_into(probe)
        if probe.control_state != CONTROL_READY:
            return
        store = temp_store

    hosts.pop(host_key, None)
    stores.pop(host_key, None)
    if store is not None:
        await store.async_remove()
