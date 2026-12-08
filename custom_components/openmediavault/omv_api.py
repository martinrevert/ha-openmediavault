"""OpenMediaVault API."""

from __future__ import annotations

import json
import logging
from os import path
from threading import Lock
from time import time
from typing import Any

import requests
from requests.utils import dict_from_cookiejar

_LOGGER = logging.getLogger(__name__)

REQUEST_TIMEOUT = 15


def load_cookies(filename: str) -> dict[str, str] | None:
    """Load persisted login cookies from a JSON file (excluding session IDs)."""
    if not path.isfile(filename):
        return None
    try:
        with open(filename, encoding="utf-8") as file_handle:
            data = json.load(file_handle)
        if isinstance(data, dict):
            return {
                str(k): str(v)
                for k, v in data.items()
                if str(k).startswith("X-OPENMEDIAVAULT-LOGIN")
            }
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        _LOGGER.debug(
            "Ignoring unreadable or legacy cookie file %s; will recreate on login",
            filename,
        )
    return None


def save_cookies(filename: str, data: dict[str, str]) -> None:
    """Persist only OMV login-remember cookies to a JSON file (never session IDs)."""
    login_cookies = {
        str(k): str(v)
        for k, v in data.items()
        if str(k).startswith("X-OPENMEDIAVAULT-LOGIN")
    }
    try:
        with open(filename, "w", encoding="utf-8") as file_handle:
            json.dump(login_cookies, file_handle)
    except OSError as err:
        _LOGGER.debug("Failed to save cookies to %s: %s", filename, err)


