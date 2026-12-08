"""Unit tests for OpenMediaVaultAPI (OMV 5/6/7/8 compatibility)."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from unittest.mock import MagicMock, patch

import requests

_OMV_API_PATH = (
    Path(__file__).resolve().parent.parent
    / "custom_components"
    / "openmediavault"
    / "omv_api.py"
)
_SPEC = importlib.util.spec_from_file_location("omv_api", _OMV_API_PATH)
assert _SPEC and _SPEC.loader
_OMV_API = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_OMV_API)

OpenMediaVaultAPI = _OMV_API.OpenMediaVaultAPI
load_cookies = _OMV_API.load_cookies
save_cookies = _OMV_API.save_cookies


def _make_hass(tmp_path: Path) -> MagicMock:
    hass = MagicMock()
    hass.config.path.side_effect = lambda *parts: str(tmp_path.joinpath(*parts))
    return hass


def _make_response(status_code: int = 200, json_data=None, text: str = "") -> MagicMock:
    resp = MagicMock(spec=requests.Response)
    resp.status_code = status_code
    resp.text = text
    if json_data is not None:
        resp.json.return_value = json_data
    else:
        resp.json.side_effect = ValueError("No JSON")
    return resp


def test_connect_omv8_status_authenticated(tmp_path: Path) -> None:
    """OMV 8 returns status='authenticated' instead of authenticated=True."""
    hass = _make_hass(tmp_path)
    api = OpenMediaVaultAPI(hass, "192.168.1.10:90", "admin", "secret")

    mock_session = MagicMock()
    mock_session.cookies = requests.cookies.RequestsCookieJar()
    mock_session.cookies.set("X-OPENMEDIAVAULT-SESSIONID", "abc123")
    mock_session.post.return_value = _make_response(
        200,
        {
            "response": {
                "username": "admin",
                "status": "authenticated",
                "permissions": {"role": "admin"},
                "sessionid": "abc123",
            },
            "error": None,
        },
    )

    with patch("requests.Session", return_value=mock_session):
        assert api.connect() is True
        assert api.connected() is True
        assert api.error is None

    saved = load_cookies(str(tmp_path / ".omv_cookies.json"))
    assert saved == {"X-OPENMEDIAVAULT-SESSIONID": "abc123"}


def test_connect_omv6_legacy_authenticated(tmp_path: Path) -> None:
    """OMV 5/6/7 returns authenticated=True."""
    hass = _make_hass(tmp_path)
    api = OpenMediaVaultAPI(hass, "192.168.1.10", "admin", "secret")

    mock_session = MagicMock()
    mock_session.cookies = requests.cookies.RequestsCookieJar()
    mock_session.post.return_value = _make_response(
        200,
        {"response": {"authenticated": True, "username": "admin"}, "error": None},
    )

    with patch("requests.Session", return_value=mock_session):
        assert api.connect() is True
        assert api.connected() is True


def test_connect_wrong_password(tmp_path: Path) -> None:
    """Wrong credentials set error='wrong_login'."""
    hass = _make_hass(tmp_path)
    api = OpenMediaVaultAPI(hass, "192.168.1.10", "admin", "wrong")

    mock_session = MagicMock()
    mock_session.cookies = requests.cookies.RequestsCookieJar()
    mock_session.post.return_value = _make_response(
        400,
        {
            "response": None,
            "error": {"code": 0, "message": "Incorrect username or password."},
        },
    )

    with patch("requests.Session", return_value=mock_session):
        assert api.connect() is False
        assert api.error == "wrong_login"


def test_query_reconnects_on_http_401(tmp_path: Path) -> None:
    """OMV 8 returns HTTP 401 on expired session; query should reconnect and retry."""
    hass = _make_hass(tmp_path)
    api = OpenMediaVaultAPI(hass, "192.168.1.10", "admin", "secret")

    login_resp = _make_response(
        200,
        {"response": {"username": "admin", "status": "authenticated"}, "error": None},
    )
    expired_resp = _make_response(401, text="Unauthorized")
    ok_resp = _make_response(
        200,
        {"response": {"hostname": "omv8", "version": "8.8.3-1"}, "error": None},
    )

    mock_session = MagicMock()
    mock_session.cookies = requests.cookies.RequestsCookieJar()
    mock_session.post.side_effect = [login_resp, expired_resp, login_resp, ok_resp]

    with patch("requests.Session", return_value=mock_session):
        assert api.connect() is True
        result = api.query("System", "getInformation")
        assert result == {"hostname": "omv8", "version": "8.8.3-1"}
        assert api.connected() is True


def test_query_500_does_not_drop_connection(tmp_path: Path) -> None:
    """A single RPC 500 (e.g. Smart.getAttributes on USB) must not disconnect."""
    hass = _make_hass(tmp_path)
    api = OpenMediaVaultAPI(hass, "192.168.1.10", "admin", "secret")

    login_resp = _make_response(
        200,
        {"response": {"username": "admin", "status": "authenticated"}, "error": None},
    )
    smart_500 = _make_response(500, text="smartctl failed")
    compose_ok = _make_response(
        200,
        {"response": {"data": [{"name": "portainer", "state": "running"}]}, "error": None},
    )

    mock_session = MagicMock()
    mock_session.cookies = requests.cookies.RequestsCookieJar()
    mock_session.post.side_effect = [login_resp, smart_500, compose_ok]

    with patch("requests.Session", return_value=mock_session):
        assert api.connect() is True
        assert api.query("Smart", "getAttributes", {"devicefile": "/dev/sdb"}) is None
        assert api.connected() is True
        compose = api.query("compose", "getContainerList")
        assert compose == {"data": [{"name": "portainer", "state": "running"}]}


def test_legacy_binary_cookie_file_ignored(tmp_path: Path) -> None:
    """Legacy binary pickle cookie files are safely ignored instead of crashing."""
    cookie_file = tmp_path / ".omv_cookies.json"
    cookie_file.write_bytes(b"\x80\x04\x95\x10\x00\x00\x00\x00\x00\x00\x00")
    assert load_cookies(str(cookie_file)) is None

    save_cookies(str(cookie_file), {"session": "ok"})
    assert load_cookies(str(cookie_file)) == {"session": "ok"}
