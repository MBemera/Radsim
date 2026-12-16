"""Act while the model is still writing: streamed actions with safety.

The classic loop waits for the model's whole reply, then runs it. Skydive
starts acting on the first part of a reply while the rest is still being
written. ActionStream does that for RadSim:

    stream = session.open_stream(mode="fast")
    stream.feed({"action": "click", "x": 10, "y": 20})   # runs at once
    stream.feed({"action": "type", "text": "hello"})      # runs at once
    result = stream.finish()                              # settle, look

Safety is checked again for every action, on everything fed so far
(the same guard as a normal call, so "type then Enter in a mail app" is
still caught). The stream stops for good at the first action that is
blocked, needs the user's yes, or, while the user is still speaking
(partial intent), would submit or send something. Actions before that
point have run; the rest are reported as not run.
"""

import time

from . import guard as guard_module
from .actions import ActionError, parse_actions

SUBMIT_KEYS = {"Return", "KP_Enter"}
RUNNING, HELD, BLOCKED, STOPPED, STALE, FAILED = "running", "held", "blocked", "stopped", "stale", "failed"


def submits(action):
    """Would this action send or submit something (Enter, a typed newline)?"""
    if action.type == "key":
        # Super+Return is a desktop shortcut (it opens a terminal on Omarchy,
        # Hyprland and Sway), not Enter in an app, so it never sends anything.
        return bool(SUBMIT_KEYS & set(action.keys)) and "Super_L" not in action.keys
    if action.type == "type":
        return "\n" in action.text
    return False


