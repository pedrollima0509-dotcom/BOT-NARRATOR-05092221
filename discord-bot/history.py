import json
import os
from datetime import datetime, timezone
from typing import Optional

_FILE = os.path.join(os.path.dirname(__file__), "narrations.json")
_MAX  = 1000


def _load() -> list[dict]:
    if not os.path.exists(_FILE):
        return []
    try:
        with open(_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return []


def _save(data: list[dict]) -> None:
    with open(_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


# ── Write ──────────────────────────────────────────────────────────────────────

def save(
    message_ids:          list[int],
    player_name:          str,
    player_id:            int,
    channel_name:         str,
    channel_id:           int,
    action:               str,
    narration:            str,
    narration_msg_ids:    list[int] | None = None,
    narration_channel_id: int | None       = None,
) -> None:
    data = _load()
    data.append({
        "ts":                    datetime.now(timezone.utc).isoformat(),
        "message_ids":           message_ids,
        "player_name":           player_name,
        "player_id":             player_id,
        "channel_name":          channel_name,
        "channel_id":            channel_id,
        "action":                action[:1000],
        "narration":             narration[:5000],
        "narration_msg_ids":     narration_msg_ids or [],
        "narration_channel_id":  narration_channel_id,
    })
    _save(data[-_MAX:])


def delete_by_message_id(message_id: int) -> bool:
    """Remove the entry that contains this message_id. Returns True if removed."""
    data  = _load()
    new   = [e for e in data if message_id not in e.get("message_ids", [])]
    if len(new) < len(data):
        _save(new)
        return True
    return False


# ── Read ───────────────────────────────────────────────────────────────────────

def get(player_name: Optional[str] = None, limit: int = 5) -> list[dict]:
    data = _load()
    if player_name:
        t = player_name.lower()
        data = [e for e in data if t in e.get("player_name", "").lower()]
    return list(reversed(data))[:limit]


def get_by_country(country: str, limit: int = 10) -> list[dict]:
    """Return entries where `country` appears in action or narration text."""
    data = _load()
    t    = country.lower()
    matches = [
        e for e in data
        if t in e.get("action", "").lower() or t in e.get("narration", "").lower()
    ]
    return list(reversed(matches))[:limit]


def get_ranking(limit: int = 10) -> list[dict]:
    """Return top players by action count with player_id for @mention."""
    data   = _load()
    counts: dict[int, int]  = {}
    meta:   dict[int, dict] = {}
    for e in data:
        pid = e.get("player_id")
        if not pid:
            continue
        counts[pid] = counts.get(pid, 0) + 1
        meta[pid]   = {
            "player_name": e.get("player_name", "?"),
            "last_ts":     e.get("ts", ""),
        }
    ranked = sorted(counts.items(), key=lambda x: -x[1])[:limit]
    return [
        {
            "player_id":   pid,
            "player_name": meta[pid]["player_name"],
            "count":       cnt,
            "last_ts":     meta[pid]["last_ts"],
        }
        for pid, cnt in ranked
    ]


def get_recent_actions(limit: int = 80) -> list[dict]:
    """Return the most recent `limit` narration entries for summary context."""
    return list(reversed(_load()))[:limit]
