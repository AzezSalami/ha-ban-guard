"""Session history: one record per authenticated websocket session.

Kept in `.storage/ban_guard.sessions`, bounded in size and purged by the same
retention setting as the activity log. Nothing leaves the Home Assistant host.
"""

from __future__ import annotations

from collections import deque
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from typing import Any

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import STORAGE_KEY_SESSIONS, STORAGE_VERSION

SAVE_DELAY = 30
MIN_ENTRIES = 100

# Why a session ended (translation keys in the panel).
END_CLOSED = "closed"  # the client disconnected
END_DISCONNECTED = "disconnected"  # an admin pressed Disconnect
END_BANNED = "banned"  # its address was banned
END_UNTRACKED = "untracked"  # Ban Guard stopped (restart, reload, update)


def _parse(value: Any) -> datetime | None:
    if not value:
        return None
    parsed = dt_util.parse_datetime(str(value))
    if parsed is None:
        return None
    return dt_util.as_utc(parsed if parsed.tzinfo else parsed.replace(tzinfo=dt_util.UTC))


@dataclass(slots=True)
class SessionRecord:
    """A session, open or ended."""

    id: str
    ip: str
    connected_at: datetime
    user: str | None = None
    client_id: str | None = None
    client_name: str | None = None
    user_agent: str | None = None
    ended_at: datetime | None = None
    end_reason: str | None = None
    ended_by: str | None = None

    def as_dict(self) -> dict[str, Any]:
        """Serialise."""
        data = asdict(self)
        data["connected_at"] = self.connected_at.isoformat()
        data["ended_at"] = self.ended_at.isoformat() if self.ended_at else None
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SessionRecord:
        """Deserialise (raises KeyError/ValueError on bad data)."""
        connected = _parse(data["connected_at"])
        if connected is None:
            raise ValueError("connected_at")
        return cls(
            id=str(data["id"]),
            ip=str(data["ip"]),
            connected_at=connected,
            user=data.get("user"),
            client_id=data.get("client_id"),
            client_name=data.get("client_name"),
            user_agent=data.get("user_agent"),
            ended_at=_parse(data.get("ended_at")),
            end_reason=data.get("end_reason"),
            ended_by=data.get("ended_by"),
        )


class SessionHistory:
    """Ring buffer of session records, persisted with a delayed save."""

    def __init__(self, hass: HomeAssistant, max_entries: int, retention_days: int) -> None:
        """Init."""
        self._store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, STORAGE_KEY_SESSIONS, private=True
        )
        self.max_entries = max(MIN_ENTRIES, max_entries)
        self.retention = timedelta(days=max(1, retention_days))
        self._records: deque[SessionRecord] = deque(maxlen=self.max_entries)
        self._by_id: dict[str, SessionRecord] = {}

    async def async_load(self) -> None:
        """Load from storage. Sessions still marked open did not survive a restart."""
        data = await self._store.async_load() or {}
        now = dt_util.utcnow()
        changed = False
        for raw in data.get("sessions", []):
            try:
                record = SessionRecord.from_dict(raw)
            except (KeyError, ValueError, TypeError):
                continue
            if record.ended_at is None:
                record.ended_at, record.end_reason = now, END_UNTRACKED
                changed = True
            self._append(record)
        if self.purge() or changed:
            self._schedule_save()

    def _append(self, record: SessionRecord) -> None:
        if len(self._records) == self._records.maxlen and self._records:
            self._by_id.pop(self._records[0].id, None)
        self._records.append(record)
        self._by_id[record.id] = record

    def _data(self) -> dict[str, Any]:
        return {"sessions": [r.as_dict() for r in self._records]}

    def _schedule_save(self) -> None:
        self._store.async_delay_save(self._data, SAVE_DELAY)

    async def async_save_now(self) -> None:
        """Flush to disk."""
        await self._store.async_save(self._data())

    async def async_remove(self) -> None:
        """Delete the stored history."""
        await self._store.async_remove()

    def configure(self, max_entries: int, retention_days: int) -> None:
        """Apply new limits."""
        self.max_entries = max(MIN_ENTRIES, max_entries)
        self.retention = timedelta(days=max(1, retention_days))
        self._records = deque(self._records, maxlen=self.max_entries)
        self._by_id = {r.id: r for r in self._records}
        self.purge()

    @callback
    def start(self, record: SessionRecord) -> None:
        """Record a new session."""
        self._append(record)
        self._schedule_save()

    @callback
    def end(self, session_id: str, reason: str, *, ended_by: str | None = None) -> None:
        """Mark a session as ended (first reason wins)."""
        record = self._by_id.get(session_id)
        if record is None or record.ended_at is not None:
            return
        record.ended_at = dt_util.utcnow()
        record.end_reason = reason
        record.ended_by = ended_by
        self._schedule_save()

    @callback
    def end_all_open(self, reason: str) -> None:
        """Close out every open record (Ban Guard is stopping)."""
        now = dt_util.utcnow()
        for record in self._records:
            if record.ended_at is None:
                record.ended_at, record.end_reason = now, reason

    @callback
    def purge(self) -> int:
        """Drop ended sessions older than the retention period."""
        cutoff = dt_util.utcnow() - self.retention
        removed = 0
        while self._records and self._records[0].ended_at and self._records[0].ended_at < cutoff:
            self._by_id.pop(self._records.popleft().id, None)
            removed += 1
        if removed:
            self._schedule_save()
        return removed

    def entries(
        self,
        *,
        limit: int = 100,
        before: str | None = None,
        ip: str | None = None,
        ended_only: bool = True,
    ) -> list[SessionRecord]:
        """Newest-first records; `before` is the id of the last record of a previous page."""
        result: list[SessionRecord] = []
        skipping = before is not None
        for record in reversed(self._records):
            if skipping:
                if record.id == before:
                    skipping = False
                continue
            if ended_only and record.ended_at is None:
                continue
            if ip is not None and record.ip != ip:
                continue
            result.append(record)
            if len(result) >= limit:
                break
        return result

    def __len__(self) -> int:
        """Number of records."""
        return len(self._records)
