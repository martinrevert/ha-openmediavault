"""Async OpenMediaVault RPC API client (aiohttp + Home Assistant Store)."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import json
import logging
import re
from typing import Any

import aiohttp
from yarl import URL

from homeassistant.const import EVENT_HOMEASSISTANT_CLOSE
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.helpers.storage import Store

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=15)


class OMVTimeoutError(TimeoutError):
    """Raised when a per-call OMV RPC read timeout expires without dropping the session."""
STORAGE_VERSION = 1


def _filter_login_cookies(data: dict[str, Any] | None) -> dict[str, str]:
    """Keep only OMV login-remember cookies (never persist session IDs)."""
    if not isinstance(data, dict):
        return {}
    return {
        str(k): str(v)
        for k, v in data.items()
        if str(k).startswith("X-OPENMEDIAVAULT-LOGIN")
    }


def _host_storage_key(host: str) -> str:
    """Build a safe per-host storage key for Home Assistant Store."""
    slug = re.sub(r"[^a-zA-Z0-9_]+", "_", host.strip().lower()).strip("_")
    return f"{DOMAIN}_{slug or 'default'}_cookies"


class OpenMediaVaultAPI:
    """Fully async RPC client for OpenMediaVault (OMV 5/6/7/8+)."""

    def __init__(
        self,
        hass: Any,
        host: str,
        username: str,
        password: str,
        use_ssl: bool = False,
        verify_ssl: bool = True,
    ) -> None:
        """Initialize the async OMV API client."""
        self._hass = hass
        self._host = host
        self._use_ssl = use_ssl
        self._username = username
        self._password = password
        self._protocol = "https" if self._use_ssl else "http"
        self._ssl_param: bool = verify_ssl if self._use_ssl else True
        self._resource = f"{self._protocol}://{self._host}/rpc.php"

        self._lock = asyncio.Lock()
        self._session: aiohttp.ClientSession | None = None
        self._unsub_close: Callable[[], None] | None = None
        self._store: Store[dict[str, str]] = Store(
            hass, STORAGE_VERSION, _host_storage_key(host)
        )

        self._connected = False
        self._reconnected = False
        self.error: str | int | None = None
        self.last_error_body: str = ""
        self.connection_error_reported = False

    def _detach_session(self) -> None:
        """Detach the active session and remove its shutdown listener."""
        if self._unsub_close is not None:
            self._unsub_close()
            self._unsub_close = None
        if self._session is not None:
            self._session.detach()
            self._session = None

    @callback
    def _on_hass_close(self, _event: Any) -> None:
        """Detach the active session when Home Assistant shuts down."""
        self._unsub_close = None
        self._detach_session()

    async def async_close(self) -> None:
        """Detach the underlying aiohttp ClientSession."""
        async with self._lock:
            self._detach_session()
            self._connected = False

    def has_reconnected(self) -> bool:
        """Return True once after a successful (re)connection."""
        if self._reconnected:
            self._reconnected = False
            return True
        return False

    def connected(self) -> bool:
        """Return current connection state."""
        return self._connected

    async def async_disconnect(
        self, location: str = "unknown", error: Any = None
    ) -> None:
        """Mark disconnected and close active session."""
        if not error:
            error = "unknown"

        if not self.connection_error_reported:
            if location == "unknown":
                _LOGGER.error("OpenMediaVault %s connection closed", self._host)
            else:
                _LOGGER.error(
                    "OpenMediaVault %s error while %s : %s", self._host, location, error
                )
            self.connection_error_reported = True

        self._reconnected = False
        self._connected = False
        self._detach_session()

    async def async_connect(self) -> bool:
        """Authenticate against OpenMediaVault RPC API asynchronously."""
        async with self._lock:
            self.error = None
            self._connected = False

            self._detach_session()

            jar = aiohttp.CookieJar(unsafe=True)
            stored_cookies = _filter_login_cookies(await self._store.async_load())
            if stored_cookies:
                jar.update_cookies(stored_cookies, response_url=URL(self._resource))

            self._session = async_create_clientsession(
                self._hass,
                verify_ssl=self._ssl_param,
                auto_cleanup=False,
                cookie_jar=jar,
                timeout=REQUEST_TIMEOUT,
            )
            bus = getattr(self._hass, "bus", None)
            if bus is not None and hasattr(bus, "async_listen_once"):
                unsub = bus.async_listen_once(
                    EVENT_HOMEASSISTANT_CLOSE, self._on_hass_close
                )
                if callable(unsub):
                    self._unsub_close = unsub

            error = False
            status_code: int | None = None
            try:
                async with self._session.post(
                    self._resource,
                    json={
                        "service": "session",
                        "method": "login",
                        "params": {
                            "username": self._username,
                            "password": self._password,
                        },
                    },
                ) as response:
                    status_code = response.status
                    body_text = await response.text()

                if status_code != 200:
                    error = True
                    try:
                        data = json.loads(body_text)
                        if isinstance(data, dict) and data.get("error"):
                            self.error_to_strings(
                                str(data["error"].get("message", ""))
                            )
                    except ValueError:
                        pass
                else:
                    data = json.loads(body_text)
                    if data.get("error") is not None:
                        err_msg = str(data["error"].get("message", "Unknown error"))
                        if not self.connection_error_reported:
                            _LOGGER.error(
                                "OpenMediaVault %s unable to connect: %s",
                                self._host,
                                err_msg,
                            )
                            self.connection_error_reported = True

                        self.error_to_strings(err_msg)
                        self._detach_session()
                        return False

                    resp_obj = data.get("response") or {}
                    # OMV 5/6/7 returns {"authenticated": true};
                    # OMV 8+ returns {"status": "authenticated"}.
                    is_authenticated = bool(
                        resp_obj.get("authenticated")
                        or resp_obj.get("status") == "authenticated"
                    )
                    if not is_authenticated:
                        _LOGGER.error(
                            "OpenMediaVault %s authentication failed", self._host
                        )
                        self.error_to_strings("Incorrect username or password")
                        self._detach_session()
                        return False

            except (aiohttp.ClientError, TimeoutError) as api_error:
                error = True
                self.error_to_strings(str(api_error))
            except Exception as exc:  # noqa: BLE001
                _LOGGER.error(
                    "OpenMediaVault %s connect exception: %s", self._host, exc
                )
                error = True
            else:
                if not error:
                    if self.connection_error_reported:
                        _LOGGER.warning("OpenMediaVault %s reconnected", self._host)
                        self.connection_error_reported = False
                    else:
                        _LOGGER.debug("OpenMediaVault %s connected", self._host)

                    self._connected = True
                    self._reconnected = True

                    # Persist only OMV login-remember cookies (never session IDs).
                    login_cookies = _filter_login_cookies(
                        {
                            c.key: c.value
                            for c in self._session.cookie_jar
                        }
                    )
                    if login_cookies:
                        await self._store.async_save(login_cookies)
                    return True

            if error:
                errorcode: str | int = (
                    status_code if status_code is not None else "no_respose"
                )
                if errorcode == 200:
                    errorcode = "cannot_connect"

                _LOGGER.warning(
                    "OpenMediaVault %s connection error: %s", self._host, errorcode
                )
                if self.error is None:
                    self.error = errorcode
                await self.async_disconnect("connect")

            return self._connected

    def error_to_strings(self, error: str = "") -> None:
        """Translate error output to config flow error key."""
        self.error = "cannot_connect"
        if "Incorrect username or password" in error:
            self.error = "wrong_login"
        elif "certificate verify failed" in error:
            self.error = "ssl_verify_failed"

    async def async_query(
        self,
        service: str,
        method: str,
        params: dict[str, Any] | None = None,
        options: dict[str, Any] | None = None,
        _retried: bool = False,
        timeout: float | None = None,
        disconnect_on_timeout: bool = True,
    ) -> Any:
        """Execute an OpenMediaVault RPC query asynchronously."""
        if not self._connected or self._session is None:
            if not await self.async_connect():
                return None

        if params is None:
            params = {}
        if options is None:
            options = {"updatelastaccess": True}

        session = self._session
        if session is None:
            return None

        error = False
        status_code: int | None = None
        body_text = ""
        data: dict[str, Any] | None = None
        self.last_error_body = ""

        try:
            _LOGGER.debug(
                "OpenMediaVault %s query: %s.%s, params=%s, options=%s",
                self._host,
                service,
                method,
                params,
                options,
            )
            post_kwargs: dict[str, Any] = {
                "json": {
                    "service": service,
                    "method": method,
                    "params": params,
                    "options": options,
                }
            }
            if timeout is not None:
                post_kwargs["timeout"] = aiohttp.ClientTimeout(total=timeout)
            async with session.post(self._resource, **post_kwargs) as response:
                status_code = response.status
                body_text = await response.text()

            if status_code == 200:
                data = json.loads(body_text)
                _LOGGER.debug("OpenMediaVault %s query response: %s", self._host, data)
                if isinstance(data, dict) and data.get("error"):
                    self.last_error_body = body_text
            else:
                error = True
                self.last_error_body = body_text

        except TimeoutError as api_error:
            if not disconnect_on_timeout:
                raise OMVTimeoutError(
                    f"OpenMediaVault {self._host} RPC {service}.{method} timed out"
                ) from api_error
            _LOGGER.warning("OpenMediaVault %s unable to fetch data", self._host)
            await self.async_disconnect("query", api_error)
            return None
        except (aiohttp.ClientError, ValueError) as api_error:
            _LOGGER.warning("OpenMediaVault %s unable to fetch data", self._host)
            await self.async_disconnect("query", api_error)
            return None
        except Exception as exc:  # noqa: BLE001
            await self.async_disconnect("query", exc)
            return None

        if error:
            errorcode: str | int = (
                status_code if status_code is not None else "no_respose"
            )
            # OMV 8 returns HTTP 401 when the session expires.
            if errorcode == 401 and not _retried:
                _LOGGER.debug(
                    "OpenMediaVault %s session expired (401), reconnecting", self._host
                )
                self.error = 401
                self._connected = False
                if await self.async_connect():
                    return await self.async_query(
                        service, method, params, options, _retried=True
                    )
                return None

            _LOGGER.warning(
                "OpenMediaVault %s unable to fetch %s.%s (%s): %s",
                self._host,
                service,
                method,
                errorcode,
                body_text[:300],
            )
            self.error = errorcode
            # Do not drop the whole connection on a single RPC 500 error
            # (e.g., Smart.getAttributes on a USB drive without SMART support).
            if errorcode != 500:
                self._connected = False
            return None

        # RPC-level errors inside HTTP 200 (OMV 5/6/7)
        if data is not None and data.get("error") is not None:
            error_message = data["error"].get("message", "")
            error_code = data["error"].get("code")
            if not _retried and (
                error_code in (5001, 5002)
                or error_message in ("Session not authenticated.", "Session expired.")
            ):
                _LOGGER.debug("OpenMediaVault %s session expired", self._host)
                self.error = 5001
                if await self.async_connect():
                    return await self.async_query(
                        service, method, params, options, _retried=True
                    )
                return None

            _LOGGER.warning(
                "OpenMediaVault %s RPC error on %s.%s (%s): %s",
                self._host,
                service,
                method,
                error_code,
                error_message,
            )
            return None

        self.error = None
        return data.get("response") if data is not None else None
