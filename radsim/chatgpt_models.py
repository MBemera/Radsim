"""Account model metadata for RadSim's subscription model and effort controls."""

import json
import time
from pathlib import Path

from .bounded_cache import MISSING, BoundedCache, path_signature
from .codex_transport import CodexError
from .persistence import atomic_write_json

CATALOG_TTL_SECONDS = 300
CATALOG_DISK_TTL_SECONDS = 3600
_catalog_cache = BoundedCache(max_entries=4)
# Newer Codex-only reasoning labels that RadSim does not expose as controls.
# Ignoring them avoids aborting the entire model catalogue while still failing
# closed on malformed or unrecognized payloads.
_IGNORED_CODEX_EFFORTS = frozenset({"persistent"})


def _disk_cache_path() -> Path:
    from .config import CONFIG_DIR

    return CONFIG_DIR / "cache" / "chatgpt_models.json"


def _signature_key(signature: tuple) -> list:
    return [str(part) for part in signature]


def _load_disk_catalog(signature: tuple) -> list[dict] | None:
    """Load validated model metadata from disk when auth signature and TTL match."""
    cache_path = _disk_cache_path()
    try:
        if not cache_path.is_file() or cache_path.is_symlink():
            return None
        payload = json.loads(cache_path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            return None
        if payload.get("signature") != _signature_key(signature):
            return None
        saved_wall = payload.get("saved_at")
        if not isinstance(saved_wall, (int, float)):
            return None
        if time.time() - saved_wall >= CATALOG_DISK_TTL_SECONDS:
            return None
        raw_models = payload.get("models")
        if not isinstance(raw_models, list) or not raw_models:
            return None
        models: list[dict] = []
        for item in raw_models:
            if not isinstance(item, dict) or not isinstance(item.get("model"), str):
                return None
            efforts = item.get("efforts")
            if not isinstance(efforts, list) or not all(isinstance(e, str) for e in efforts):
                return None
            models.append(
                {
                    "model": item["model"],
                    "efforts": tuple(efforts),
                    "default_effort": item.get("default_effort"),
                    "is_default": item.get("is_default") is True,
                }
            )
        return models
    except (OSError, ValueError, TypeError):
        return None


def _save_disk_catalog(signature: tuple, models: list[dict]) -> None:
    """Persist validated model metadata (no account IDs or credentials) to disk."""
    cache_path = _disk_cache_path()
    try:
        payload = {
            "signature": _signature_key(signature),
            "saved_at": time.time(),
            "models": [
                {
                    "model": item["model"],
                    "efforts": list(item["efforts"]),
                    "default_effort": item["default_effort"],
                    "is_default": item["is_default"],
                }
                for item in models
            ],
        }
        atomic_write_json(cache_path, payload, secure=True)
    except OSError:
        pass


def load_catalog(*, refresh=False) -> list[dict]:
    """Read the signed-in catalogue, caching only validated model metadata."""
    from .chatgpt_tokens import auth_file
    from .codex_auth import list_models
    from .codex_connection import open_connection

    path = auth_file()
    if not path.is_file() or path.is_symlink():
        raise CodexError("ChatGPT sign-in is required. Run: radsim login chatgpt")
    key = path_signature(path)
    cached = _catalog_cache.get(key)
    if not refresh and cached is not MISSING:
        saved_at, models = cached
        if time.monotonic() - saved_at < CATALOG_TTL_SECONDS:
            return models
    elif not refresh and cached is MISSING:
        disk_models = _load_disk_catalog(key)
        if disk_models is not None:
            _catalog_cache.set(key, (time.monotonic(), disk_models))
            return disk_models

    with open_connection() as connection:
        models = [_model_metadata(model) for model in list_models(connection)]
    _catalog_cache.set(key, (time.monotonic(), models))
    _save_disk_catalog(key, models)
    return models


def _model_metadata(model: dict) -> dict:
    """Allow only known effort values and retain no account identifiers."""
    from .config import REASONING_EFFORT_LEVELS

    supported = model.get("supportedReasoningEfforts", [])
    if not isinstance(supported, list) or len(supported) > 16:
        raise CodexError("Codex returned invalid reasoning settings.")
    efforts = []
    for entry in supported:
        effort = entry.get("reasoningEffort") if isinstance(entry, dict) else None
        if effort in _IGNORED_CODEX_EFFORTS:
            continue
        if effort not in REASONING_EFFORT_LEVELS:
            raise CodexError("Codex returned an unsupported reasoning setting.")
        if effort not in efforts:
            efforts.append(effort)
    default = model.get("defaultReasoningEffort")
    return {
        "model": model["model"],
        "efforts": tuple(efforts),
        "default_effort": default if default in efforts else next(iter(efforts), None),
        "is_default": model.get("isDefault") is True,
    }


def model_capabilities(model: str) -> dict:
    """Return available controls; unavailable metadata never enables a setting."""
    try:
        return next((item for item in load_catalog() if item["model"] == model), {})
    except (CodexError, OSError):
        return {}


def select_model(agent) -> None:
    """Choose an account model and its effort within the running RadSim session."""
    from .commands_learning import LearningCommandHandlersMixin
    from .menu import interactive_menu
    from .output import print_info

    try:
        models = load_catalog(refresh=True)
        if not models:
            raise CodexError("No ChatGPT models are available for this account.")
        current = getattr(agent.config, "model", None)
        choice = interactive_menu(
            "CHATGPT MODEL",
            [
                (item["model"], item["model"] + (" (current)" if item["model"] == current else ""))
                for item in models
            ],
        )
        if choice is None:
            return
        agent.update_config("chatgpt", None, choice)
        LearningCommandHandlersMixin()._reasoning_effort_menu(agent)
    except (CodexError, OSError) as error:
        print_info(
            str(error) if isinstance(error, CodexError) else "Could not load ChatGPT models."
        )