class ActionStream:
    def __init__(self, session, mode="default", approved=False, partial_intent=False, confirm_reason=""):
        from .session import MODES

        if mode not in MODES:
            raise ValueError(f"mode must be one of {', '.join(MODES)}")
        self.session = session
        self.mode = mode
        self.approved = approved
        self.partial_intent = partial_intent
        self.confirm_reason = confirm_reason
        self.state = RUNNING
        self.reasons = []
        self.actions = []  # actions run
        self.not_run = []  # raw actions after a stop
        self.steps = []
        self.dispatch = []
        self.title = None
        self.pending = None  # (frame before, action) waiting for its between-settle
        self.early_result = None
        self.t0 = time.perf_counter()
        self.first_action_ms = None
        session._lock.acquire()
        self._open = True
        session.scaler = session._scaler_for(mode)
        session.kill_switch.arm()
        if session.last_frame is None:
            session.capture()

    # -- feeding ------------------------------------------------------------------

    def set_partial_intent(self, partial):
        self.partial_intent = partial

    def feed(self, raw):
        """Run one action now if it is safe. Returns the stream state."""
        if self.state != RUNNING:
            self.not_run.append(raw)
            return self.state
        session = self.session
        try:
            action = parse_actions([raw])[0]
            spots = [(action.x, action.y), (action.to_x, action.to_y), *action.points]
            if action.box is not None:
                spots += [action.box[:2], action.box[2:]]
            for x, y in spots:
                if x is not None and not session.scaler.in_bounds(x, y):
                    raise ActionError(f"({x},{y}) is outside the {session.scaler.image_width}x{session.scaler.image_height} screenshot")
        except ActionError as error:
            return self._stop(FAILED, [str(error)], raw)
        if not self.actions and not self.steps:
            stale = session._check_stale([action], self.mode)
            if stale is not None:
                self.early_result = stale
                return self._stop(STALE, ["the screen changed where you meant to act"], raw)
        if action.type in ("type", "key", "click", "double_click") and self.title is None:
            get_title = getattr(session.backend, "active_window_title", None)
            self.title = get_title() if get_title else ""
        review = guard_module.review_actions(self.actions + [action], self.title or "", self.confirm_reason)
        if review.decision == guard_module.BLOCK:
            return self._stop(BLOCKED, review.reasons, raw)
        if review.decision == guard_module.CONFIRM and (not self.approved or self.partial_intent):
            return self._stop(HELD, review.reasons, raw)
        if self.partial_intent and submits(action):
            return self._stop(HELD, ["Waiting for you to finish before sending or submitting"], raw)
        try:
            self._run_one(action)
        except guard_module.StopRequested as stop:
            return self._stop(STOPPED, [str(stop)], raw)
        except ActionError as error:  # a named control was not found
            return self._stop(FAILED, [str(error)], raw)
        return self.state

    def _run_one(self, action):
        session = self.session
        from .session import BETWEEN_CHANGE_MS, MODES, VISIBLE_EFFECT

        if self.pending is not None and action.type not in ("type", "key", "wait"):
            before, _ = self.pending
            frame, changed, waited = session.settle(
                self.mode, expect_change=True, change_ms=BETWEEN_CHANGE_MS, before=before,
                still_ms=MODES[self.mode]["between_still_ms"],
            )
            if self.steps:
                self.steps[-1]["settle_ms"] = round(waited, 1)
                self.steps[-1]["changed"] = changed
        self.pending = None
        session.kill_switch.check()
        session.budget.take(1)
        if action.type == "type":
            prepare = getattr(session.backend, "prepare_text", None)
            if prepare:
                prepare(action.text)
        before = session.last_frame
        start = time.perf_counter()
        if self.first_action_ms is None:
            self.first_action_ms = round((start - self.t0) * 1000, 1)
        session._do(action)
        dispatch_ms = (time.perf_counter() - start) * 1000
        step = {"action": action.describe(), "dispatch_ms": round(dispatch_ms, 2)}
        if action.target:
            step["found"] = action.found
            step["find_ms"] = action.find_ms
        if action.type == "open_app":
            step["opened"] = action.found
        if session.targets is not None and action.type not in ("move", "note", "clear_notes"):
            session.targets.forget()  # the screen may change now
        if action.type == "cursor_position":
            px, py = session.backend.pointer()
            step["position"] = list(session.scaler.to_image(px, py))
        self.steps.append(step)
        self.dispatch.append(round(dispatch_ms, 2))
        self.actions.append(action)
        if action.type in VISIBLE_EFFECT:
            self.pending = (before, action)

    def _stop(self, state, reasons, raw):
        self.state = state
        self.reasons = reasons
        self.not_run.append(raw)
        return state

    # -- finishing ----------------------------------------------------------------

    def finish(self, screenshot="auto", settle="auto"):
        """Settle, look and report, as a normal computer call does."""
        session = self.session
        try:
            if self.early_result is not None:
                return dict(self.early_result, streamed=True, not_run=len(self.not_run))
            record = {
                "backend": session.backend.name,
                "mode": self.mode,
                "actions": [a.describe() for a in self.actions],
                "window": (self.title or "")[:80],
                "decision": self.state,
                "reasons": self.reasons,
                "streamed": True,
            }
            try:
                session.kill_switch.check()
            except guard_module.StopRequested as stop:
                self.state, self.reasons = STOPPED, [str(stop)]
            timings = {"actions": self.dispatch, "first_action_ms": self.first_action_ms}
            result = session._finish_batch(
                self.actions or parse_actions([{"action": "screenshot"}]), self.steps, self.mode, settle,
                screenshot, None, record, self.t0, timings,
            )
            result["streamed"] = True
            if self.state != RUNNING:
                result["success"] = False
                result["not_run"] = len(self.not_run)
                key = {HELD: "needs_approval", BLOCKED: "blocked", STOPPED: "stopped", FAILED: "invalid"}[self.state]
                result[key] = True
                result["reasons"] = self.reasons
                prefix = {
                    HELD: "PAUSED before an action that needs the user's yes",
                    BLOCKED: "BLOCKED",
                    STOPPED: "STOPPED by the user. Do not continue; ask the user",
                    FAILED: "Invalid action",
                }[self.state]
                result["error"] = f"{prefix}: {'; '.join(self.reasons)}. {len(self.actions)} action(s) ran, {len(self.not_run)} did not."
            return result
        finally:
            self.close()

    def close(self):
        if self._open:
            self._open = False
            self.session._lock.release()
