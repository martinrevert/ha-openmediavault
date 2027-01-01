"""Test fixtures and lightweight Home Assistant stubs for fast unit tests."""

from __future__ import annotations

from dataclasses import dataclass
from enum import IntFlag, StrEnum
import sys
import types
from typing import Any, Generic, TypeVar
from unittest.mock import MagicMock

_T = TypeVar("_T")


def _install_ha_stubs() -> None:
    """Install minimal homeassistant module stubs if HA is not installed."""
    if "homeassistant" in sys.modules:
        return

    def _mod(name: str) -> types.ModuleType:
        module = types.ModuleType(name)
        sys.modules[name] = module
        return module

    ha = _mod("homeassistant")
    ha_const = _mod("homeassistant.const")
    ha_core = _mod("homeassistant.core")
    ha_cfg = _mod("homeassistant.config_entries")
    ha_exc = _mod("homeassistant.exceptions")
    ha_comp = _mod("homeassistant.components")
    ha_diag = _mod("homeassistant.components.diagnostics")
    ha_sensor = _mod("homeassistant.components.sensor")
    ha_bin = _mod("homeassistant.components.binary_sensor")
    ha_btn = _mod("homeassistant.components.button")
    ha_sw = _mod("homeassistant.components.switch")
    ha_upd = _mod("homeassistant.components.update")
    ha_repairs = _mod("homeassistant.components.repairs")
    ha_def = _mod("homeassistant.data_entry_flow")
    ha_helpers = _mod("homeassistant.helpers")
    ha_aiohttp = _mod("homeassistant.helpers.aiohttp_client")
    ha_disp = _mod("homeassistant.helpers.dispatcher")
    ha_event = _mod("homeassistant.helpers.event")
    ha_dev = _mod("homeassistant.helpers.device_registry")
    ha_ep = _mod("homeassistant.helpers.entity_platform")
    ha_sel = _mod("homeassistant.helpers.selector")
    ha_typ = _mod("homeassistant.helpers.typing")
    ha_uc = _mod("homeassistant.helpers.update_coordinator")
    ha_storage = _mod("homeassistant.helpers.storage")
    ha_ir = _mod("homeassistant.helpers.issue_registry")
    ha_si = _mod("homeassistant.helpers.service_info")
    ha_zc = _mod("homeassistant.helpers.service_info.zeroconf")

    # homeassistant.const
    class Platform(StrEnum):
        SENSOR = "sensor"
        BINARY_SENSOR = "binary_sensor"
        BUTTON = "button"
        SWITCH = "switch"
        UPDATE = "update"

    class EntityCategory(StrEnum):
        CONFIG = "config"
        DIAGNOSTIC = "diagnostic"

    class UnitOfTemperature(StrEnum):
        CELSIUS = "°C"

    class UnitOfDataRate(StrEnum):
        BITS_PER_SECOND = "bit/s"
        KILOBYTES_PER_SECOND = "kB/s"

    class UnitOfInformation(StrEnum):
        GIGABYTES = "GB"
        MEBIBYTES = "MiB"

    ha_const.Platform = Platform
    ha_const.EntityCategory = EntityCategory
    ha_const.UnitOfTemperature = UnitOfTemperature
    ha_const.UnitOfDataRate = UnitOfDataRate
    ha_const.UnitOfInformation = UnitOfInformation
    ha_const.PERCENTAGE = "%"
    ha_const.ATTR_ATTRIBUTION = "attribution"
    ha_const.EVENT_HOMEASSISTANT_CLOSE = "homeassistant_close"
    ha_const.CONF_HOST = "host"
    ha_const.CONF_NAME = "name"
    ha_const.CONF_PASSWORD = "password"
    ha_const.CONF_SSL = "ssl"
    ha_const.CONF_USERNAME = "username"
    ha_const.CONF_VERIFY_SSL = "verify_ssl"

    # homeassistant.core
    class HomeAssistant:
        pass

    def callback(func):
        return func

    ha_core.HomeAssistant = HomeAssistant
    ha_core.Event = Any
    ha_core.callback = callback

    # homeassistant.exceptions
    class HomeAssistantError(Exception):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args)
            self.translation_domain = kwargs.get("translation_domain")
            self.translation_key = kwargs.get("translation_key")
            self.translation_placeholders = kwargs.get("translation_placeholders")

    class ConfigEntryNotReady(HomeAssistantError):
        pass

    class ConfigEntryAuthFailed(HomeAssistantError):
        pass

    ha_exc.HomeAssistantError = HomeAssistantError
    ha_exc.ConfigEntryNotReady = ConfigEntryNotReady
    ha_exc.ConfigEntryAuthFailed = ConfigEntryAuthFailed

    # homeassistant.config_entries
    class ConfigEntry(Generic[_T]):
        def __init__(
            self,
            entry_id: str = "test_entry",
            data: dict[str, Any] | None = None,
            options: dict[str, Any] | None = None,
            title: str = "OMV",
        ) -> None:
            self.entry_id = entry_id
            self.data = data or {}
            self.options = options or {}
            self.title = title
            self.runtime_data: Any = None
            self._on_unload: list[Any] = []

        def async_on_unload(self, func: Any) -> None:
            self._on_unload.append(func)

        def add_update_listener(self, func: Any) -> Any:
            return func

    class ConfigFlow:
        def __init_subclass__(cls, **kwargs: Any) -> None:
            super().__init_subclass__()

    class OptionsFlow:
        @property
        def config_entry(self) -> ConfigEntry:
            return self._config_entry

    ha_cfg.ConfigEntry = ConfigEntry
    ha_cfg.ConfigFlow = ConfigFlow
    ha_cfg.ConfigFlowResult = dict
    ha_cfg.OptionsFlow = OptionsFlow

    # homeassistant.components.diagnostics
    def async_redact_data(data: Any, to_redact: set[str]) -> Any:
        if isinstance(data, dict):
            return {
                k: ("**REDACTED**" if k in to_redact else async_redact_data(v, to_redact))
                for k, v in data.items()
            }
        if isinstance(data, list):
            return [async_redact_data(item, to_redact) for item in data]
        return data

    ha_diag.async_redact_data = async_redact_data

    # homeassistant.components.sensor
    class SensorDeviceClass(StrEnum):
        ENUM = "enum"
        TIMESTAMP = "timestamp"
        TEMPERATURE = "temperature"
        DATA_RATE = "data_rate"
        DATA_SIZE = "data_size"

    class SensorStateClass(StrEnum):
        MEASUREMENT = "measurement"

    @dataclass(frozen=True, kw_only=True)
    class SensorEntityDescription:
        key: str = ""
        name: str | None = None
        translation_key: str | None = None
        icon: str | None = None
        native_unit_of_measurement: str | None = None
        suggested_unit_of_measurement: str | None = None
        suggested_display_precision: int | None = None
        device_class: Any = None
        state_class: Any = None
        entity_category: Any = None
        entity_registry_enabled_default: bool = True
        options: list[str] | None = None

    class SensorEntity:
        _attr_extra_state_attributes: dict[str, Any] = {}
        _attr_name: str | None = None

        @property
        def name(self) -> str | None:
            return self._attr_name

        @property
        def extra_state_attributes(self) -> dict[str, Any]:
            return dict(self._attr_extra_state_attributes)

    ha_sensor.SensorDeviceClass = SensorDeviceClass
    ha_sensor.SensorStateClass = SensorStateClass
    ha_sensor.SensorEntityDescription = SensorEntityDescription
    ha_sensor.SensorEntity = SensorEntity

    # homeassistant.components.binary_sensor
    class BinarySensorDeviceClass(StrEnum):
        UPDATE = "update"
        PROBLEM = "problem"
        CONNECTIVITY = "connectivity"

    @dataclass(frozen=True, kw_only=True)
    class BinarySensorEntityDescription:
        key: str = ""
        name: str | None = None
        translation_key: str | None = None
        device_class: Any = None
        entity_category: Any = None
        entity_registry_enabled_default: bool = True

    class BinarySensorEntity:
        _attr_extra_state_attributes: dict[str, Any] = {}
        _attr_name: str | None = None

        @property
        def name(self) -> str | None:
            return self._attr_name

        @property
        def extra_state_attributes(self) -> dict[str, Any]:
            return dict(self._attr_extra_state_attributes)

    ha_bin.BinarySensorDeviceClass = BinarySensorDeviceClass
    ha_bin.BinarySensorEntityDescription = BinarySensorEntityDescription
    ha_bin.BinarySensorEntity = BinarySensorEntity

    # homeassistant.components.button
    class ButtonDeviceClass(StrEnum):
        RESTART = "restart"

    @dataclass(frozen=True, kw_only=True)
    class ButtonEntityDescription:
        key: str = ""
        name: str | None = None
        translation_key: str | None = None
        icon: str | None = None
        device_class: Any = None
        entity_category: Any = None

    class ButtonEntity:
        _attr_unique_id: str | None = None

        @property
        def unique_id(self) -> str | None:
            return self._attr_unique_id

    ha_btn.ButtonDeviceClass = ButtonDeviceClass
    ha_btn.ButtonEntityDescription = ButtonEntityDescription
    ha_btn.ButtonEntity = ButtonEntity

    # homeassistant.components.switch
    class SwitchEntity:
        _attr_unique_id: str | None = None
        _attr_name: str | None = None

        @property
        def unique_id(self) -> str | None:
            return self._attr_unique_id

        @property
        def name(self) -> str | None:
            return self._attr_name

    ha_sw.SwitchEntity = SwitchEntity

    # homeassistant.components.update
    class UpdateEntityFeature(IntFlag):
        INSTALL = 1
        SPECIFIC_VERSION = 2
        PROGRESS = 4
        BACKUP = 8
        RELEASE_NOTES = 16

    class UpdateEntity:
        _attr_unique_id: str | None = None

        @property
        def unique_id(self) -> str | None:
            return self._attr_unique_id

        def async_write_ha_state(self) -> None:
            pass

    ha_upd.UpdateEntity = UpdateEntity
    ha_upd.UpdateEntityFeature = UpdateEntityFeature

    # homeassistant.data_entry_flow & homeassistant.components.repairs
    ha_def.FlowResult = dict

    class RepairsFlow:
        hass: Any = None

    class ConfirmRepairFlow(RepairsFlow):
        pass

    ha_repairs.RepairsFlow = RepairsFlow
    ha_repairs.ConfirmRepairFlow = ConfirmRepairFlow

    # homeassistant.helpers.*
    ha_disp.async_dispatcher_send = MagicMock()
    ha_disp.async_dispatcher_connect = MagicMock(return_value=MagicMock())
    ha_event.async_track_time_interval = MagicMock(return_value=MagicMock())

    class DeviceInfo(dict):
        pass

    class DeviceEntry:
        def __init__(self, identifiers: set[tuple[str, str]]) -> None:
            self.identifiers = identifiers

    ha_dev.DeviceInfo = DeviceInfo
    ha_dev.DeviceEntry = DeviceEntry
    ha_dev.EVENT_DEVICE_REGISTRY_UPDATED = "device_registry_updated"
    ha_dev.async_get = MagicMock()
    ha_dev.async_entries_for_config_entry = MagicMock(return_value=[])
    ha_helpers.device_registry = ha_dev
    ha_er = _mod("homeassistant.helpers.entity_registry")
    ha_er.async_get = MagicMock()
    ha_er.async_entries_for_config_entry = MagicMock(return_value=[])
    ha_helpers.entity_registry = ha_er
    ha_ep.AddEntitiesCallback = Any
    ha_ep.async_get_current_platform = MagicMock()

    class NumberSelectorMode(StrEnum):
        BOX = "box"

    class TextSelectorType(StrEnum):
        PASSWORD = "password"

    @dataclass
    class NumberSelectorConfig:
        min: int = 0
        max: int = 100
        step: int = 1
        mode: Any = NumberSelectorMode.BOX
        unit_of_measurement: str | None = None

    class NumberSelector:
        def __init__(self, config: Any) -> None:
            self.config = config

        def __call__(self, value: Any) -> Any:
            return value

    @dataclass
    class TextSelectorConfig:
        type: Any = TextSelectorType.PASSWORD

    class TextSelector:
        def __init__(self, config: Any) -> None:
            self.config = config

        def __call__(self, value: Any) -> Any:
            return value

    class SelectSelectorMode(StrEnum):
        DROPDOWN = "dropdown"
        LIST = "list"

    class SelectOptionDict(dict):
        pass

    @dataclass
    class SelectSelectorConfig:
        options: list[Any]
        multiple: bool = False
        mode: Any = SelectSelectorMode.DROPDOWN

    class SelectSelector:
        def __init__(self, config: Any) -> None:
            self.config = config

        def __call__(self, value: Any) -> Any:
            return value

    ha_sel.NumberSelector = NumberSelector
    ha_sel.NumberSelectorConfig = NumberSelectorConfig
    ha_sel.NumberSelectorMode = NumberSelectorMode
    ha_sel.SelectOptionDict = SelectOptionDict
    ha_sel.SelectSelector = SelectSelector
    ha_sel.SelectSelectorConfig = SelectSelectorConfig
    ha_sel.SelectSelectorMode = SelectSelectorMode
    ha_sel.TextSelector = TextSelector
    ha_sel.TextSelectorConfig = TextSelectorConfig
    ha_sel.TextSelectorType = TextSelectorType
    ha_typ.StateType = Any

    # homeassistant.helpers.update_coordinator
    class UpdateFailed(HomeAssistantError):
        pass

    class DataUpdateCoordinator(Generic[_T]):
        def __init__(
            self,
            hass: Any,
            logger: Any,
            *,
            name: str,
            config_entry: Any = None,
            update_interval: Any = None,
        ) -> None:
            self.hass = hass
            self.logger = logger
            self.name = name
            self.config_entry = config_entry
            self.update_interval = update_interval
            self.data: Any = None
            self.last_update_success = True
            self._listeners: list[Any] = []

        def async_add_listener(self, update_callback: Any) -> Any:
            self._listeners.append(update_callback)

            def _remove() -> None:
                if update_callback in self._listeners:
                    self._listeners.remove(update_callback)

            return _remove

        async def async_config_entry_first_refresh(self) -> None:
            try:
                self.data = await self._async_update_data()
                self.last_update_success = True
            except UpdateFailed as err:
                self.last_update_success = False
                raise ConfigEntryNotReady(str(err)) from err

        async def _async_update_data(self) -> Any:
            raise NotImplementedError

    class CoordinatorEntity(Generic[_T]):
        _attr_unique_id: str | None = None

        def __init__(self, coordinator: Any) -> None:
            self.coordinator = coordinator

        @property
        def unique_id(self) -> str | None:
            return self._attr_unique_id

        @property
        def available(self) -> bool:
            return bool(self.coordinator.last_update_success)

    ha_uc.UpdateFailed = UpdateFailed
    ha_uc.DataUpdateCoordinator = DataUpdateCoordinator
    ha_uc.CoordinatorEntity = CoordinatorEntity
    ha_helpers.update_coordinator = ha_uc

    # homeassistant.helpers.storage
    class Store(Generic[_T]):
        def __init__(self, hass: Any, version: int, key: str) -> None:
            self.hass = hass
            self.version = version
            self.key = key
            self._data: Any = None

        async def async_load(self) -> Any:
            return self._data

        async def async_save(self, data: Any) -> None:
            self._data = data

    ha_storage.Store = Store
    def _create_session(
        hass: Any,
        verify_ssl: bool = True,
        auto_cleanup: bool = True,
        **kwargs: Any,
    ) -> Any:
        import aiohttp as _aiohttp

        return _aiohttp.ClientSession(**kwargs)

    ha_aiohttp.async_create_clientsession = _create_session
    ha_helpers.aiohttp_client = ha_aiohttp
    ha_helpers.storage = ha_storage

    # homeassistant.helpers.issue_registry
    class IssueSeverity(StrEnum):
        WARNING = "warning"
        ERROR = "error"

    ha_ir.IssueSeverity = IssueSeverity
    ha_ir.async_create_issue = MagicMock()
    ha_ir.async_delete_issue = MagicMock()
    ha_ir.async_get = MagicMock()
    ha_helpers.issue_registry = ha_ir

    # homeassistant.helpers.service_info.zeroconf
    @dataclass
    class ZeroconfServiceInfo:
        host: str = ""
        port: int | None = None
        hostname: str = ""

    ha_zc.ZeroconfServiceInfo = ZeroconfServiceInfo
    ha_si.zeroconf = ha_zc
    ha_helpers.service_info = ha_si

    # Link parent attributes
    ha.const = ha_const
    ha.core = ha_core
    ha.config_entries = ha_cfg
    ha.exceptions = ha_exc
    ha.components = ha_comp
    ha.helpers = ha_helpers


_install_ha_stubs()
