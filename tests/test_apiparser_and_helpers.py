"""Unit tests for apiparser, helper, diagnostics, and integration setup."""

from __future__ import annotations

import pytest

from homeassistant.config_entries import ConfigEntry

from custom_components.openmediavault.apiparser import (
    from_entry,
    from_entry_bool,
    parse_api,
    utc_from_timestamp,
)
from custom_components.openmediavault.diagnostics import (
    async_get_config_entry_diagnostics,
)
from custom_components.openmediavault.helper import format_attribute, format_value


def test_helper_functions() -> None:
    """format_attribute and format_value normalize keys and labels."""
    assert format_attribute("Raw-Read Error Rate") == "raw_read_error_rate"
    assert format_value("dhcp dns wireless") == "DHCP DNS Wireless"


def test_from_entry_types_and_nested_paths() -> None:
    """from_entry extracts nested paths, casts types, and truncates long strings."""
    entry = {
        "stats": {"rx": "123.456"},
        "count": "42 items",
        "empty": "",
        "long": "x" * 300,
    }
    assert from_entry(entry, "stats/rx", default=0.0) == 123.46
    assert from_entry(entry, "stats/missing", default=0) == 0
    assert from_entry(entry, "count", default=0) == "42"
    assert from_entry(entry, "empty", default=0) == 0
    assert len(from_entry(entry, "long", default="")) == 255


def test_from_entry_bool() -> None:
    """from_entry_bool parses booleans, string flags, nested paths, and reverse."""
    entry = {"a": "yes", "b": "off", "nested": {"flag": True}, "bad": 123}
    assert from_entry_bool(entry, "a") is True
    assert from_entry_bool(entry, "b", default=True) is False
    assert from_entry_bool(entry, "nested/flag", reverse=True) is False
    assert from_entry_bool(entry, "bad", default=False) is False
    assert from_entry_bool(entry, "missing/path", default=True) is True


def test_parse_api_zfs_only_skip_ensure_and_val_proc() -> None:
    """parse_api handles ZFS without UUID, only/skip filters, ensure_vals, and val_proc."""
    source = [
        {"type": "zfs", "devicefile": "tank/media", "label": "media", "ts": 1700000000},
        {"type": "swap", "uuid": "swap-1", "label": "swap"},
    ]
    parsed = parse_api(
        data={},
        source=source,
        key="uuid",
        vals=[
            {"name": "uuid"},
            {"name": "label", "default": "unknown"},
            {"name": "ts", "default": 0, "convert": "utc_from_timestamp"},
        ],
        ensure_vals=[{"name": "extra", "default": 0}],
        val_proc=[
            [
                {"name": "combined"},
                {"action": "combine"},
                {"key": "label"},
                {"text": "-ok"},
            ]
        ],
        skip=[{"name": "type", "value": "swap"}],
    )
    assert "tank/media" in parsed
    assert "swap-1" not in parsed
    assert parsed["tank/media"]["extra"] == 0
    assert parsed["tank/media"]["combined"] == "media-ok"
    assert parsed["tank/media"]["ts"] == utc_from_timestamp(1700000000)


def test_parse_api_empty_source_fills_defaults() -> None:
    """Empty source without key populates default values."""
    res = parse_api(
        data={},
        source=None,
        vals=[
            {"name": "hostname", "default": "unknown"},
            {"name": "running", "type": "bool", "default": False},
        ],
    )
    assert res == {"hostname": "unknown", "running": False}


@pytest.mark.asyncio
async def test_diagnostics_redacts_credentials() -> None:
    """Diagnostics redacts username and password from entry and controller data."""
    entry = ConfigEntry(
        data={"host": "192.168.1.10", "username": "admin", "password": "secret"},
        options={"scan_interval": 60},
    )

    class _DummyCtrl:
        def __init__(self) -> None:
            self.data = {
                "hwinfo": {"hostname": "omv8", "password": "leak"},
                "disk": {"d1": {"serialnumber": "SN123456"}},
                "network": {
                    "eth0": {
                        "address": "192.168.1.10",
                        "netmask": "255.255.255.0",
                        "gateway": "192.168.1.1",
                        "macaddress": "aa:bb:cc:dd:ee:ff",
                    }
                },
            }

    entry.runtime_data = _DummyCtrl()
    diag = await async_get_config_entry_diagnostics(None, entry)
    assert diag["entry"]["data"]["username"] == "**REDACTED**"
    assert diag["entry"]["data"]["password"] == "**REDACTED**"
    assert diag["data"]["hwinfo"]["password"] == "**REDACTED**"
    assert diag["data"]["hwinfo"]["hostname"] == "omv8"
    assert diag["data"]["disk"]["d1"]["serialnumber"] == "**REDACTED**"
    assert diag["data"]["network"]["eth0"]["address"] == "**REDACTED**"
    assert diag["data"]["network"]["eth0"]["netmask"] == "**REDACTED**"
    assert diag["data"]["network"]["eth0"]["gateway"] == "**REDACTED**"
    assert diag["data"]["network"]["eth0"]["macaddress"] == "**REDACTED**"
