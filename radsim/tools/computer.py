"""The `computer` tool: see and control the screen.

One call sends a batch of actions and gets back one screenshot. The
agent handler (agent_tool_handlers._handle_computer) asks the user once
per session before the first call, and again for any batch the guard
flags. Calls that reach this module another way can never pass a
flagged batch, because `approved` is not part of the tool input.
"""

import threading
import time

_session = None
_session_lock = threading.Lock()


def get_session():
    """Open the screen backend once and reuse it."""
    global _session
    with _session_lock:
        if _session is None:
            from ..computer import ComputerSession, open_backend

            _session = ComputerSession(open_backend())
        return _session


def reset_session():
    """Close the backend (used by tests and /computer off)."""
    global _session
    with _session_lock:
        if _session is not None:
            _session.close()
        _session = None


def computer(tool_input, approved=False):
    """Run one computer tool call. Never approves a flagged batch itself."""
    from ..computer import ActionError, NoBackend, parse_actions

    try:
        # Check the input before touching the screen at all.
        parse_actions(tool_input.get("actions") or [{"action": "screenshot"}])
    except ActionError as error:
        return {"success": False, "error": str(error)}
    try:
        session = get_session()
    except (NoBackend, RuntimeError, OSError) as error:
        return {"success": False, "error": f"Computer use is not available: {error}"}
    tool_input = {key: value for key, value in tool_input.items() if not key.startswith("_")}
    started = time.perf_counter()
    try:
        return session.run(tool_input, approved=approved)
    except (RuntimeError, OSError, ValueError) as error:
        return {
            "success": False,
            "error": f"Computer action failed after {(time.perf_counter() - started) * 1000:.0f} ms: {error}",
        }


def review(tool_input):
    """Ask the guard about a call without running it (for the handler)."""
    from ..computer import parse_actions
    from ..computer.guard import review_actions

    actions = parse_actions(tool_input.get("actions") or [{"action": "screenshot"}])
    title = ""
    try:
        backend = get_session().backend
        title_of = getattr(backend, "active_window_title", None)
        title = title_of() if title_of else ""
    except Exception:
        pass
    return review_actions(actions, title, tool_input.get("confirm_reason", ""))
