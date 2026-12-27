from __future__ import annotations

import json
import logging
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path

from sailwind_mod_sync.fileutil import atomic_write_json

log = logging.getLogger(__name__)

HISTORY_FILENAME = "history.json"
MAX_PACK_HISTORY_ENTRIES = 500
VALID_ACTIONS = frozenset({"added", "updated", "removed", "enabled", "disabled"})


@dataclass(frozen=True)
class PackHistoryEntry:
    timestamp: str
    action: str
    guid: str
    mod_name: str = ""
    from_version: str = ""
    to_version: str = ""
    required_by: str = ""

    def to_dict(self) -> dict[str, str]:
        data: dict[str, str] = {
            "timestamp": self.timestamp,
            "action": self.action,
            "guid": self.guid,
        }
        if self.mod_name:
            data["mod_name"] = self.mod_name
        if self.from_version:
            data["from_version"] = self.from_version
        if self.to_version:
            data["to_version"] = self.to_version
        if self.required_by:
            data["required_by"] = self.required_by
        return data

    @classmethod
    def from_dict(cls, data: object) -> PackHistoryEntry | None:
        if not isinstance(data, dict):
            return None
        timestamp = str(data.get("timestamp") or "").strip()
        action = str(data.get("action") or "").strip().lower()
        guid = str(data.get("guid") or "").strip()
        if not timestamp or action not in VALID_ACTIONS or not guid:
            return None
        return cls(
            timestamp=timestamp,
            action=action,
            required_by=str(data.get("required_by") or "").strip(),
            guid=guid,
            mod_name=str(data.get("mod_name") or "").strip(),
            from_version=str(data.get("from_version") or "").strip(),
            to_version=str(data.get("to_version") or "").strip(),
        )


def history_path(pack_dir: Path) -> Path:
    return pack_dir / HISTORY_FILENAME


def _read_chronological(pack_dir: Path) -> list[PackHistoryEntry]:
    path = history_path(pack_dir)
    if not path.is_file():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        log.warning("Could not read pack history at %s", path, exc_info=True)
        return []
    if not isinstance(raw, list):
        return []
    entries: list[PackHistoryEntry] = []
    for item in raw:
        entry = PackHistoryEntry.from_dict(item)
        if entry is not None:
            entries.append(entry)
    return entries


def load_pack_history(pack_dir: Path, *, guid: str = "") -> list[PackHistoryEntry]:
    """Return recorded pack history entries, newest first, optionally filtered to one GUID."""
    entries = _read_chronological(pack_dir)
    if guid:
        target = guid.casefold()
        entries = [entry for entry in entries if entry.guid.casefold() == target]
    return list(reversed(entries))


def record_pack_history_batch(pack_dir: Path, incoming: Iterable[PackHistoryEntry]) -> None:
    batch = list(incoming)
    if not batch:
        return
    entries = _read_chronological(pack_dir)
    entries.extend(batch)
    _write(pack_dir, entries[-MAX_PACK_HISTORY_ENTRIES:])


def rekey_pack_history(pack_dir: Path, old_guid: str, new_guid: str) -> None:
    """Move a mod's entries to the GUID it now has in the pack."""
    old = old_guid.casefold()
    entries = _read_chronological(pack_dir)
    if any(entry.guid.casefold() == old for entry in entries):
        _write(pack_dir, [
            replace(entry, guid=new_guid) if entry.guid.casefold() == old else entry for entry in entries
        ])


def _write(pack_dir: Path, entries: list[PackHistoryEntry]) -> None:
    try:
        atomic_write_json(history_path(pack_dir), [entry.to_dict() for entry in entries])
    except OSError:
        log.warning("Could not write pack history for %s", pack_dir, exc_info=True)


def record_pack_history(pack_dir: Path, entry: PackHistoryEntry) -> None:
    record_pack_history_batch(pack_dir, (entry,))


def utc_timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def format_history_timestamp(value: str) -> str:
    if not value:
        return "—"
    try:
        return datetime.fromisoformat(value).astimezone().strftime("%Y/%m/%d, %H:%M")
    except (ValueError, OSError, OverflowError):
        return value


def format_history_action_label(entry: PackHistoryEntry) -> str:
    if entry.action == "added":
        return "Added"
    if entry.action == "updated":
        return "Changed version"
    if entry.action == "removed":
        return "Removed"
    if entry.action == "enabled":
        return "Enabled"
    if entry.action == "disabled":
        return "Disabled"
    return entry.action.title()


def format_history_version(entry: PackHistoryEntry) -> str:
    if entry.action == "updated":
        if entry.from_version and entry.to_version:
            return f"{entry.from_version} → {entry.to_version}"
        return entry.to_version or entry.from_version or "—"
    if entry.action == "removed":
        return entry.from_version or entry.to_version or "—"
    return entry.to_version or entry.from_version or "—"


def format_history_action(entry: PackHistoryEntry) -> str:
    label = format_history_action_label(entry)
    version = format_history_version(entry)
    if entry.action in ("added", "removed") and version != "—":
        return f"{label} ({version})"
    if entry.action == "updated" and version != "—":
        return f"Changed {version}"
    return label
