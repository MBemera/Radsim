"""Pi-style conversation session persistence for RadSim.

Sessions are saved per working directory under ~/.radsim/sessions/ so users can:
- Continue the latest session for the current directory (`radsim -c` / `--continue`)
- Pick a session interactively (`radsim -r` / `--resume` or `/resume`)
- Reopen a specific session by full or partial ID (`radsim --session <id>`)
"""

from __future__ import annotations

import json
import logging
import secrets
from datetime import datetime, timezone
from pathlib import Path

from .config import CONFIG_DIR
from .persistence import atomic_write_json

logger = logging.getLogger(__name__)

SESSIONS_DIR = CONFIG_DIR / "sessions"
MAX_STORED_MESSAGES = 200


def _resolve_sessions_dir(sessions_dir: Path | None = None) -> Path:
    directory = Path(sessions_dir) if sessions_dir is not None else SESSIONS_DIR
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def generate_session_id() -> str:
    """Create a sortable, human-friendly session identifier."""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    return f"{stamp}-{secrets.token_hex(3)}"


def _extract_title(messages: list[dict]) -> str:
    """Derive a short session title from the first user prompt."""
    for message in messages:
        if not isinstance(message, dict) or message.get("role") != "user":
            continue
        content = message.get("content")
        if isinstance(content, str) and content.strip():
            first_line = content.strip().splitlines()[0].strip()
            if first_line.startswith("[System:"):
                continue
            return first_line[:80]
        if isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and block.get("type") == "text":
                    text = str(block.get("text", "")).strip()
                    if text:
                        return text.splitlines()[0].strip()[:80]
    return "(empty session)"


def _sanitize_messages(messages: list[dict]) -> list[dict]:
    """Return a JSON-serializable, bounded copy of conversation messages."""
    bounded = messages[-MAX_STORED_MESSAGES:] if len(messages) > MAX_STORED_MESSAGES else messages
    try:
        return json.loads(json.dumps(bounded, default=str))
    except (TypeError, ValueError):
        return []


def save_session(
    session_id: str,
    messages: list[dict],
    *,
    cwd: Path | str | None = None,
    provider: str = "",
    model: str = "",
    sessions_dir: Path | None = None,
) -> Path | None:
    """Persist the current conversation session to disk."""
    if not session_id or not messages:
        return None

    directory = _resolve_sessions_dir(sessions_dir)
    path = directory / f"{session_id}.json"
    now = datetime.now(timezone.utc).isoformat()

    created_at = now
    if path.is_file():
        try:
            existing = json.loads(path.read_text(encoding="utf-8"))
            created_at = existing.get("created_at") or now
        except (OSError, json.JSONDecodeError):
            pass

    resolved_cwd = str(Path(cwd).resolve()) if cwd is not None else str(Path.cwd().resolve())
    payload = {
        "version": 1,
        "id": session_id,
        "cwd": resolved_cwd,
        "created_at": created_at,
        "updated_at": now,
        "provider": provider,
        "model": model,
        "title": _extract_title(messages),
        "message_count": len(messages),
        "messages": _sanitize_messages(messages),
    }
    try:
        atomic_write_json(path, payload, secure=True)
        return path
    except OSError:
        logger.debug("Failed to persist session %s", session_id, exc_info=True)
        return None


def load_session(session_ref: str, *, sessions_dir: Path | None = None) -> dict | None:
    """Load a session by exact path, exact ID, or unique ID prefix."""
    if not session_ref or not isinstance(session_ref, str):
        return None

    ref = session_ref.strip()
    direct_path = Path(ref).expanduser()
    if direct_path.is_file():
        return _read_session_file(direct_path)

    directory = _resolve_sessions_dir(sessions_dir)
    exact = directory / (ref if ref.endswith(".json") else f"{ref}.json")
    if exact.is_file():
        return _read_session_file(exact)

    matches = sorted(directory.glob(f"{ref}*.json"))
    if len(matches) == 1:
        return _read_session_file(matches[0])
    return None


def _read_session_file(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("messages"), list):
        return None
    return data


def list_sessions(
    *,
    cwd: Path | str | None = None,
    limit: int = 20,
    sessions_dir: Path | None = None,
) -> list[dict]:
    """List saved sessions newest-first, optionally filtered to one working directory."""
    directory = _resolve_sessions_dir(sessions_dir)
    target_cwd = str(Path(cwd).resolve()) if cwd is not None else None

    records: list[dict] = []
    for path in directory.glob("*.json"):
        data = _read_session_file(path)
        if data is None:
            continue
        if target_cwd is not None and data.get("cwd") != target_cwd:
            continue
        records.append(data)

    records.sort(key=lambda item: item.get("updated_at", ""), reverse=True)
    return records[:limit]


def latest_session_for_cwd(
    cwd: Path | str | None = None,
    *,
    sessions_dir: Path | None = None,
) -> dict | None:
    """Return the most recently updated session for the given directory."""
    sessions = list_sessions(cwd=cwd or Path.cwd(), limit=1, sessions_dir=sessions_dir)
    return sessions[0] if sessions else None
