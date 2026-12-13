"""Session history: persisted record of past app and browser connections."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import Any
from unittest.mock import MagicMock

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.typing import (
    ClientSessionGenerator,
    WebSocketGenerator,
)

from custom_components.ban_guard.const import DOMAIN, SOURCE_MANUAL, STORAGE_KEY_SESSIONS
from custom_components.ban_guard.history import (
    END_BANNED,
    END_CLOSED,
    END_DISCONNECTED,
    END_UNTRACKED,
    SessionHistory,
    SessionRecord,
)
from custom_components.ban_guard.manager import BanGuardManager
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

IP = "198.51.100.9"


async def _open(client: Any, token: str, ip: str = IP) -> Any:
    ws = await client.ws_connect(
        "/api/websocket", headers={"X-Forwarded-For": ip, "User-Agent": "TestBrowser/1.0"}
    )
    assert (await ws.receive_json())["type"] == "auth_required"
    await ws.send_json({"type": "auth", "access_token": token})
    assert (await ws.receive_json())["type"] == "auth_ok"
    return ws


async def _until(predicate: Any) -> None:
    async with asyncio.timeout(5):
        while not predicate():
            await asyncio.sleep(0.01)


def _ended(manager: BanGuardManager, ip: str = IP) -> list[SessionRecord]:
    return manager.session_history.entries(ip=ip)


async def test_records_every_way_a_session_ends(
    hass: HomeAssistant,
    manager: BanGuardManager,
    hass_client_no_auth: ClientSessionGenerator,
    hass_access_token: str,
    hass_admin_user: Any,
) -> None:
    client = await hass_client_no_auth()

    # 1. The client goes away.
    ws = await _open(client, hass_access_token)
    await ws.close()
    await _until(lambda: len(_ended(manager)) == 1)
    record = _ended(manager)[0]
    assert record.end_reason == END_CLOSED
    assert record.user == hass_admin_user.name
    assert record.user_agent == "TestBrowser/1.0"
    assert record.client_id
    assert record.ended_at is not None
    assert record.ended_at >= record.connected_at

    # 2. An admin disconnects it.
    await _open(client, hass_access_token)
    session_id = next(iter(manager._sessions))
    await manager.async_disconnect(session_id, user=hass_admin_user.id)
    await _until(lambda: len(_ended(manager)) == 2)
    record = _ended(manager)[0]
    assert record.end_reason == END_DISCONNECTED
    assert record.ended_by == hass_admin_user.name

    # 3. Its address is banned (later "closed" notices do not overwrite it).
    await _open(client, hass_access_token)
    await manager.async_ban(IP, source=SOURCE_MANUAL, user=None)
    await _until(lambda: len(_ended(manager)) == 3)
    await asyncio.sleep(0.05)
    assert _ended(manager)[0].end_reason == END_BANNED


async def test_open_sessions_are_not_history_yet(
    hass: HomeAssistant,
    manager: BanGuardManager,
    hass_client_no_auth: ClientSessionGenerator,
    hass_access_token: str,
) -> None:
    client = await hass_client_no_auth()
    await _open(client, hass_access_token)
    assert manager.session_history.entries() == []
    assert len(manager.session_history.entries(ended_only=False)) == 1


async def test_survives_reload_and_marks_untracked(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    hass_client_no_auth: ClientSessionGenerator,
    hass_access_token: str,
) -> None:
    manager: BanGuardManager = entry.runtime_data
    client = await hass_client_no_auth()
    ws = await _open(client, hass_access_token)
    await ws.close()
    await _until(lambda: len(_ended(manager)) == 1)
    await _open(client, hass_access_token, "198.51.100.10")  # still open at reload

    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    manager = entry.runtime_data
    assert _ended(manager)[0].end_reason == END_CLOSED
    assert _ended(manager, "198.51.100.10")[0].end_reason == END_UNTRACKED


async def test_stale_open_records_become_untracked_on_load(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    now = dt_util.utcnow()
    hass_storage[STORAGE_KEY_SESSIONS] = {
        "version": 1,
        "key": STORAGE_KEY_SESSIONS,
        "data": {
            "sessions": [
                {"id": "a", "ip": IP, "connected_at": now.isoformat()},
                {"id": "b", "ip": IP},  # broken: skipped
                {"id": "c", "ip": IP, "connected_at": "not a date"},  # broken: skipped
                {
                    "id": "d",
                    "ip": IP,
                    "connected_at": "2026-01-01T00:00:00",
                    "ended_at": now.isoformat(),
                    "end_reason": END_CLOSED,
                },
            ]
        },
    }
    history = SessionHistory(hass, 100, 30)
    await history.async_load()
    assert [(r.id, r.end_reason) for r in history.entries()] == [
        ("d", END_CLOSED),
        ("a", END_UNTRACKED),
    ]
    assert history.entries()[0].connected_at.tzinfo is not None


async def test_retention_and_size_limit(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    history = SessionHistory(hass, 100, 7)

    def add(sid: str) -> None:
        history.start(SessionRecord(id=sid, ip=IP, connected_at=dt_util.utcnow()))
        history.end(sid, END_CLOSED)

    add("old")
    freezer.tick(timedelta(days=8))
    add("new")
    assert history.purge() == 1
    assert [r.id for r in history.entries()] == ["new"]

    for i in range(150):
        add(f"s{i}")
    assert len(history) == 100  # bounded
    assert history.entries(limit=1)[0].id == "s149"
    history.end("s149", END_BANNED)  # already ended: first reason wins
    assert history.entries(limit=1)[0].end_reason == END_CLOSED
    history.end("unknown", END_CLOSED)  # ignored
    history.configure(200, 1)
    assert history.max_entries == 200
    await history.async_save_now()
    await history.async_remove()


@pytest.mark.parametrize("options", [{"log_session_history": False}])
async def test_history_off(hass: HomeAssistant, manager: BanGuardManager) -> None:
    request = MagicMock(remote=IP, headers={})
    request.transport.is_closing.return_value = False
    request.task = None
    manager.hook_session_opened(request, {})
    assert manager.sessions_view()  # still listed as active
    assert manager.session_history.entries(ended_only=False) == []
    assert manager.status()["session_history"] is False


async def test_websocket_paging_and_ip_history(
    hass: HomeAssistant, manager: BanGuardManager, hass_ws_client: WebSocketGenerator
) -> None:
    for i in range(5):
        ip = IP if i % 2 == 0 else "198.51.100.20"
        manager.session_history.start(
            SessionRecord(id=f"s{i}", ip=ip, connected_at=dt_util.utcnow(), user="Alex")
        )
        manager.session_history.end(f"s{i}", END_CLOSED)
    ws = await hass_ws_client(hass)

    async def call(**data: Any) -> dict[str, Any]:
        await ws.send_json_auto_id({"type": "ban_guard/session_history", **data})
        return (await ws.receive_json())["result"]  # type: ignore[no-any-return]

    first = await call(limit=2)
    assert first["enabled"] is True
    assert first["retention_days"] == 30
    assert [s["id"] for s in first["sessions"]] == ["s4", "s3"]
    assert first["sessions"][0]["end_reason"] == END_CLOSED
    assert "country" in first["sessions"][0]
    second = await call(limit=2, before="s3")
    assert [s["id"] for s in second["sessions"]] == ["s2", "s1"]
    only_ip = await call(ip=IP)
    assert [s["id"] for s in only_ip["sessions"]] == ["s4", "s2", "s0"]

    history = await manager.async_history(IP)
    assert [s["id"] for s in history["sessions"]] == ["s4", "s2", "s0"]


async def test_removed_with_the_integration(
    hass: HomeAssistant, entry: MockConfigEntry, hass_storage: dict[str, Any]
) -> None:
    manager: BanGuardManager = entry.runtime_data
    manager.session_history.start(SessionRecord(id="x", ip=IP, connected_at=dt_util.utcnow()))
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert STORAGE_KEY_SESSIONS in hass_storage
    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert STORAGE_KEY_SESSIONS not in hass_storage
    assert DOMAIN
