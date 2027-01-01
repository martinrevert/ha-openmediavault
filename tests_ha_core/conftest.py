"""Fixtures for real Home Assistant Core integration tests."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Enable custom integrations in the real Home Assistant test harness."""
    return None
