"""Repairs flow for OpenMediaVault."""

from __future__ import annotations

import json
import re
from typing import Any

from homeassistant.components.repairs import ConfirmRepairFlow, RepairsFlow
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResult
from homeassistant.exceptions import HomeAssistantError


def _format_omv_error_detail(raw_body: str, max_len: int = 350) -> str:
    """Extract and sanitize the OMV RPC error message for display in Repairs."""
    if not raw_body or not raw_body.strip():
        return ""
    msg = raw_body.strip()
    try:
        data = json.loads(raw_body)
        if (
            isinstance(data, dict)
            and isinstance(data.get("error"), dict)
            and data["error"].get("message")
        ):
            msg = str(data["error"]["message"])
    except ValueError:
        pass
    msg = re.sub(r"export\s+[A-Z_]+=[^;]*;\s*", "", msg)
    msg = re.sub(r"[ \t]+", " ", msg).strip()
    if not msg:
        return ""
    if len(msg) > max_len:
        msg = msg[: max_len - 3].rstrip() + "..."
    return f"\n\n```\n{msg}\n```"


class OMVConfigDirtyRepairFlow(RepairsFlow):
    """Handler for applying pending OpenMediaVault configuration changes."""

    def __init__(self, entry_id: str, name: str) -> None:
        """Initialize the repair flow."""
        self._entry_id = entry_id
        self._name = name

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Start the confirmation step."""
        return await self.async_step_confirm()

    async def async_step_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Confirm and apply pending configuration changes on OpenMediaVault."""
        entry = self.hass.config_entries.async_get_entry(self._entry_id)
        controller = getattr(entry, "runtime_data", None) if entry is not None else None
        if controller is None:
            return self.async_abort(reason="not_found")

        errors: dict[str, str] = {}
        error_detail = ""
        if user_input is not None:
            try:
                await controller.async_apply_config_changes()
            except HomeAssistantError as err:
                if getattr(err, "translation_key", None) == "command_failed":
                    errors["base"] = "apply_command_failed"
                    raw_err = str(
                        getattr(getattr(controller, "api", None), "last_error_body", "")
                        or ""
                    )
                    error_detail = _format_omv_error_detail(raw_err)
                else:
                    errors["base"] = "apply_failed"
            else:
                await controller.async_request_refresh()
                return self.async_create_entry(title="", data={})

        return self.async_show_form(
            step_id="confirm",
            description_placeholders={"name": self._name, "error_detail": error_detail},
            errors=errors,
        )


class OMVRebootRequiredRepairFlow(RepairsFlow):
    """Handler for rebooting OpenMediaVault when a system reboot is required."""

    def __init__(self, entry_id: str, name: str) -> None:
        """Initialize the repair flow."""
        self._entry_id = entry_id
        self._name = name

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Start the confirmation step."""
        return await self.async_step_confirm()

    async def async_step_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Confirm and reboot OpenMediaVault."""
        entry = self.hass.config_entries.async_get_entry(self._entry_id)
        controller = getattr(entry, "runtime_data", None) if entry is not None else None
        if controller is None:
            return self.async_abort(reason="not_found")

        errors: dict[str, str] = {}
        if user_input is not None:
            if not controller.connected():
                errors["base"] = "reboot_failed"
            else:
                await controller.api.async_query("System", "reboot", {"delay": 0})
                return self.async_create_entry(title="", data={})

        return self.async_show_form(
            step_id="confirm",
            description_placeholders={"name": self._name},
            errors=errors,
        )


async def async_create_fix_flow(
    hass: HomeAssistant,
    issue_id: str,
    data: dict[str, str | int | float | None] | None,
) -> RepairsFlow:
    """Create a repair flow for fixable OpenMediaVault issues."""
    if issue_id.endswith("_config_dirty"):
        entry_id = str((data or {}).get("entry_id") or issue_id.removesuffix("_config_dirty"))
        name = str((data or {}).get("name") or "OpenMediaVault")
        return OMVConfigDirtyRepairFlow(entry_id, name)
    if issue_id.endswith("_reboot_required"):
        entry_id = str((data or {}).get("entry_id") or issue_id.removesuffix("_reboot_required"))
        name = str((data or {}).get("name") or "OpenMediaVault")
        return OMVRebootRequiredRepairFlow(entry_id, name)
    return ConfirmRepairFlow()
