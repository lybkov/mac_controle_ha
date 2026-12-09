from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.data_entry_flow import FlowResult
from homeassistant.helpers import selector

from .const import (
    CONF_APP_NAMES,
    CONF_APP_QUIT_TIMEOUT,
    CONF_COMMAND_TIMEOUT,
    CONF_CONNECT_TIMEOUT,
    CONF_HOST,
    CONF_HOST_KEY,
    CONF_HOST_KEY_FINGERPRINT,
    CONF_NAME,
    CONF_PARALLELS_RECHECK_DELAY,
    CONF_PASSWORD,
    CONF_PORT,
    CONF_PRLCTL_PATH,
    CONF_SCAN_INTERVAL,
    CONF_SELECTED_APPS,
    CONF_TOTAL_TIMEOUT,
    CONF_USERNAME,
    DEFAULT_APP_QUIT_TIMEOUT,
    DEFAULT_COMMAND_TIMEOUT,
    DEFAULT_CONNECT_TIMEOUT,
    DEFAULT_PARALLELS_RECHECK_DELAY,
    DEFAULT_PORT,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_TOTAL_TIMEOUT,
    DOMAIN,
    MIN_PARALLELS_RECHECK_DELAY,
)
from .discovery import AppDiscovery
from .exceptions import SSHAuthError, SSHHostKeyError, SSHNetworkError, SSHTimeoutError, ValidationError
from .models import AppInfo
from .ssh_client import MacSSHClient

PASSWORD_SELECTOR = selector.TextSelector(
    selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
)


def _tag_labels(language: str) -> dict[str, str]:
    if language.lower().startswith("ru"):
        return {
            "running": "запущено",
            "stopped": "закрыто",
            "parallels": "сохранение VM",
            "close_last": "закрывать последним",
            "unavailable": "недоступно",
        }
    return {
        "running": "running",
        "stopped": "stopped",
        "parallels": "VM Suspend",
        "close_last": "close last",
        "unavailable": "unavailable",
    }


def _app_select_options(
    discovered: dict[str, AppInfo],
    previous_selected: list[str],
    saved_names: dict[str, str],
    language: str = "en",
) -> list[selector.SelectOptionDict]:
    labels = _tag_labels(language)
    options: list[selector.SelectOptionDict] = []
    seen: set[str] = set()
    for app in sorted(discovered.values(), key=lambda a: (not a.running, a.name.casefold())):
        seen.add(app.bundle_id)
        tags: list[str] = [labels["running"] if app.running else labels["stopped"]]
        if app.handler == "parallels":
            tags.append(labels["parallels"])
        if app.close_last:
            tags.append(labels["close_last"])
        options.append(
            selector.SelectOptionDict(
                value=app.bundle_id,
                label=f"{app.name} ({', '.join(tags)})",
            )
        )
    for bid in previous_selected:
        if bid not in seen:
            label_name = saved_names.get(bid, bid)
            options.append(
                selector.SelectOptionDict(value=bid, label=f"{label_name} ({labels['unavailable']})")
            )
    return options


class MacControlConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Mac Control."""

    VERSION = 2

    def __init__(self) -> None:
        self._pending_data: dict[str, Any] = {}
        self._discovered_apps: dict[str, AppInfo] = {}
        self._reauth_entry: config_entries.ConfigEntry | None = None

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: config_entries.ConfigEntry) -> config_entries.OptionsFlow:
        return MacControlOptionsFlow(config_entry)

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            host = user_input[CONF_HOST].strip()
            port = int(user_input.get(CONF_PORT, DEFAULT_PORT))
            try:
                host_key, fingerprint = await MacSSHClient.fetch_host_key(host, port, timeout=DEFAULT_CONNECT_TIMEOUT)
                await self.async_set_unique_id(fingerprint)
                self._abort_if_unique_id_configured()
                self._pending_data = {
                    CONF_NAME: user_input[CONF_NAME].strip(),
                    CONF_HOST: host,
                    CONF_PORT: port,
                    CONF_USERNAME: user_input[CONF_USERNAME].strip(),
                    CONF_PASSWORD: user_input[CONF_PASSWORD],
                    CONF_HOST_KEY: host_key,
                    CONF_HOST_KEY_FINGERPRINT: fingerprint,
                }
                return await self.async_step_confirm_host_key()
            except ValidationError:
                errors["base"] = "invalid_host"
            except SSHTimeoutError:
                errors["base"] = "timeout"
            except SSHHostKeyError:
                errors["base"] = "host_key_failed"
            except SSHNetworkError:
                errors["base"] = "cannot_connect"

        schema = vol.Schema(
            {
                vol.Required(CONF_NAME, default="MacBook Pro"): str,
                vol.Required(CONF_HOST): str,
                vol.Required(CONF_PORT, default=DEFAULT_PORT): vol.All(int, vol.Range(min=1, max=65535)),
                vol.Required(CONF_USERNAME): str,
                vol.Required(CONF_PASSWORD): PASSWORD_SELECTOR,
            }
        )
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    async def async_step_confirm_host_key(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            ssh = MacSSHClient(
                host=self._pending_data[CONF_HOST],
                port=self._pending_data[CONF_PORT],
                username=self._pending_data[CONF_USERNAME],
                password=self._pending_data[CONF_PASSWORD],
                host_key_openssh=self._pending_data[CONF_HOST_KEY],
                connect_timeout=DEFAULT_CONNECT_TIMEOUT,
            )
            try:
                caps = await ssh.check_capabilities(timeout=DEFAULT_COMMAND_TIMEOUT)
                self._pending_data[CONF_PRLCTL_PATH] = caps.prlctl_path
                self._discovered_apps = await AppDiscovery().discover_apps(ssh, timeout=DEFAULT_COMMAND_TIMEOUT)
                return await self.async_step_select_apps()
            except SSHAuthError:
                errors["base"] = "invalid_auth"
            except SSHHostKeyError:
                errors["base"] = "host_key_failed"
            except SSHTimeoutError:
                errors["base"] = "timeout"
            except SSHNetworkError:
                errors["base"] = "cannot_connect"
            except Exception:
                errors["base"] = "unknown"
            finally:
                await ssh.close()

        return self.async_show_form(
            step_id="confirm_host_key",
            data_schema=vol.Schema({}),
            description_placeholders={
                "host": self._pending_data[CONF_HOST],
                "fingerprint": self._pending_data[CONF_HOST_KEY_FINGERPRINT],
            },
            errors=errors,
        )

    async def async_step_select_apps(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        if user_input is not None:
            selected = list(user_input.get(CONF_SELECTED_APPS, []))
            app_names = {
                bid: self._discovered_apps[bid].name
                for bid in selected
                if bid in self._discovered_apps
            }
            return self.async_create_entry(
                title=self._pending_data[CONF_NAME],
                data=dict(self._pending_data),
                options={
                    CONF_SELECTED_APPS: selected,
                    CONF_APP_NAMES: app_names,
                },
            )

        lang = getattr(self.hass.config, "language", "en")
        options = _app_select_options(self._discovered_apps, [], {}, language=lang)
        schema = vol.Schema(
            {
                vol.Optional(CONF_SELECTED_APPS, default=[]): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=options,
                        multiple=True,
                        mode=selector.SelectSelectorMode.LIST,
                    )
                )
            }
        )
        return self.async_show_form(step_id="select_apps", data_schema=schema)

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> FlowResult:
        self._reauth_entry = self.hass.config_entries.async_get_entry(self.context["entry_id"])
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        errors: dict[str, str] = {}
        entry = self._reauth_entry
        if entry is None:
            return self.async_abort(reason="unknown")

        if user_input is not None:
            username = user_input[CONF_USERNAME].strip()
            password = user_input[CONF_PASSWORD]
            host = entry.data[CONF_HOST]
            port = int(entry.data.get(CONF_PORT, DEFAULT_PORT))
            ssh = MacSSHClient(
                host=host,
                port=port,
                username=username,
                password=password,
                host_key_openssh=entry.data[CONF_HOST_KEY],
                connect_timeout=DEFAULT_CONNECT_TIMEOUT,
            )
            try:
                await ssh.check_capabilities(timeout=DEFAULT_COMMAND_TIMEOUT)
                new_data = {**entry.data, CONF_USERNAME: username, CONF_PASSWORD: password}
                self.hass.config_entries.async_update_entry(entry, data=new_data)
                await self.hass.config_entries.async_reload(entry.entry_id)
                return self.async_abort(reason="reauth_successful")
            except SSHAuthError:
                errors["base"] = "invalid_auth"
            except SSHHostKeyError:
                errors["base"] = "host_key_failed"
            except SSHTimeoutError:
                errors["base"] = "timeout"
            except SSHNetworkError:
                errors["base"] = "cannot_connect"
            except Exception:
                errors["base"] = "unknown"
            finally:
                await ssh.close()

        schema = vol.Schema(
            {
                vol.Required(CONF_USERNAME, default=entry.data[CONF_USERNAME]): str,
                vol.Required(CONF_PASSWORD): PASSWORD_SELECTOR,
            }
        )
        return self.async_show_form(step_id="reauth_confirm", data_schema=schema, errors=errors)


class MacControlOptionsFlow(config_entries.OptionsFlow):
    """Handle options flow for Mac Control."""

    def __init__(self, config_entry: config_entries.ConfigEntry) -> None:
        self._entry = config_entry
        self._discovered_apps: dict[str, AppInfo] = {}
        self._pending_opts: dict[str, Any] = {}

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        errors: dict[str, str] = {}
        data = self._entry.data
        opts = self._entry.options

        if user_input is not None:
            host = user_input[CONF_HOST].strip()
            port = int(user_input[CONF_PORT])
            username = user_input[CONF_USERNAME].strip()
            raw_pw = user_input.get(CONF_PASSWORD, "")
            password = raw_pw if raw_pw else data[CONF_PASSWORD]
            connect_timeout = float(user_input[CONF_CONNECT_TIMEOUT])
            command_timeout = float(user_input[CONF_COMMAND_TIMEOUT])

            try:
                host_key, _ = await MacSSHClient.fetch_host_key(host, port, timeout=connect_timeout)
                if host_key != data[CONF_HOST_KEY]:
                    raise SSHHostKeyError("SSH host key does not match trusted key")
                ssh = MacSSHClient(
                    host=host,
                    port=port,
                    username=username,
                    password=password,
                    host_key_openssh=data[CONF_HOST_KEY],
                    connect_timeout=connect_timeout,
                )
                try:
                    caps = await ssh.check_capabilities(timeout=command_timeout)
                    self._discovered_apps = await AppDiscovery().discover_apps(ssh, timeout=command_timeout)
                finally:
                    await ssh.close()
                self._pending_opts = {
                    "new_data": {
                        **data,
                        CONF_HOST: host,
                        CONF_PORT: port,
                        CONF_USERNAME: username,
                        CONF_PASSWORD: password,
                        CONF_PRLCTL_PATH: caps.prlctl_path,
                    },
                    "options": {
                        CONF_SCAN_INTERVAL: int(user_input[CONF_SCAN_INTERVAL]),
                        CONF_CONNECT_TIMEOUT: int(user_input[CONF_CONNECT_TIMEOUT]),
                        CONF_COMMAND_TIMEOUT: int(user_input[CONF_COMMAND_TIMEOUT]),
                        CONF_APP_QUIT_TIMEOUT: int(user_input[CONF_APP_QUIT_TIMEOUT]),
                        CONF_TOTAL_TIMEOUT: int(user_input[CONF_TOTAL_TIMEOUT]),
                        CONF_PARALLELS_RECHECK_DELAY: max(
                            MIN_PARALLELS_RECHECK_DELAY,
                            int(user_input[CONF_PARALLELS_RECHECK_DELAY]),
                        ),
                    },
                }
                return await self.async_step_select_apps()
            except ValidationError:
                errors["base"] = "invalid_host"
            except SSHAuthError:
                errors["base"] = "invalid_auth"
            except SSHHostKeyError:
                errors["base"] = "host_key_failed"
            except SSHTimeoutError:
                errors["base"] = "timeout"
            except SSHNetworkError:
                errors["base"] = "cannot_connect"
            except Exception:
                errors["base"] = "unknown"

        schema = vol.Schema(
            {
                vol.Required(CONF_HOST, default=data[CONF_HOST]): str,
                vol.Required(CONF_PORT, default=data.get(CONF_PORT, DEFAULT_PORT)): vol.All(int, vol.Range(min=1, max=65535)),
                vol.Required(CONF_USERNAME, default=data[CONF_USERNAME]): str,
                vol.Optional(CONF_PASSWORD): PASSWORD_SELECTOR,
                vol.Required(CONF_SCAN_INTERVAL, default=opts.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)): vol.All(int, vol.Range(min=10, max=3600)),
                vol.Required(CONF_CONNECT_TIMEOUT, default=opts.get(CONF_CONNECT_TIMEOUT, DEFAULT_CONNECT_TIMEOUT)): vol.All(int, vol.Range(min=3, max=60)),
                vol.Required(CONF_COMMAND_TIMEOUT, default=opts.get(CONF_COMMAND_TIMEOUT, DEFAULT_COMMAND_TIMEOUT)): vol.All(int, vol.Range(min=5, max=120)),
                vol.Required(CONF_APP_QUIT_TIMEOUT, default=opts.get(CONF_APP_QUIT_TIMEOUT, DEFAULT_APP_QUIT_TIMEOUT)): vol.All(int, vol.Range(min=5, max=120)),
                vol.Required(CONF_TOTAL_TIMEOUT, default=opts.get(CONF_TOTAL_TIMEOUT, DEFAULT_TOTAL_TIMEOUT)): vol.All(int, vol.Range(min=30, max=1800)),
                vol.Required(
                    CONF_PARALLELS_RECHECK_DELAY,
                    default=max(MIN_PARALLELS_RECHECK_DELAY, int(opts.get(CONF_PARALLELS_RECHECK_DELAY, DEFAULT_PARALLELS_RECHECK_DELAY))),
                ): vol.All(int, vol.Range(min=MIN_PARALLELS_RECHECK_DELAY, max=60)),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema, errors=errors)

    async def async_step_select_apps(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        prev_selected = list(self._entry.options.get(CONF_SELECTED_APPS, self._entry.data.get(CONF_SELECTED_APPS, [])))
        saved_names = dict(self._entry.options.get(CONF_APP_NAMES, self._entry.data.get(CONF_APP_NAMES, {})))

        if user_input is not None:
            selected = list(user_input.get(CONF_SELECTED_APPS, []))
            new_names = {
                bid: (self._discovered_apps[bid].name if bid in self._discovered_apps else saved_names.get(bid, bid))
                for bid in selected
            }
            self.hass.config_entries.async_update_entry(self._entry, data=self._pending_opts["new_data"])
            return self.async_create_entry(
                title="",
                data={
                    **self._pending_opts["options"],
                    CONF_SELECTED_APPS: selected,
                    CONF_APP_NAMES: new_names,
                },
            )

        lang = getattr(self.hass.config, "language", "en")
        options = _app_select_options(self._discovered_apps, prev_selected, saved_names, language=lang)
        schema = vol.Schema(
            {
                vol.Optional(CONF_SELECTED_APPS, default=prev_selected): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=options,
                        multiple=True,
                        mode=selector.SelectSelectorMode.LIST,
                    )
                )
            }
        )
        return self.async_show_form(step_id="select_apps", data_schema=schema)
