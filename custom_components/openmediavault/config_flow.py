"""Config flow to configure OpenMediaVault."""

from __future__ import annotations

from collections.abc import Mapping
import logging
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import (
    CONF_HOST,
    CONF_NAME,
    CONF_PASSWORD,
    CONF_SSL,
    CONF_USERNAME,
    CONF_VERIFY_SSL,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo

from .const import (
    CONF_SCAN_INTERVAL,
    CONF_SELECTED_COMPOSE,
    CONF_SELECTED_DISKS,
    CONF_SELECTED_FILESYSTEMS,
    CONF_SELECTED_K8S,
    CONF_SELECTED_KVM,
    CONF_SMART_DISABLE,
    CONF_STORAGE_SCAN_INTERVAL,
    DEFAULT_DEVICE_NAME,
    DEFAULT_HOST,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_SMART_DISABLE,
    DEFAULT_SSL,
    DEFAULT_SSL_VERIFY,
    DEFAULT_STORAGE_SCAN_INTERVAL,
    DEFAULT_USERNAME,
    DOMAIN,
)
from .omv_api import OpenMediaVaultAPI

_LOGGER = logging.getLogger(__name__)


@callback
def configured_instances(hass: HomeAssistant) -> set[str]:
    """Return a set of configured instance names."""
    return {
        entry.data[CONF_NAME]
        for entry in hass.config_entries.async_entries(DOMAIN)
        if CONF_NAME in entry.data
    }


class OMVConfigFlow(ConfigFlow, domain=DOMAIN):  # type: ignore[call-arg]
    """Handle a config flow for OpenMediaVault."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialize the config flow."""
        self._discovered_host: str = ""
        self._discovered_name: str = DEFAULT_DEVICE_NAME

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OMVOptionsFlowHandler:
        """Get the options flow for this handler."""
        return OMVOptionsFlowHandler()

    async def _async_test_connection(self, user_input: dict[str, Any]) -> str | None:
        """Test connectivity to OpenMediaVault and return error key or None."""
        api = OpenMediaVaultAPI(
            self.hass,
            user_input[CONF_HOST],
            user_input[CONF_USERNAME],
            user_input[CONF_PASSWORD],
            user_input[CONF_SSL],
            user_input[CONF_VERIFY_SSL],
        )
        try:
            connected = await api.async_connect()
            if not connected:
                _LOGGER.error("OpenMediaVault %s connect error", api.error)
                return str(api.error or "cannot_connect")
            return None
        finally:
            await api.async_close()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle a flow initialized by the user."""
        errors: dict[str, str] = {}
        if user_input is not None:
            if user_input[CONF_NAME] in configured_instances(self.hass):
                errors["base"] = "name_exists"
            else:
                await self.async_set_unique_id(user_input[CONF_HOST].strip().lower())
                self._abort_if_unique_id_configured()

                if error := await self._async_test_connection(user_input):
                    errors[CONF_HOST] = error

            if not errors:
                return self.async_create_entry(
                    title=user_input[CONF_NAME], data=user_input
                )

            return self._show_config_form(user_input=user_input, errors=errors)

        return self._show_config_form(
            user_input={
                CONF_NAME: DEFAULT_DEVICE_NAME,
                CONF_HOST: DEFAULT_HOST,
                CONF_USERNAME: DEFAULT_USERNAME,
                CONF_PASSWORD: "",
                CONF_SSL: DEFAULT_SSL,
                CONF_VERIFY_SSL: DEFAULT_SSL_VERIFY,
            },
            errors=errors,
        )

    async def async_step_zeroconf(
        self, discovery_info: ZeroconfServiceInfo
    ) -> ConfigFlowResult:
        """Handle Zeroconf mDNS discovery of an OpenMediaVault server."""
        host = discovery_info.host
        port = discovery_info.port
        full_host = f"{host}:{port}" if port and port not in (80, 443) else host
        await self.async_set_unique_id(full_host.strip().lower())
        self._abort_if_unique_id_configured()

        self._discovered_host = full_host
        self._discovered_name = (
            discovery_info.hostname.removesuffix(".local.").strip()
            or DEFAULT_DEVICE_NAME
        )
        self.context["title_placeholders"] = {
            "name": self._discovered_name,
            "host": full_host,
        }
        return await self.async_step_zeroconf_confirm()

    async def async_step_zeroconf_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm Zeroconf discovery and prompt for credentials."""
        errors: dict[str, str] = {}
        if user_input is not None:
            data = {
                CONF_NAME: user_input[CONF_NAME],
                CONF_HOST: self._discovered_host,
                CONF_USERNAME: user_input[CONF_USERNAME],
                CONF_PASSWORD: user_input[CONF_PASSWORD],
                CONF_SSL: user_input[CONF_SSL],
                CONF_VERIFY_SSL: user_input[CONF_VERIFY_SSL],
            }
            if error := await self._async_test_connection(data):
                errors["base"] = error
            else:
                return self.async_create_entry(title=data[CONF_NAME], data=data)

        return self.async_show_form(
            step_id="zeroconf_confirm",
            description_placeholders={"host": self._discovered_host},
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_NAME, default=self._discovered_name): str,
                    vol.Required(CONF_USERNAME, default=DEFAULT_USERNAME): str,
                    vol.Required(CONF_PASSWORD, default=""): TextSelector(
                        TextSelectorConfig(type=TextSelectorType.PASSWORD)
                    ),
                    vol.Optional(CONF_SSL, default=DEFAULT_SSL): bool,
                    vol.Optional(
                        CONF_VERIFY_SSL, default=DEFAULT_SSL_VERIFY
                    ): bool,
                }
            ),
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle reconfiguration of an existing entry."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}

        if user_input is not None:
            new_name = user_input.get(CONF_NAME)
            data_updates = {k: v for k, v in user_input.items() if k != CONF_NAME}
            merged = {**entry.data, **data_updates}
            if error := await self._async_test_connection(merged):
                errors[CONF_HOST] = error
            else:
                if new_name and new_name != entry.title:
                    self.hass.config_entries.async_update_entry(entry, title=new_name)
                return self.async_update_reload_and_abort(
                    entry,
                    data_updates=data_updates,
                )

        defaults = user_input or entry.data
        current_name = (
            (user_input or {}).get(CONF_NAME)
            or entry.title
            or entry.data.get(CONF_NAME, DEFAULT_DEVICE_NAME)
        )
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_NAME, default=current_name): str,
                    vol.Required(CONF_HOST, default=defaults.get(CONF_HOST, "")): str,
                    vol.Required(
                        CONF_USERNAME,
                        default=defaults.get(CONF_USERNAME, DEFAULT_USERNAME),
                    ): str,
                    vol.Required(CONF_PASSWORD, default=""): TextSelector(
                        TextSelectorConfig(type=TextSelectorType.PASSWORD)
                    ),
                    vol.Optional(
                        CONF_SSL, default=defaults.get(CONF_SSL, DEFAULT_SSL)
                    ): bool,
                    vol.Optional(
                        CONF_VERIFY_SSL,
                        default=defaults.get(CONF_VERIFY_SSL, DEFAULT_SSL_VERIFY),
                    ): bool,
                }
            ),
            errors=errors,
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Handle reauthentication when credentials become invalid."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm reauthentication credentials."""
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}

        if user_input is not None:
            merged = {**entry.data, **user_input}
            if error := await self._async_test_connection(merged):
                errors["base"] = error
            else:
                return self.async_update_reload_and_abort(
                    entry,
                    data_updates=user_input,
                )

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_USERNAME,
                        default=entry.data.get(CONF_USERNAME, DEFAULT_USERNAME),
                    ): str,
                    vol.Required(CONF_PASSWORD, default=""): TextSelector(
                        TextSelectorConfig(type=TextSelectorType.PASSWORD)
                    ),
                }
            ),
            errors=errors,
        )

    def _show_config_form(
        self, user_input: dict[str, Any], errors: dict[str, str] | None = None
    ) -> ConfigFlowResult:
        """Show the initial configuration form."""
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_NAME, default=user_input[CONF_NAME]): str,
                    vol.Required(CONF_HOST, default=user_input[CONF_HOST]): str,
                    vol.Required(CONF_USERNAME, default=user_input[CONF_USERNAME]): str,
                    vol.Required(
                        CONF_PASSWORD, default=user_input[CONF_PASSWORD]
                    ): TextSelector(
                        TextSelectorConfig(type=TextSelectorType.PASSWORD)
                    ),
                    vol.Optional(CONF_SSL, default=user_input[CONF_SSL]): bool,
                    vol.Optional(
                        CONF_VERIFY_SSL, default=user_input[CONF_VERIFY_SSL]
                    ): bool,
                }
            ),
            errors=errors,
        )


