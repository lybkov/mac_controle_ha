from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant import data_entry_flow
from homeassistant.components.repairs import RepairsFlow
from homeassistant.core import HomeAssistant

from .const import DOMAIN
from .exceptions import ConcurrentOperationError


class MacControlRepairFlow(RepairsFlow):
    """Repairs flow for manual confirmation of uncertain Mac Control state."""

    def __init__(self, entry_id: str) -> None:
        self._entry_id = entry_id

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> data_entry_flow.FlowResult:
        return await self.async_step_confirm()

    async def async_step_confirm(self, user_input: dict[str, Any] | None = None) -> data_entry_flow.FlowResult:
        errors: dict[str, str] = {}
        coordinator = self.hass.data.get(DOMAIN, {}).get(self._entry_id)
        if coordinator is None:
            return self.async_abort(reason="unknown")

        if user_input is not None:
            if not user_input.get("confirm"):
                errors["base"] = "confirmation_required"
            else:
                try:
                    ok, _ = await coordinator.async_recover_control(manual_confirmed=True)
                except ConcurrentOperationError:
                    ok = False
                if ok:
                    return self.async_create_entry(title="", data={})
                errors["base"] = "recovery_failed"

        return self.async_show_form(
            step_id="confirm",
            data_schema=vol.Schema({vol.Required("confirm", default=False): bool}),
            errors=errors,
        )


async def async_create_fix_flow(
    hass: HomeAssistant,
    issue_id: str,
    data: dict[str, str | int | float | None] | None,
) -> RepairsFlow:
    entry_id = str((data or {}).get("entry_id") or "")
    return MacControlRepairFlow(entry_id)
