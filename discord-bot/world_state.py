"""
Maintains a rolling world-state summary that is injected into every narration prompt.
Updated automatically after each narration so the AI stays consistent across sessions.
"""

import json
import os
from datetime import datetime, timezone

_FILE = os.path.join(os.path.dirname(__file__), "world_state.json")

_DEFAULT: dict = {
    "last_updated": "",
    "ongoing_events": [],        # list of short strings describing ongoing conflicts/events
    "recent_summary": "",        # brief paragraph of recent world context
    "action_count": 0,
}


def _load() -> dict:
    if not os.path.exists(_FILE):
        return dict(_DEFAULT)
    try:
        with open(_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return dict(_DEFAULT)


def _save(data: dict) -> None:
    with open(_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def get_context_block() -> str:
    """Return a formatted context block to inject into narration prompts."""
    ws = _load()
    parts = []
    if ws.get("recent_summary"):
        parts.append(f"CONTEXTO MUNDIAL ATUAL:\n{ws['recent_summary']}")
    if ws.get("ongoing_events"):
        events = "\n".join(f"• {e}" for e in ws["ongoing_events"][-8:])
        parts.append(f"EVENTOS EM ANDAMENTO:\n{events}")
    return "\n\n".join(parts) if parts else ""


def increment_action_count() -> int:
    ws = _load()
    ws["action_count"] = ws.get("action_count", 0) + 1
    ws["last_updated"] = datetime.now(timezone.utc).isoformat()
    _save(ws)
    return ws["action_count"]


def update_from_narration(action: str, narration: str, player: str) -> None:
    """Extract key facts from a new narration and update the world state."""
    ws = _load()
    # Keep last 10 events as bullet points (simple extraction — full AI update done periodically)
    short = f"{player}: {action[:120].strip()}"
    events: list = ws.get("ongoing_events", [])
    events.append(short)
    ws["ongoing_events"] = events[-12:]   # keep last 12
    ws["last_updated"] = datetime.now(timezone.utc).isoformat()
    _save(ws)


def set_ai_summary(summary: str) -> None:
    """Store an AI-generated world summary (called periodically)."""
    ws = _load()
    ws["recent_summary"] = summary[:1200]
    ws["last_updated"] = datetime.now(timezone.utc).isoformat()
    _save(ws)