class OMVOptionsFlowHandler(OptionsFlow):
    """Handle options for OpenMediaVault."""

    def _resource_options(
        self,
        inventory: dict[str, Any],
        saved: list[str],
        label_fn: Any,
    ) -> list[SelectOptionDict]:
        """Build sorted SelectOptionDict entries from live inventory + saved IDs."""
        opts: dict[str, str] = {}
        for uid, item in inventory.items():
            if isinstance(item, dict):
                opts[str(uid)] = str(label_fn(uid, item))
        for uid in saved:
            if uid not in opts:
                opts[uid] = uid
        return [
            SelectOptionDict(value=val, label=lbl)
            for val, lbl in sorted(opts.items(), key=lambda kv: kv[1].lower())
        ]

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage the options."""
        return await self.async_step_basic_options(user_input)

    async def async_step_basic_options(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage the basic options and optional resource filters."""
        if user_input is not None:
            options = dict(self.config_entry.options)
            options[CONF_SCAN_INTERVAL] = int(user_input[CONF_SCAN_INTERVAL])
            options[CONF_STORAGE_SCAN_INTERVAL] = int(
                user_input.get(
                    CONF_STORAGE_SCAN_INTERVAL, DEFAULT_STORAGE_SCAN_INTERVAL
                )
            )
            options[CONF_SMART_DISABLE] = bool(user_input[CONF_SMART_DISABLE])
            for sel_key in (
                CONF_SELECTED_DISKS,
                CONF_SELECTED_FILESYSTEMS,
                CONF_SELECTED_COMPOSE,
                CONF_SELECTED_K8S,
                CONF_SELECTED_KVM,
            ):
                if sel_key in user_input:
                    options[sel_key] = list(user_input[sel_key])
            return self.async_create_entry(title="", data=options)

        ctrl = getattr(self.config_entry, "runtime_data", None)
        full_inv: dict[str, dict[str, Any]] = (
            getattr(ctrl, "full_inventory", None) or {}
        )

        schema: dict[Any, Any] = {
            vol.Optional(
                CONF_SCAN_INTERVAL,
                default=self.config_entry.options.get(
                    CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL
                ),
            ): NumberSelector(
                NumberSelectorConfig(
                    min=10,
                    max=3600,
                    step=1,
                    mode=NumberSelectorMode.BOX,
                    unit_of_measurement="s",
                )
            ),
            vol.Optional(
                CONF_STORAGE_SCAN_INTERVAL,
                default=self.config_entry.options.get(
                    CONF_STORAGE_SCAN_INTERVAL, DEFAULT_STORAGE_SCAN_INTERVAL
                ),
            ): NumberSelector(
                NumberSelectorConfig(
                    min=0,
                    max=86400,
                    step=1,
                    mode=NumberSelectorMode.BOX,
                    unit_of_measurement="s",
                )
            ),
            vol.Optional(
                CONF_SMART_DISABLE,
                default=self.config_entry.options.get(
                    CONF_SMART_DISABLE, DEFAULT_SMART_DISABLE
                ),
            ): bool,
        }

        selector_specs: tuple[tuple[str, str, Any], ...] = (
            (
                CONF_SELECTED_DISKS,
                "disk",
                lambda uid, d: (
                    f"{d.get('devicename', uid)} ({d['model']})"
                    if d.get("model") and d.get("model") != "unknown"
                    else str(d.get("devicename", uid))
                ),
            ),
            (
                CONF_SELECTED_FILESYSTEMS,
                "fs",
                lambda uid, f: (
                    f"{f.get('devicename', uid)} ({f['label']})"
                    if f.get("label") and f.get("label") != "unknown"
                    else str(f.get("devicename", uid))
                ),
            ),
            (
                CONF_SELECTED_COMPOSE,
                "compose",
                lambda uid, c: str(c.get("name", uid)),
            ),
            (
                CONF_SELECTED_K8S,
                "k8s",
                lambda uid, w: f"{w.get('namespace', '')}/{w.get('name', uid)} ({w.get('kind', '')})",
            ),
            (
                CONF_SELECTED_KVM,
                "kvm",
                lambda uid, v: str(v.get("vmname", uid)),
            ),
        )
        for opt_key, inv_key, label_fn in selector_specs:
            saved = list(self.config_entry.options.get(opt_key, []))
            inv = full_inv.get(inv_key, {})
            if inv or saved:
                opts = self._resource_options(inv, saved, label_fn)
                schema[vol.Optional(opt_key, default=saved)] = SelectSelector(
                    SelectSelectorConfig(
                        options=opts,
                        multiple=True,
                        mode=SelectSelectorMode.DROPDOWN,
                    )
                )

        return self.async_show_form(
            step_id="basic_options",
            last_step=True,
            data_schema=vol.Schema(schema),
        )
