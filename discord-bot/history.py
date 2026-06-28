import json
import os
from datetime import datetime, timezone
from typing import Optional

HISTORY_FILE = os.path.join(os.path.dirname(__file__), "narrations.json")
MAX_ENTRIES = 500


def _load() -> list[dict]:
    if not os.path.exists(HISTORY_FILE):
        return []
    try:
        with open(HISTORY_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError):
        return []


def _save(entries: list[dict]) -> None:
    with open(HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump(entries, f, ensure_ascii=False, indent=2)


def save_narration(
    player_name: str,
    player_id: int,
    channel_name: str,
    channel_id: int,
    action: str,
    narration: str,
) -> None:
    entries = _load()
    entries.append(
        {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "player_name": player_name,
            "player_id": player_id,
            "channel_name": channel_name,
            "channel_id": channel_id,
            "action": action[:500],
            "narration": narration[:3000],
        }
    )
    if len(entries) > MAX_ENTRIES:
        entries = entries[-MAX_ENTRIES:]
    _save(entries)


def get_history(
    player_name: Optional[str] = None,
    limit: int = 5,
) -> list[dict]:
    entries = _load()
    if player_name:
        term = player_name.lower()
        entries = [
            e for e in entries
            if term in e.get("player_name", "").lower()
        ]
    return list(reversed(entries))[:limit]
