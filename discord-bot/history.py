import json
import os
from datetime import datetime, timezone
from typing import Optional

_FILE = os.path.join(os.path.dirname(__file__), "narrations.json")
_MAX = 500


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


def save(player_name: str, player_id: int, channel_name: str, channel_id: int,
         action: str, narration: str) -> None:
    data = _load()
    data.append({
        "ts": datetime.now(timezone.utc).isoformat(),
        "player_name": player_name,
        "player_id": player_id,
        "channel_name": channel_name,
        "channel_id": channel_id,
        "action": action[:600],
        "narration": narration[:3500],
    })
    _save(data[-_MAX:])


def get(player_name: Optional[str] = None, limit: int = 5) -> list[dict]:
    data = _load()
    if player_name:
        term = player_name.lower()
        data = [e for e in data if term in e.get("player_name", "").lower()]
    return list(reversed(data))[:limit]
