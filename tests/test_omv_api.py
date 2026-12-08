"""Unit tests for OpenMediaVaultAPI covering OMV 5, 6, 7, and 8+."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import requests

from custom_components.openmediavault.omv_api import (
    OpenMediaVaultAPI,
    load_cookies,
    save_cookies,
)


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


@pytest.mark.parametrize(
    ("omv_version", "login_payload"),
    [
        (
            "OMV 5",
            {"response": {"authenticated": True, "username": "admin"}, "error": None},
        ),
        (
            "OMV 6",
            {
                "response": {
                    "authenticated": True,
                    "username": "admin",
                    "permissions": {"role": "admin"},
                },
                "error": None,
            },
        ),
        (
            "OMV 7",
            {
                "response": {
                    "authenticated": True,
                    "username": "admin",
                    "permissions": {"role": "admin"},
                },
                "error": None,
            },
        ),
        (
            "OMV 8",
            {
                "response": {
                    "username": "admin",
                    "status": "authenticated",
                    "permissions": {"role": "admin"},
                    "sessionid": "omv8sess",
                },
                "error": None,
            },
        ),
    ],
)
def test_connect_supported_omv_versions(
    tmp_path: Path, omv_version: str, login_payload: dict
) -> None:
    """Authentication works across OMV 5, 6, 7, and 8 response formats."""
    hass = _make_hass(tmp_path)
    api = OpenMediaVaultAPI(hass, "192.168.1.10:90", "admin", "secret")

    mock_session = MagicMock()
    mock_session.cookies = requests.cookies.RequestsCookieJar()
    mock_session.cookies.set("X-OPENMEDIAVAULT-SESSIONID", f"sess-{omv_version}")
    mock_session.cookies.set("X-OPENMEDIAVAULT-LOGIN-abcd", "remember-me")
    mock_session.post.return_value = _make_response(200, login_payload)

    with patch("requests.Session", return_value=mock_session):
        assert api.connect() is True
        assert api.connected() is True
        assert api.has_reconnected() is True
        assert api.has_reconnected() is False
        assert api.error is None

    saved = load_cookies(str(tmp_path / ".omv_cookies.json"))
    assert saved == {"X-OPENMEDIAVAULT-LOGIN-abcd": "remember-me"}
    api.close()
    assert api.connected() is False


def test_connect_omv8_challenge_required_rejected(tmp_path: Path) -> None:
    """OMV 8 2FA challengeRequired is treated as failed authentication."""
    hass = _make_hass(tmp_path)
    api = OpenMediaVaultAPI(hass, "192.168.1.10:90", "admin", "secret")

    mock_session = MagicMock()
    mock_session.cookies = requests.cookies.RequestsCookieJar()
    mock_session.post.return_value = _make_response(
        200,
        {
            "response": {"username": "admin", "status": "challengeRequired"},
            "error": None,
        },
    )

    with patch("requests.Session", return_value=mock_session):
        assert api.connect() is False
        assert api.error == "wrong_login"


def test_connect_wrong_password_http_400(tmp_path: Path) -> None:
    """OMV 8 returns HTTP 400 with Incorrect username or password."""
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


def test_connect_wrong_password_http_200_omv6(tmp_path: Path) -> None:
    """OMV 5/6/7 returns HTTP 200 with error payload on wrong credentials."""
    hass = _make_hass(tmp_path)
    api = OpenMediaVaultAPI(hass, "192.168.1.10", "admin", "wrong")

    mock_session = MagicMock()
    mock_session.cookies = requests.cookies.RequestsCookieJar()
    mock_session.post.return_value = _make_response(
        200,
        {
            "response": None,
            "error": {"code": 0, "message": "Incorrect username or password."},
        },
    )

    with patch("requests.Session", return_value=mock_session):
        assert api.connect() is False
        assert api.error == "wrong_login"


def test_connect_ssl_verify_failed(tmp_path: Path) -> None:
    """SSL certificate verification errors map to ssl_verify_failed."""
    hass = _make_hass(tmp_path)
    api = OpenMediaVaultAPI(hass, "omv.local", "admin", "secret", use_ssl=True, verify_ssl=True)

    mock_session = MagicMock()
    mock_session.cookies = requests.cookies.RequestsCookieJar()
    mock_session.post.side_effect = requests.exceptions.SSLError("certificate verify failed")

    with patch("requests.Session", return_value=mock_session):
        assert api.connect() is False
        assert api.error == "ssl_verify_failed"


def test_query_reconnects_on_omv8_http_401(tmp_path: Path) -> None:
    """OMV 8 returns HTTP 401 on expired session; query reconnects and retries."""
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


@pytest.mark.parametrize(
    "rpc_error",
    [
        {"code": 5001, "message": "Session not authenticated."},
        {"code": 5002, "message": "Session expired."},
    ],
)
def test_query_reconnects_on_omv567_session_expired(
    tmp_path: Path, rpc_error: dict
) -> None:
    """OMV 5/6/7 returns HTTP 200 with code 5001/5002; query reconnects without deadlocking."""
    hass = _make_hass(tmp_path)
    api = OpenMediaVaultAPI(hass, "192.168.1.10", "admin", "secret")

    login_resp = _make_response(
        200,
        {"response": {"authenticated": True, "username": "admin"}, "error": None},
    )
    expired_resp = _make_response(200, {"response": None, "error": rpc_error})
    ok_resp = _make_response(
        200,
        {"response": {"hostname": "omv6", "version": "6.9.16-1"}, "error": None},
    )

    mock_session = MagicMock()
    mock_session.cookies = requests.cookies.RequestsCookieJar()
    mock_session.post.side_effect = [login_resp, expired_resp, login_resp, ok_resp]

    with patch("requests.Session", return_value=mock_session):
        assert api.connect() is True
        result = api.query("System", "getInformation")
        assert result == {"hostname": "omv6", "version": "6.9.16-1"}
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


def test_query_network_exception_disconnects(tmp_path: Path) -> None:
    """Connection errors during query disconnect cleanly."""
    hass = _make_hass(tmp_path)
    api = OpenMediaVaultAPI(hass, "192.168.1.10", "admin", "secret")

    login_resp = _make_response(
        200,
        {"response": {"username": "admin", "status": "authenticated"}, "error": None},
    )
    mock_session = MagicMock()
    mock_session.cookies = requests.cookies.RequestsCookieJar()
    mock_session.post.side_effect = [
        login_resp,
        requests.exceptions.ConnectionError("reset"),
    ]

    with patch("requests.Session", return_value=mock_session):
        assert api.connect() is True
        assert api.query("System", "getInformation") is None
        assert api.connected() is False


def test_legacy_binary_cookie_file_ignored(tmp_path: Path) -> None:
    """Legacy binary pickle cookie files are safely ignored and session IDs are never persisted."""
    cookie_file = tmp_path / ".omv_cookies.json"
    cookie_file.write_bytes(b"\x80\x04\x95\x10\x00\x00\x00\x00\x00\x00\x00")
    assert load_cookies(str(cookie_file)) is None

    save_cookies(
        str(cookie_file),
        {
            "X-OPENMEDIAVAULT-SESSIONID": "must-not-persist",
            "X-OPENMEDIAVAULT-LOGIN-1234": "ok",
        },
    )
    assert load_cookies(str(cookie_file)) == {"X-OPENMEDIAVAULT-LOGIN-1234": "ok"}
