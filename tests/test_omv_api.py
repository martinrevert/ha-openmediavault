"""Async unit tests for OpenMediaVaultAPI covering OMV 5, 6, 7, and 8+."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import aiohttp
import pytest

from custom_components.openmediavault.omv_api import (
    OMVTimeoutError,
    OpenMediaVaultAPI,
    _filter_login_cookies,
    _host_storage_key,
)


class _FakeResponse:
    """Async context manager mimicking aiohttp.ClientResponse."""

    def __init__(self, status: int = 200, json_data=None, text: str = "") -> None:
        self.status = status
        self._text = json.dumps(json_data) if json_data is not None else text

    async def text(self) -> str:
        return self._text

    async def __aenter__(self) -> _FakeResponse:
        return self

    async def __aexit__(self, exc_type, exc, tb) -> bool:
        return False


class _FakeSession:
    """Minimal aiohttp.ClientSession test double."""

    def __init__(self, responses: list[_FakeResponse | Exception]) -> None:
        self._responses = list(responses)
        self.cookie_jar = [
            SimpleNamespace(key="X-OPENMEDIAVAULT-SESSIONID", value="sess-1"),
            SimpleNamespace(key="X-OPENMEDIAVAULT-LOGIN-abcd", value="remember"),
        ]
        self.detached = False

    def post(self, *args, **kwargs):
        item = self._responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    def detach(self) -> None:
        self.detached = True

    async def close(self) -> None:
        raise AssertionError("ClientSession.close() must not be called on HA sessions")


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
@pytest.mark.asyncio
async def test_connect_supported_omv_versions(
    omv_version: str, login_payload: dict
) -> None:
    """Authentication works asynchronously across OMV 5, 6, 7, and 8."""
    api = OpenMediaVaultAPI(MagicMock(), "192.168.1.10:90", "admin", "secret")
    fake_session = _FakeSession([_FakeResponse(200, login_payload)])

    with patch("aiohttp.ClientSession", return_value=fake_session):
        assert await api.async_connect() is True
        assert api.connected() is True
        assert api.has_reconnected() is True
        assert api.has_reconnected() is False
        assert api.error is None

    # Only LOGIN remember cookies are saved (never SESSIONID)
    stored = await api._store.async_load()
    assert stored == {"X-OPENMEDIAVAULT-LOGIN-abcd": "remember"}

    await api.async_close()
    assert api.connected() is False
    assert fake_session.detached is True


@pytest.mark.asyncio
async def test_connect_omv8_challenge_required_rejected() -> None:
    """OMV 8 2FA challengeRequired is rejected cleanly."""
    api = OpenMediaVaultAPI(MagicMock(), "192.168.1.10:90", "admin", "secret")
    fake_session = _FakeSession(
        [
            _FakeResponse(
                200,
                {
                    "response": {"username": "admin", "status": "challengeRequired"},
                    "error": None,
                },
            )
        ]
    )

    with patch("aiohttp.ClientSession", return_value=fake_session):
        assert await api.async_connect() is False
        assert api.error == "wrong_login"
        assert fake_session.detached is True


@pytest.mark.asyncio
async def test_connect_wrong_password_omv8_and_omv6() -> None:
    """Wrong credentials return wrong_login for both OMV 8 (HTTP 400) and OMV 6 (HTTP 200)."""
    err_payload = {
        "response": None,
        "error": {"code": 0, "message": "Incorrect username or password."},
    }
    for status in (400, 200):
        api = OpenMediaVaultAPI(MagicMock(), "192.168.1.10", "admin", "wrong")
        fake_session = _FakeSession([_FakeResponse(status, err_payload)])
        with patch("aiohttp.ClientSession", return_value=fake_session):
            assert await api.async_connect() is False
            assert api.error == "wrong_login"
            assert fake_session.detached is True


@pytest.mark.asyncio
async def test_connect_ssl_verify_failed() -> None:
    """SSL certificate verification errors map to ssl_verify_failed."""
    api = OpenMediaVaultAPI(
        MagicMock(), "omv.local", "admin", "secret", use_ssl=True, verify_ssl=True
    )
    fake_session = _FakeSession(
        [aiohttp.ClientError("certificate verify failed")]
    )
    with patch("aiohttp.ClientSession", return_value=fake_session):
        assert await api.async_connect() is False
        assert api.error == "ssl_verify_failed"


@pytest.mark.asyncio
async def test_query_reconnects_on_omv8_http_401() -> None:
    """OMV 8 HTTP 401 triggers async reconnect and retries query once."""
    api = OpenMediaVaultAPI(MagicMock(), "192.168.1.10", "admin", "secret")
    login_ok = _FakeResponse(
        200,
        {"response": {"username": "admin", "status": "authenticated"}, "error": None},
    )
    expired_401 = _FakeResponse(401, text="Unauthorized")
    info_ok = _FakeResponse(
        200,
        {"response": {"hostname": "omv8", "version": "8.8.3-1"}, "error": None},
    )

    sessions = [
        _FakeSession([login_ok, expired_401]),
        _FakeSession([login_ok, info_ok]),
    ]
    with patch("aiohttp.ClientSession", side_effect=sessions):
        assert await api.async_connect() is True
        result = await api.async_query("System", "getInformation")
        assert result == {"hostname": "omv8", "version": "8.8.3-1"}
        assert api.connected() is True
        assert sessions[0].detached is True
        assert sessions[1].detached is False


@pytest.mark.parametrize(
    "rpc_error",
    [
        {"code": 5001, "message": "Session not authenticated."},
        {"code": 5002, "message": "Session expired."},
    ],
)
@pytest.mark.asyncio
async def test_query_reconnects_on_omv567_session_expired(rpc_error: dict) -> None:
    """OMV 5/6/7 RPC 5001/5002 triggers async reconnect and retries cleanly."""
    api = OpenMediaVaultAPI(MagicMock(), "192.168.1.10", "admin", "secret")
    login_ok = _FakeResponse(
        200,
        {"response": {"authenticated": True, "username": "admin"}, "error": None},
    )
    expired_200 = _FakeResponse(200, {"response": None, "error": rpc_error})
    info_ok = _FakeResponse(
        200,
        {"response": {"hostname": "omv6", "version": "6.9.16-1"}, "error": None},
    )

    sessions = [
        _FakeSession([login_ok, expired_200]),
        _FakeSession([login_ok, info_ok]),
    ]
    with patch("aiohttp.ClientSession", side_effect=sessions):
        assert await api.async_connect() is True
        result = await api.async_query("System", "getInformation")
        assert result == {"hostname": "omv6", "version": "6.9.16-1"}
        assert api.connected() is True


@pytest.mark.asyncio
async def test_query_500_does_not_drop_connection() -> None:
    """Single RPC HTTP 500 (e.g. Smart.getAttributes on USB) does not disconnect."""
    api = OpenMediaVaultAPI(MagicMock(), "192.168.1.10", "admin", "secret")
    login_ok = _FakeResponse(
        200,
        {"response": {"username": "admin", "status": "authenticated"}, "error": None},
    )
    smart_500 = _FakeResponse(500, text="smartctl failed")
    compose_ok = _FakeResponse(
        200,
        {"response": {"data": [{"name": "portainer", "state": "running"}]}, "error": None},
    )

    fake_session = _FakeSession([login_ok, smart_500, compose_ok])
    with patch("aiohttp.ClientSession", return_value=fake_session):
        assert await api.async_connect() is True
        assert (
            await api.async_query("Smart", "getAttributes", {"devicefile": "/dev/sdb"})
            is None
        )
        assert api.connected() is True
        compose = await api.async_query("compose", "getContainerList")
        assert compose == {"data": [{"name": "portainer", "state": "running"}]}


@pytest.mark.asyncio
async def test_query_network_error_disconnects() -> None:
    """Network errors during async_query mark disconnected cleanly."""
    api = OpenMediaVaultAPI(MagicMock(), "192.168.1.10", "admin", "secret")
    login_ok = _FakeResponse(
        200,
        {"response": {"username": "admin", "status": "authenticated"}, "error": None},
    )
    fake_session = _FakeSession([login_ok, aiohttp.ClientError("reset")])
    with patch("aiohttp.ClientSession", return_value=fake_session):
        assert await api.async_connect() is True
        assert await api.async_query("System", "getInformation") is None
        assert api.connected() is False
        assert fake_session.detached is True


@pytest.mark.asyncio
async def test_query_timeout_keeps_session_when_requested() -> None:
    """A per-call timeout raises OMVTimeoutError without dropping the session."""
    api = OpenMediaVaultAPI(MagicMock(), "192.168.1.10", "admin", "secret")
    login_ok = _FakeResponse(
        200,
        {"response": {"username": "admin", "status": "authenticated"}, "error": None},
    )
    fake_session = _FakeSession([login_ok, TimeoutError(), TimeoutError()])
    with patch("aiohttp.ClientSession", return_value=fake_session):
        assert await api.async_connect() is True
        with pytest.raises(OMVTimeoutError):
            await api.async_query(
                "Kubectl", "delete", timeout=10.0, disconnect_on_timeout=False
            )
        assert api.connected() is True
        assert fake_session.detached is False

        # Default behaviour (no opt-out) still disconnects on timeout
        assert await api.async_query("System", "getInformation", timeout=5.0) is None
        assert api.connected() is False


@pytest.mark.asyncio
async def test_offline_polls_detach_sessions_and_unsub_close_listeners() -> None:
    """Repeated failed reconnects detach every session and leave no bus listeners."""
    active_listeners: list = []

    def _listen_once(_event: str, cb):
        active_listeners.append(cb)

        def _unsub() -> None:
            if cb in active_listeners:
                active_listeners.remove(cb)

        return _unsub

    hass = MagicMock()
    hass.bus.async_listen_once.side_effect = _listen_once
    api = OpenMediaVaultAPI(hass, "192.168.1.10", "admin", "secret")

    s1 = _FakeSession([aiohttp.ClientError("offline 1")])
    s2 = _FakeSession([aiohttp.ClientError("offline 2")])
    s3 = _FakeSession(
        [
            _FakeResponse(
                200,
                {"response": {"status": "authenticated"}, "error": None},
            )
        ]
    )
    with patch("aiohttp.ClientSession", side_effect=[s1, s2, s3]):
        assert await api.async_connect() is False
        assert s1.detached is True
        assert len(active_listeners) == 0

        assert await api.async_connect() is False
        assert s2.detached is True
        assert len(active_listeners) == 0

        assert await api.async_connect() is True
        assert s3.detached is False
        assert len(active_listeners) == 1

        # Simulate EVENT_HOMEASSISTANT_CLOSE firing on shutdown
        close_cb = active_listeners.pop()
        close_cb(None)
        assert s3.detached is True


def test_cookie_filtering_and_storage_key() -> None:
    """Only X-OPENMEDIAVAULT-LOGIN* cookies are kept and host keys are normalized."""
    assert _filter_login_cookies(
        {
            "X-OPENMEDIAVAULT-SESSIONID": "skip",
            "X-OPENMEDIAVAULT-LOGIN-abc": "keep",
        }
    ) == {"X-OPENMEDIAVAULT-LOGIN-abc": "keep"}
    assert _filter_login_cookies(None) == {}
    assert _host_storage_key("192.168.86.29:90") == "openmediavault_192_168_86_29_90_cookies"
