"""Constants used by the OpenMediaVault integration."""

from typing import Any

from homeassistant.const import Platform

PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.UPDATE,
]

DOMAIN = "openmediavault"
DEFAULT_NAME = "OpenMediaVault"
ATTRIBUTION = "Data provided by OpenMediaVault integration"

DEFAULT_HOST = "10.0.0.1"
DEFAULT_USERNAME = "admin"

DEFAULT_DEVICE_NAME = "OMV"
DEFAULT_SSL = False
DEFAULT_SSL_VERIFY = True

CONF_SCAN_INTERVAL = "scan_interval"
DEFAULT_SCAN_INTERVAL = 60
CONF_STORAGE_SCAN_INTERVAL = "storage_scan_interval"
DEFAULT_STORAGE_SCAN_INTERVAL = 0
CONF_SMART_DISABLE = "smart_disable"
DEFAULT_SMART_DISABLE = False

CONF_SELECTED_DISKS = "selected_disks"
CONF_SELECTED_FILESYSTEMS = "selected_filesystems"
CONF_SELECTED_COMPOSE = "selected_compose"
CONF_SELECTED_KVM = "selected_kvm"
CONF_SELECTED_K8S = "selected_k8s"

TO_REDACT = {
    "username",
    "password",
    "serialnumber",
    "address",
    "netmask",
    "gateway",
    "macaddress",
}


SERVICE_SYSTEM_REBOOT = "system_reboot"
SCHEMA_SERVICE_SYSTEM_REBOOT: dict[str, Any] = {}

SERVICE_SYSTEM_SHUTDOWN = "system_shutdown"
SCHEMA_SERVICE_SYSTEM_SHUTDOWN: dict[str, Any] = {}

SERVICE_KVM_START = "kvm_start"
SCHEMA_SERVICE_KVM_START: dict[str, Any] = {}
SERVICE_KVM_STOP = "kvm_stop"
SCHEMA_SERVICE_KVM_STOP: dict[str, Any] = {}
SERVICE_KVM_RESTART = "kvm_restart"
SCHEMA_SERVICE_KVM_RESTART: dict[str, Any] = {}
SERVICE_KVM_SNAPSHOT = "kvm_snapshot"
SCHEMA_SERVICE_KVM_SNAPSHOT: dict[str, Any] = {}

SERVICE_COMPOSE_START = "compose_start"
SCHEMA_SERVICE_COMPOSE_START: dict[str, Any] = {}
SERVICE_COMPOSE_STOP = "compose_stop"
SCHEMA_SERVICE_COMPOSE_STOP: dict[str, Any] = {}
SERVICE_COMPOSE_RESTART = "compose_restart"
SCHEMA_SERVICE_COMPOSE_RESTART: dict[str, Any] = {}
