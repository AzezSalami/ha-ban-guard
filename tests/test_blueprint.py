"""The mobile notification blueprint, run as a real automation."""

from __future__ import annotations

from pathlib import Path
import shutil
from typing import Any

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_mock_service

from homeassistant.config_entries import ConfigEntryDisabler
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.setup import async_setup_component

BLUEPRINT = Path("blueprints/automation/ban_guard/notify_mobile.yaml")
SOURCE = Path(__file__).resolve().parent.parent / BLUEPRINT


def _phone(hass: HomeAssistant, name: str, *, disabled: bool = False) -> str:
    entry = MockConfigEntry(
        domain="mobile_app", disabled_by=ConfigEntryDisabler.USER if disabled else None
    )
    entry.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={("mobile_app", name)},
        name=name,
        disabled_by=dr.DeviceEntryDisabler.CONFIG_ENTRY if disabled else None,
    )
    return device.id


async def _setup(hass: HomeAssistant, tmp_path: Path, inputs: dict[str, Any]) -> None:
    hass.config.config_dir = str(tmp_path)
    target = tmp_path / BLUEPRINT
    target.parent.mkdir(parents=True)
    shutil.copy(SOURCE, target)
    config = {"use_blueprint": {"path": "ban_guard/notify_mobile.yaml", "input": inputs}}
    assert await async_setup_component(hass, "automation", {"automation": config})
    await hass.async_block_till_done()
    assert len(hass.states.async_entity_ids("automation")) == 1
    assert hass.states.get(hass.states.async_entity_ids("automation")[0]).state == "on"


async def _fire(hass: HomeAssistant, **data: Any) -> None:
    hass.bus.async_fire("ban_guard_event", data)
    await hass.async_block_till_done()


async def test_selected_phones(hass: HomeAssistant, tmp_path: Path) -> None:
    pixel = _phone(hass, "Anna's Pixel 9")
    tablet = _phone(hass, "Tablet")
    # A rename in HA does not rename the notify service.
    dr.async_get(hass).async_update_device(tablet, name_by_user="Kitchen")
    first = async_mock_service(hass, "notify", "mobile_app_anna_s_pixel_9")
    second = async_mock_service(hass, "notify", "mobile_app_tablet")
    await _setup(hass, tmp_path, {"notify_devices": [pixel, tablet]})

    await _fire(hass, type="ban", ip="203.0.113.7", reason="Scanner")

    assert len(first) == len(second) == 1
    assert first[0].data["title"] == "Ban Guard: Address banned"
    assert "203.0.113.7" in first[0].data["message"]
    assert [a["action"] for a in first[0].data["data"]["actions"]] == [
        "BAN_GUARD_UNBAN|203.0.113.7",
        "BAN_GUARD_ALLOW|203.0.113.7",
    ]


@pytest.mark.parametrize("service", ["notify.mobile_app_tablet", " notify.family "])
async def test_service_name_only(hass: HomeAssistant, tmp_path: Path, service: str) -> None:
    """Automations made before phones were selectable only have notify_service."""
    calls = async_mock_service(hass, "notify", service.strip().removeprefix("notify."))
    await _setup(hass, tmp_path, {"notify_service": service})
    await _fire(hass, type="repeated_failures", ip="203.0.113.7", count=3)
    assert len(calls) == 1


async def test_same_target_notified_once(hass: HomeAssistant, tmp_path: Path) -> None:
    calls = async_mock_service(hass, "notify", "mobile_app_tablet")
    inputs = {
        "notify_devices": [_phone(hass, "Tablet")],
        "notify_service": "notify.mobile_app_tablet",
    }
    await _setup(hass, tmp_path, inputs)
    await _fire(hass, type="ban", ip="203.0.113.7")
    assert len(calls) == 1


async def test_unusable_phones_do_not_block_others(hass: HomeAssistant, tmp_path: Path) -> None:
    disabled = _phone(hass, "Disabled", disabled=True)  # its notify service does not exist
    failing = _phone(hass, "Failing")
    tablet = _phone(hass, "Tablet")
    failed = async_mock_service(
        hass, "notify", "mobile_app_failing", raise_exception=HomeAssistantError("push failed")
    )
    calls = async_mock_service(hass, "notify", "mobile_app_tablet")
    devices = ["deleted-device", disabled, failing, tablet]
    await _setup(hass, tmp_path, {"notify_devices": devices})
    await _fire(hass, type="ban", ip="203.0.113.7")
    assert len(failed) == len(calls) == 1


async def test_event_filter_and_buttons(hass: HomeAssistant, tmp_path: Path) -> None:
    calls = async_mock_service(hass, "notify", "mobile_app_tablet")
    unban = async_mock_service(hass, "ban_guard", "unban")
    allow = async_mock_service(hass, "ban_guard", "allow")
    await _setup(hass, tmp_path, {"notify_devices": [_phone(hass, "Tablet")]})

    await _fire(hass, type="unban", ip="203.0.113.7")  # not forwarded by default
    assert not calls

    hass.bus.async_fire("mobile_app_notification_action", {"action": "BAN_GUARD_ALLOW|203.0.113.7"})
    await hass.async_block_till_done()
    assert unban[0].data == {"ip": "203.0.113.7"}
    assert allow[0].data["value"] == "203.0.113.7"