class OpenMediaVaultAPI:
    """Handle all communication with OpenMediaVault (OMV 5/6/7/8)."""

    def __init__(
        self,
        hass: Any,
        host: str,
        username: str,
        password: str,
        use_ssl: bool = False,
        verify_ssl: bool = True,
    ) -> None:
        """Initialize the OMV API."""
        self._hass = hass
        self._host = host
        self._use_ssl = use_ssl
        self._username = username
        self._password = password
        self._protocol = "https" if self._use_ssl else "http"
        self._ssl_verify = verify_ssl if self._use_ssl else True
        self._resource = f"{self._protocol}://{self._host}/rpc.php"

        self.lock = Lock()

        self._connection: requests.Session | None = None
        self._cookie_jar_file: str = self._hass.config.path(".omv_cookies.json")
        self._connected = False
        self._reconnected = False
        self._connection_epoch: float = 0
        self._connection_retry_sec = 58
        self.error: str | int | None = None
        self.connection_error_reported = False
        self.accounting_last_run = None

    def close(self) -> None:
        """Close the underlying HTTP session."""
        with self.lock:
            if self._connection is not None:
                self._connection.close()
                self._connection = None
            self._connected = False

    def has_reconnected(self) -> bool:
        """Check if API has reconnected."""
        if self._reconnected:
            self._reconnected = False
            return True
        return False

    def connection_check(self) -> bool:
        """Check if API is connected."""
        if not self._connected or not self._connection:
            if self._connection_epoch > time() - self._connection_retry_sec:
                return False
            if not self.connect():
                return False
        return True

    def disconnect(self, location: str = "unknown", error: Any = None) -> None:
        """Disconnect API."""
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
        if self._connection is not None:
            self._connection.close()
            self._connection = None
        self._connection_epoch = 0

    def connect(self) -> bool:
        """Authenticate against OpenMediaVault RPC API."""
        self.error = None
        self._connected = False
        self._connection_epoch = time()

        session = requests.Session()
        host_only = self._host.split(":", 1)[0]
        if cookies := load_cookies(self._cookie_jar_file):
            for cookie_name, cookie_val in cookies.items():
                session.cookies.set(cookie_name, cookie_val, domain=host_only, path="/")

        self.lock.acquire()
        if self._connection is not None:
            self._connection.close()
        self._connection = session

        error = False
        response: requests.Response | None = None
        try:
            response = self._connection.post(
                self._resource,
                data=json.dumps(
                    {
                        "service": "session",
                        "method": "login",
                        "params": {
                            "username": self._username,
                            "password": self._password,
                        },
                    }
                ),
                headers={"Content-Type": "application/json"},
                verify=self._ssl_verify,
                timeout=REQUEST_TIMEOUT,
            )

            if response.status_code != 200:
                error = True
                try:
                    data = response.json()
                    if isinstance(data, dict) and data.get("error"):
                        self.error_to_strings(str(data["error"].get("message", "")))
                except ValueError:
                    pass
            else:
                data = response.json()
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
                    self._connection.close()
                    self._connection = None
                    self.lock.release()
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
                    self._connection.close()
                    self._connection = None
                    self.lock.release()
                    return False

        except requests.exceptions.RequestException as api_error:
            error = True
            self.error_to_strings(str(api_error))
            if self._connection is not None:
                self._connection.close()
                self._connection = None
        except Exception as exc:  # noqa: BLE001
            _LOGGER.error("OpenMediaVault %s connect exception: %s", self._host, exc)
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
                cookies_dict = dict_from_cookiejar(self._connection.cookies)
                self.lock.release()
                save_cookies(self._cookie_jar_file, cookies_dict)
                return True

        # Handle errors
        if error:
            if response is not None:
                errorcode: str | int = response.status_code
            else:
                errorcode = "no_respose"

            if errorcode == 200:
                errorcode = "cannot_connect"

            _LOGGER.warning(
                "OpenMediaVault %s connection error: %s", self._host, errorcode
            )

            if self.error is None:
                self.error = errorcode
            self._connected = False
            self.disconnect("connect")
            self.lock.release()

        return self._connected

    def error_to_strings(self, error: str = "") -> None:
        """Translate error output to config flow error string."""
        self.error = "cannot_connect"
        if "Incorrect username or password" in error:
            self.error = "wrong_login"
        elif "certificate verify failed" in error:
            self.error = "ssl_verify_failed"

    def connected(self) -> bool:
        """Return connected boolean."""
        return self._connected

    def query(
        self,
        service: str,
        method: str,
        params: dict[str, Any] | None = None,
        options: dict[str, Any] | None = None,
        _retried: bool = False,
    ) -> Any:
        """Retrieve data from OpenMediaVault RPC API."""
        if not self.connection_check():
            return None

        if params is None:
            params = {}
        if options is None:
            options = {"updatelastaccess": True}

        self.lock.acquire()
        if self._connection is None:
            self.lock.release()
            return None

        error = False
        response: requests.Response | None = None
        data: dict[str, Any] | None = None
        try:
            _LOGGER.debug(
                "OpenMediaVault %s query: %s.%s, params=%s, options=%s",
                self._host,
                service,
                method,
                params,
                options,
            )
            response = self._connection.post(
                self._resource,
                data=json.dumps(
                    {
                        "service": service,
                        "method": method,
                        "params": params,
                        "options": options,
                    }
                ),
                headers={"Content-Type": "application/json"},
                verify=self._ssl_verify,
                timeout=REQUEST_TIMEOUT,
            )

            if response.status_code == 200:
                data = response.json()
                _LOGGER.debug("OpenMediaVault %s query response: %s", self._host, data)
            else:
                error = True

        except (
            requests.exceptions.RequestException,
            json.decoder.JSONDecodeError,
        ) as api_error:
            _LOGGER.warning("OpenMediaVault %s unable to fetch data", self._host)
            self.disconnect("query", api_error)
            self.lock.release()
            return None
        except Exception as exc:  # noqa: BLE001
            self.disconnect("query", exc)
            self.lock.release()
            return None

        # HTTP error responses
        if error:
            if response is not None:
                errorcode: str | int = response.status_code
                errbody = response.text[:300]
            else:
                errorcode = "no_respose"
                errbody = ""

            # OMV 8 returns HTTP 401 when the session expires.
            if errorcode == 401 and not _retried:
                _LOGGER.debug(
                    "OpenMediaVault %s session expired (401), reconnecting", self._host
                )
                self.error = 401
                self._connected = False
                self.lock.release()
                if self.connect():
                    return self.query(service, method, params, options, _retried=True)
                return None

            _LOGGER.warning(
                "OpenMediaVault %s unable to fetch %s.%s (%s): %s",
                self._host,
                service,
                method,
                errorcode,
                errbody,
            )

            self.error = errorcode
            # Do not drop the whole connection on a single RPC 500 error
            # (e.g., Smart.getAttributes on a USB drive without SMART support).
            if errorcode != 500:
                self._connected = False
            self.lock.release()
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
                self.lock.release()
                if self.connect():
                    return self.query(service, method, params, options, _retried=True)
                return None

            _LOGGER.warning(
                "OpenMediaVault %s RPC error on %s.%s (%s): %s",
                self._host,
                service,
                method,
                error_code,
                error_message,
            )
            self.lock.release()
            return None

        self.error = None
        self.lock.release()

        return data.get("response") if data is not None else None
