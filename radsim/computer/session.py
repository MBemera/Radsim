"""One computer-use session: run a batch of actions, wait, look.

The loop is the part that decides speed. For each call:

1. Check the batch with the guard (block, ask, or go).
2. Send each action. Between actions, wait only as long as the screen
   is still changing (settle), never a fixed sleep.
3. After the last action, settle again, capture once, and return a
   scaled screenshot only if the screen changed since the model last
   saw it.

Timings for every phase are returned, so speed can be measured on any
machine.
"""

import base64
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from . import guard as guard_module
from .actions import ActionError, Scaler, parse_actions
from .frames import crop

MODES = {
    # max_side: longest side of the screenshot sent to the model.
    # still_ms: the screen must be unchanged this long to count as done.
    # between_still_ms: the same, between two actions in one call.
    # change_ms: how long to wait for an action to show any effect.
    # max_ms: give up waiting for stillness (video, animations).
    "default": {
        "max_side": 1280, "format": "png", "poll_ms": 3, "still_ms": 40, "between_still_ms": 15,
        "change_ms": 350, "max_ms": 3000,
    },
    "fast": {
        "max_side": 1024, "format": "png", "poll_ms": 2, "still_ms": 25, "between_still_ms": 8,
        "change_ms": 200, "max_ms": 2000,
    },
}
TINY_CHANGE_PIXELS = 400
STALE_MARGIN_PX = 24  # a change this close to a click point makes the view stale
# Delta frames (live mode): when only part of the screen changed, send that
# part instead of the whole screen, like a video stream sends changed blocks.
DELTA_MAX_SHARE = 0.3  # send a full frame when more than this share changed
DELTA_PAD_PX = 12  # margin around the changed area, in screen pixels
MAX_STILL_BOOST_MS = 200
BETWEEN_CHANGE_MS = 120  # how long to wait for a reaction between actions
CLICK_KINDS = {"click": (1, 1), "double_click": (1, 2), "triple_click": (1, 3), "right_click": (3, 1), "middle_click": (2, 1)}
VISIBLE_EFFECT = {"click", "double_click", "triple_click", "right_click", "middle_click", "type", "key", "scroll", "drag", "mouse_up", "path", "open_app"}
NOTE_OFFSET = (18, -12)  # a note given a target sits just right of it


def _tiny_change(box):
    """A blinking caret or a small spinner should not count as 'still busy'."""
    if box is None:
        return True
    width, height = box[2] - box[0], box[3] - box[1]
    return width <= 4 or width * height <= TINY_CHANGE_PIXELS


class ComputerSession:
    """Owns a backend, the last frame the model saw, and the safety state."""

    def __init__(self, backend, audit_path=guard_module.AUDIT_FILE, stop_file=guard_module.STOP_FILE, max_actions=None, targets=None):
        self.backend = backend
        self.targets = targets  # TargetFinder for click-by-name (made on first use)
        self.kill_switch = guard_module.KillSwitch(backend, stop_file=stop_file)
        self.budget = guard_module.ActionBudget(max_actions or guard_module.DEFAULT_MAX_ACTIONS_PER_SESSION)
        self.audit_path = audit_path
        self.last_frame = None  # last frame captured
        self.seen_frame = None  # last frame the model was shown
        self.note_areas = []  # where RadSim drew or took away notes since then
        self.scaler = None
        self.still_boost_ms = 0  # learned extra quiet time for slow-painting apps
        self.late_changes = 0
        self.settled_frame = None  # frame our last settle ended on
        self.view = None  # LiveView, when live watching is on
        # Recent pointer spots: some Wayland compositors draw the pointer
        # into captures, and a moving pointer is not a change on screen.
        self.pointer_spots = []
        self._encoder = None  # thread pool for encoding ahead (live mode)
        self._encodes = {}  # id(frame) -> (frame, max_side, format, future)
        self._lock = threading.Lock()
        self.notes = None  # the notes layer (overlay.py), opened on first note
        self.notes_error = None
        self.delta_frames = False  # live mode turns this on (see LiveAgent)
        self.force_keyframe = False  # the next screenshot must be a full one

    def _ignore(self):
        areas = list(self.note_areas)  # RadSim's own notes are not a change
        if self.notes is not None:
            # A note with a time limit can go away at any moment.
            areas += [area for area in self.notes.board.timed_areas() if area is not None]
        if getattr(self.backend, "capture_has_cursor", False):
            areas += [(x - 16, y - 16, x + 64, y + 64) for x, y in self.pointer_spots]
        return areas

    def _mark_note_area(self, note):
        from .overlay import note_area

        if note is None:
            return
        area = note_area(note, getattr(self.backend, "width", None), getattr(self.backend, "height", None))
        if area is not None:
            self.note_areas.append(area)

    def _note_pointer(self, x, y):
        self.kill_switch.note_pointer(x, y)
        spot = (int(x), int(y))
        if spot not in self.pointer_spots:
            self.pointer_spots = (self.pointer_spots + [spot])[-4:]

    def _box(self, frame, other):
        return None if frame.same_as(other) else frame.changed_box(other, self._ignore())

    # -- live watching ---------------------------------------------------------

    def start_live_view(self):
        """Watch the screen continuously (see live_view.py). Returns True if on."""
        if self.view is not None:
            return True
        opener = getattr(self.backend, "open_watcher", None)
        if opener is None:
            return False
        from .live_view import LiveView

        self.view = LiveView(opener(), by_damage=getattr(self.backend, "watch_by_damage", False), ignore=self._ignore)
        return True

    def stop_live_view(self):
        if self.view is not None:
            self.view.close()
            self.view = None

    # -- looking ---------------------------------------------------------------

    def _scaler_for(self, mode):
        """Coordinates always refer to the last screenshot the model saw."""
        if self.scaler is not None:
            return self.scaler
        settings = MODES[mode]
        ratio = min(1.0, settings["max_side"] / max(self.backend.width, self.backend.height))
        return Scaler(self.backend.width, self.backend.height, round(self.backend.width * ratio), round(self.backend.height * ratio))

    def capture(self):
        if self.view is not None and not self.view.by_damage:
            frame = self.view.fresh()
        else:
            frame = self.backend.capture()  # on Wayland a real copy is the truth
        self.last_frame = frame
        return frame

    def _still_ms(self, settings, still_ms=None):
        """How long the screen must stay unchanged before we call it still.

        A stream that sends frames only when the screen changes (the portal)
        can send them further apart than the mode's quiet window on a slow
        desktop. Never wait less than one and a half of those gaps.
        """
        still = (still_ms or settings["still_ms"]) + self.still_boost_ms
        gap = getattr(self.backend, "frame_gap_ms", 0)
        if not isinstance(gap, (int, float)):
            gap = 0
        return max(still, min(1.5 * gap, MAX_STILL_BOOST_MS))

    def settle(self, mode, expect_change, change_ms=None, before=None, still_ms=None, encode_ahead=False):
        """Wait until the screen stops changing. Returns (frame, changed, waited_ms)."""
        if self.view is not None:
            return self._settle_live(mode, expect_change, change_ms, before, still_ms, encode_ahead)
        settings = MODES[mode]
        poll = settings["poll_ms"] / 1000
        start = time.perf_counter()
        deadline = start + settings["max_ms"] / 1000
        change_deadline = start + (settings["change_ms"] if change_ms is None else change_ms) / 1000
        previous = before if before is not None else self.last_frame
        frame = self.capture()
        changed = not frame.same_as(previous)
        if not changed and expect_change:
            while time.perf_counter() < change_deadline:
                time.sleep(poll)
                frame = self.capture()
                if not frame.same_as(previous):
                    changed = True
                    break
        if not changed:
            return frame, False, (time.perf_counter() - start) * 1000
        quiet_since = time.perf_counter()
        while time.perf_counter() < deadline:
            time.sleep(poll)
            newer = self.capture()
            if not _tiny_change(self._box(newer, frame)):
                quiet_since = time.perf_counter()
            frame = newer
            if (time.perf_counter() - quiet_since) * 1000 >= self._still_ms(settings, still_ms):
                break
        return frame, True, (time.perf_counter() - start) * 1000

    def _encode_ahead(self, frame, mode):
        """Start encoding a frame that will probably be the final one.

        While we wait to be sure the screen is still, the picture is
        already being made. If the screen changes again we throw it away.
        """
        if self._encoder is None:
            self._encoder = ThreadPoolExecutor(max_workers=2, thread_name_prefix="radsim-encode")
        settings = MODES[mode]
        key = id(frame)
        if key not in self._encodes:
            future = self._encoder.submit(frame.encode, max_side=settings["max_side"], image_format=settings["format"])
            self._encodes = {key: (frame, settings["max_side"], settings["format"], future)}

    def _encode(self, frame, max_side, image_format):
        job = self._encodes.get(id(frame))
        if job is not None and job[0] is frame and job[1] == max_side and job[2] == image_format:
            return job[3].result()
        return frame.encode(max_side=max_side, image_format=image_format)

    def _settle_live(self, mode, expect_change, change_ms, before, still_ms, encode_ahead=False):
        """Same rules as settle(), but the live view does the watching:
        no screenshots are taken in a loop, we just wait on its news."""
        settings = MODES[mode]
        view = self.view
        start = time.perf_counter()
        deadline = start + settings["max_ms"] / 1000
        previous = before if before is not None else self.last_frame
        wait = ((settings["change_ms"] if change_ms is None else change_ms) / 1000) if expect_change else 0
        frame, changed = view.wait_change(previous, wait)
        if changed:
            still = self._still_ms(settings, still_ms) / 1000
            while True:
                candidate = view.latest()
                if encode_ahead:
                    self._encode_ahead(candidate, mode)
                frame = view.wait_still(still, deadline)
                if frame is candidate or time.perf_counter() >= deadline:
                    break
        else:
            frame = view.fresh(after=start)
            changed = not frame.same_as(previous)
        if encode_ahead:
            self._encode_ahead(frame, mode)
        if view.by_damage:
            # Damage can arrive between two copies and be missed, so the
            # view is a signal, not the truth: confirm with one real copy
            # (one refresh, ~16 ms). If it differs, keep waiting.
            for _ in range(3):
                truth = self.backend.capture()
                box = self._box(truth, frame)
                if box is None:
                    break
                if not truth.same_as(previous):
                    changed = True
                frame = truth
                if _tiny_change(box) or time.perf_counter() >= deadline:
                    break
                still = self._still_ms(settings, still_ms) / 1000
                view.wait_still(still, deadline)
        self.last_frame = frame
        return frame, changed, (time.perf_counter() - start) * 1000

    def _delta_box(self, frame):
        """In delta mode: the changed area to send (frame pixels), "same", or None for a full frame."""
        seen = self.seen_frame
        if not self.delta_frames or self.force_keyframe or seen is None or self.scaler is None:
            return None
        if (seen.width, seen.height) != (frame.width, frame.height):
            return None
        if frame.same_as(seen):
            return "same"
        box = frame.changed_box(seen)  # no areas left out: the crop must hold every changed pixel
        if box is None:
            return "same"
        left, top, right, bottom = box
        left, top = max(0, left - DELTA_PAD_PX), max(0, top - DELTA_PAD_PX)
        right, bottom = min(frame.width, right + DELTA_PAD_PX), min(frame.height, bottom + DELTA_PAD_PX)
        if (right - left) * (bottom - top) > DELTA_MAX_SHARE * frame.width * frame.height:
            return None
        return left, top, right, bottom

    def screenshot_payload(self, frame, mode, zoom=None, delta=None):
        settings = MODES[mode]
        start = time.perf_counter()
        if delta is not None:
            # Same scale as the full screenshot, so a crop pixel is a screenshot pixel.
            scale = self.scaler.image_width / frame.width
            part = crop(frame, delta)
            side = max(1, round(max(part.width, part.height) * scale))
            data, media_type, width, height = part.encode(max_side=side, image_format=settings["format"])
            left, top, right, bottom = delta
            info = {"delta_box": [int(left * scale), int(top * scale), round(right * scale), round(bottom * scale)]}
            self.seen_frame = frame
            self.note_areas = []
        elif zoom is not None:
            # Frames can be bigger than the input space (Retina), so map
            # image coordinates to frame pixels, not to input points.
            fx = frame.width / self.scaler.image_width
            fy = frame.height / self.scaler.image_height
            box = (int(zoom[0] * fx), int(zoom[1] * fy), int(zoom[2] * fx) + 1, int(zoom[3] * fy) + 1)
            part = crop(frame, box)
            data, media_type, width, height = part.encode(max_side=settings["max_side"], image_format=settings["format"])
            info = {"zoom": list(zoom), "zoom_size": [width, height]}
        else:
            data, media_type, width, height = self._encode(frame, settings["max_side"], settings["format"])
            self.scaler = Scaler(self.backend.width, self.backend.height, width, height)
            self.seen_frame = frame
            self.note_areas = []
            self.force_keyframe = False
            info = {}
        info["encode_ms"] = round((time.perf_counter() - start) * 1000, 1)
        info["image_size"] = [width, height]
        info["image_bytes"] = len(data)
        return {"media_type": media_type, "data": base64.b64encode(data).decode("ascii")}, info

    # -- acting ---------------------------------------------------------------

    def _point(self, action):
        if action.target:
            return self._resolve(action)
        x, y = self.scaler.to_screen(action.x, action.y)
        return x, y

    def _resolve(self, action):
        """Find a named control on screen (see a11y.py). No model is asked."""
        from .a11y import TargetError, TargetFinder

        if self.targets is None:
            self.targets = TargetFinder()
        key = self.view.seq if self.view is not None else None
        to_input = getattr(self.backend, "layout_to_input", None)
        started = time.perf_counter()
        try:
            element = self.targets.find(action.target, action.role, action.nth, screen_key=key)
        except TargetError as error:
            seen = []
            for candidate in error.candidates[:6]:
                x, y = candidate.center()
                if to_input is not None:
                    x, y = to_input(x, y)
                seen.append(f"{candidate.describe()} at {list(self.scaler.to_image(x, y))}")
            hint = f" Close matches (screenshot coordinates): {'; '.join(seen)}." if seen else ""
            raise ActionError(f"{error}.{hint} Nothing more was done.") from None
        x, y = element.center()
        if to_input is not None:
            x, y = to_input(x, y)
        action.screen = (x, y)
        action.found = element.describe()
        action.find_ms = round((time.perf_counter() - started) * 1000, 2)
        return x, y

    def _do(self, action):
        backend = self.backend
        kind = action.type
        if kind in CLICK_KINDS:
            button, count = CLICK_KINDS[kind]
            x, y = self._point(action)
            backend.click(x, y, button=button, count=count)
            self._note_pointer(x, y)
        elif kind == "move":
            x, y = self._point(action)
            backend.move(x, y)
            self._note_pointer(x, y)
        elif kind == "drag":
            x, y = self._point(action)
            tx, ty = self.scaler.to_screen(action.to_x, action.to_y)
            backend.move(x, y)
            backend.button(1, True)
            steps = 12
            for step in range(1, steps + 1):
                backend.move(x + (tx - x) * step // steps, y + (ty - y) * step // steps)
                time.sleep(0.002)
            backend.button(1, False)
            self._note_pointer(tx, ty)
        elif kind in ("mouse_down", "mouse_up"):
            if action.x is not None:
                x, y = self._point(action)
                backend.move(x, y)
                self._note_pointer(x, y)
            backend.button(action.button, kind == "mouse_down")
        elif kind == "scroll":
            if action.x is not None:
                x, y = self._point(action)
            else:
                x, y = backend.pointer()
            backend.scroll(x, y, dx=action.dx, dy=action.dy)
            self._note_pointer(x, y)
        elif kind == "type":
            backend.type_text(action.text)
        elif kind == "key":
            backend.key_combo([backend.keysym(name) for name in action.keys])
        elif kind == "wait":
            time.sleep(action.ms / 1000)
        elif kind == "path":
            points = [self.scaler.to_screen(x, y) for x, y in action.points]
            backend.move(*points[0])
            backend.button(1, True)
            pause = action.ms / 1000 / max(1, len(points) - 1)
            for x, y in points[1:]:
                backend.move(x, y)
                time.sleep(pause or 0.002)
            backend.button(1, False)
            self._note_pointer(*points[-1])
        elif kind == "open_app":
            from .apps import AppError, open_app

            try:
                action.found = open_app(action.app)
            except (AppError, OSError) as error:
                raise ActionError(f"open_app: {error}") from None
        elif kind == "note":
            from .overlay import OverlayUnavailable

            try:
                self._note(action)
            except OverlayUnavailable as error:
                raise ActionError(f"note: {error}. Tell the user in your reply instead.") from None
        elif kind == "clear_notes":
            self.take_notes(action.note_ids)
        # screenshot and cursor_position act in run()

    def notes_layer(self):
        """The notes layer, opened once. Raises OverlayUnavailable."""
        from .overlay import OverlayUnavailable, open_overlay

        if self.notes is None:
            if self.notes_error:
                raise OverlayUnavailable(self.notes_error)
            try:
                self.notes = open_overlay(getattr(self.backend, "name", None))
            except OverlayUnavailable as error:
                self.notes_error = str(error)
                raise
        return self.notes

    def _note(self, action):
        from .overlay import Note

        to_screen = self.scaler.to_screen
        x = y = None
        if action.target:
            cx, cy = self._resolve(action)
            x, y = cx + NOTE_OFFSET[0], cy + NOTE_OFFSET[1]
        elif action.x is not None:
            x, y = to_screen(action.x, action.y)
        box = None
        if action.box is not None:
            box = (*to_screen(action.box[0], action.box[1]), *to_screen(action.box[2], action.box[3]))
        note = Note(
            id=action.note_id, text=action.text, x=x, y=y,
            points=[to_screen(px, py) for px, py in action.points], box=box,
            color=action.color, size=action.size,
            until=time.monotonic() + action.seconds if action.seconds else None,
        )
        self.put_note(note)

    def put_note(self, note):
        """Show or update a note. Raises OverlayUnavailable."""
        layer = self.notes_layer()
        self._mark_note_area(layer.board.notes.get(note.id))
        self._mark_note_area(note)
        layer.set(note)

    def take_notes(self, ids=None):
        """Take notes away (all when ids is empty). Returns how many."""
        if self.notes is None:
            return 0
        for note_id in ids or list(self.notes.board.notes):
            self._mark_note_area(self.notes.board.notes.get(note_id))
        return self.notes.remove(ids)

    def open_stream(self, mode="default", approved=False, partial_intent=False, confirm_reason=""):
        """Run actions one by one as the model writes them (see streaming.py)."""
        from .streaming import ActionStream

        return ActionStream(self, mode, approved, partial_intent, confirm_reason)

    def run(self, tool_input, approved=False):
        """Run one tool call. approved=True only after the person said yes."""
        with self._lock:
            return self._run(tool_input, approved)

    def _run(self, tool_input, approved):
        t0 = time.perf_counter()
        mode = tool_input.get("mode", "default")
        if mode not in MODES:
            return {"success": False, "error": f"mode must be one of {', '.join(MODES)}"}
        settle_policy = tool_input.get("settle", "auto")
        want_shot = tool_input.get("screenshot", "auto")
        try:
            actions = parse_actions(tool_input.get("actions") or [{"action": "screenshot"}])
            zoom = tool_input.get("zoom")
            if zoom is not None and (not isinstance(zoom, list) or len(zoom) != 4):
                raise ActionError("zoom must be [x1, y1, x2, y2] in screenshot coordinates")
        except ActionError as error:
            return {"success": False, "error": str(error)}

        self.scaler = self._scaler_for(mode)
        for index, action in enumerate(actions):
            spots = [(action.x, action.y), (action.to_x, action.to_y), *action.points]
            if action.box is not None:
                spots += [action.box[:2], action.box[2:]]
            for x, y in spots:
                if x is not None and not self.scaler.in_bounds(x, y):
                    return {
                        "success": False,
                        "error": f"Action {index}: ({x},{y}) is outside the {self.scaler.image_width}x{self.scaler.image_height} screenshot",
                    }

        stale = self._check_stale(actions, mode)
        if stale is not None:
            return stale

        title = ""
        get_title = getattr(self.backend, "active_window_title", None)
        if get_title is not None and any(a.type in ("type", "key", "click", "double_click") for a in actions):
            title = get_title()
        review = guard_module.review_actions(actions, title, tool_input.get("confirm_reason", ""))
        record = {
            "backend": self.backend.name,
            "mode": mode,
            "actions": [a.describe() for a in actions],
            "window": title[:80],
            "decision": review.decision,
            "reasons": review.reasons,
        }
        if review.decision == guard_module.BLOCK:
            guard_module.audit(dict(record, outcome="blocked"), self.audit_path)
            return {"success": False, "blocked": True, "error": "BLOCKED: " + "; ".join(review.reasons)}
        if review.decision == guard_module.CONFIRM and not approved:
            guard_module.audit(dict(record, outcome="needs_approval"), self.audit_path)
            return {
                "success": False,
                "needs_approval": True,
                "reasons": review.reasons,
                "error": "This step needs the user's yes first: " + "; ".join(review.reasons),
            }

        timings = {"actions": []}
        steps = []
        try:
            self.kill_switch.arm()
            self.budget.take(len(actions))
            if self.last_frame is None:
                self.capture()
            prepare = getattr(self.backend, "prepare_text", None)
            text = "".join(a.text for a in actions if a.type == "type")
            if prepare is not None and text:
                prepare(text)
            for index, action in enumerate(actions):
                self.kill_switch.check()
                before = self.last_frame
                start = time.perf_counter()
                self._do(action)
                dispatch_ms = (time.perf_counter() - start) * 1000
                step = {"action": action.describe(), "dispatch_ms": round(dispatch_ms, 2)}
                if action.target:
                    step["found"] = action.found
                    step["find_ms"] = action.find_ms
                    if action.screen is not None:
                        step["at"] = list(self.scaler.to_image(*action.screen))
                if action.type == "open_app":
                    step["opened"] = action.found
                if self.targets is not None and action.type not in ("move", "note", "clear_notes"):
                    self.targets.forget()  # the screen may change now
                if action.type == "cursor_position":
                    px, py = self.backend.pointer()
                    step["position"] = list(self.scaler.to_image(px, py))
                last = index == len(actions) - 1
                needs_settle = (
                    not last
                    and settle_policy != "none"
                    and (settle_policy == "always" or action.type in VISIBLE_EFFECT)
                    and actions[index + 1].type not in ("type", "key", "wait")
                )
                if needs_settle:
                    frame, changed, waited = self.settle(
                        mode, expect_change=True, change_ms=BETWEEN_CHANGE_MS, before=before,
                        still_ms=MODES[mode]["between_still_ms"],
                    )
                    step["settle_ms"] = round(waited, 1)
                    step["changed"] = changed
                steps.append(step)
                timings["actions"].append(round(dispatch_ms, 2))
            self.kill_switch.check()
        except guard_module.StopRequested as stop:
            guard_module.audit(dict(record, outcome="stopped", done=len(steps)), self.audit_path)
            return {"success": False, "stopped": True, "error": f"STOPPED: {stop}. Do not continue; ask the user.", "steps": steps}
        except ActionError as error:  # a named control was not found mid-batch
            guard_module.audit(dict(record, outcome="not found", done=len(steps)), self.audit_path)
            return {"success": False, "error": str(error), "steps": steps}

        return self._finish_batch(actions, steps, mode, settle_policy, want_shot, zoom, record, t0, timings)

    def _finish_batch(self, actions, steps, mode, settle_policy, want_shot, zoom, record, t0, timings):
        """Settle once, look once, and build the result (shared with streaming)."""
        self.backend.sync() if hasattr(self.backend, "sync") else None
        acted = any(a.type not in ("screenshot", "cursor_position", "wait") for a in actions)
        expect = acted and settle_policy != "none" and any(a.type in VISIBLE_EFFECT for a in actions)
        capture_start = time.perf_counter()
        if acted and settle_policy != "none":
            frame, changed, waited = self.settle(mode, expect_change=expect, encode_ahead=want_shot != "never" and zoom is None)
            timings["settle_ms"] = round(waited, 1)
            if self.still_boost_ms:
                timings["learned_extra_wait_ms"] = round(self.still_boost_ms, 1)
        else:
            frame = self.capture()
            changed = not frame.same_as(self.seen_frame)
            timings["capture_ms"] = round((time.perf_counter() - capture_start) * 1000, 1)

        self.settled_frame = frame if acted and settle_policy != "none" and zoom is None else None
        result = {"success": True, "steps": steps, "screen_changed": changed}
        new_for_model = not frame.same_as(self.seen_frame)
        wants_look = want_shot == "always" or zoom is not None or (want_shot == "auto" and new_for_model) or any(a.type == "screenshot" for a in actions)
        delta = self._delta_box(frame) if wants_look and zoom is None else None
        if delta == "same":
            # Delta mode: the model already has this exact picture.
            result["note"] = "Screen unchanged since your last screenshot; none attached."
            result["unchanged"] = True
        elif delta is not None:
            payload, info = self.screenshot_payload(frame, mode, delta=delta)
            result["_image"] = payload
            result["delta_box"] = info["delta_box"]
            timings.update(info)
            x1, y1, x2, y2 = info["delta_box"]
            result["note"] = (
                f"Only the changed part of the screen is attached: the area from ({x1},{y1}) to ({x2},{y2}) "
                "of your last full screenshot, at the same scale. Everything outside it is unchanged. "
                "Keep using full-screenshot coordinates."
            )
        elif wants_look:
            if self.seen_frame is not None and zoom is None:
                box = self._box(frame, self.seen_frame)
                if box is not None:
                    fx = self.scaler.image_width / frame.width
                    fy = self.scaler.image_height / frame.height
                    result["changed_box"] = [int(box[0] * fx), int(box[1] * fy), round(box[2] * fx), round(box[3] * fy)]
            payload, info = self.screenshot_payload(frame, mode, zoom=zoom)
            result["_image"] = payload
            timings.update(info)
            result["note"] = (
                f"Screenshot attached ({info['image_size'][0]}x{info['image_size'][1]}). "
                "Use coordinates in this image for the next actions."
            )
        else:
            result["note"] = "Screen unchanged since your last screenshot; none attached." if not new_for_model else "No screenshot requested."
        timings["total_ms"] = round((time.perf_counter() - t0) * 1000, 1)
        result["timings"] = timings
        guard_module.audit(dict(record, outcome="done", total_ms=timings["total_ms"]), self.audit_path)
        return result

    def _check_stale(self, actions, mode):
        """Refuse to click on a picture that is out of date.

        If the screen changed since the model's last screenshot, near a
        point it now wants to click, the model is acting on an old view.
        Return a fresh screenshot instead of acting. When the change came
        right after our own settle, the app paints later than we waited,
        so wait a little longer from now on (learned per session).
        """
        if self.seen_frame is None:
            return None
        points = []
        for action in actions:
            if action.type in ("click", "double_click", "triple_click", "right_click", "middle_click", "drag", "mouse_down", "scroll") and action.x is not None:
                points.append((action.x, action.y))
        frame = self.capture()
        # Learn: did the screen change after our last settle said it was
        # done? Then this app paints later than we waited.
        if self.settled_frame is not None:
            late = self._box(frame, self.settled_frame)
            if late is not None and not _tiny_change(late):
                self.late_changes += 1
                # Learn fast: one miss is enough to cover a second paint
                # up to 2.5x the quiet time; another miss doubles it.
                first = round(1.5 * MODES[mode]["still_ms"])
                self.still_boost_ms = min(MAX_STILL_BOOST_MS, max(first, self.still_boost_ms * 2))
            elif self.still_boost_ms:
                self.still_boost_ms = max(0, self.still_boost_ms - 0.5)  # forget slowly
            self.settled_frame = None
        if frame.same_as(self.seen_frame):
            return None
        box = self._box(frame, self.seen_frame)
        if _tiny_change(box) or not points:
            return None
        fx = frame.width / self.scaler.image_width
        fy = frame.height / self.scaler.image_height
        left, top, right, bottom = box
        hit = any(
            left - STALE_MARGIN_PX <= x * fx <= right + STALE_MARGIN_PX and top - STALE_MARGIN_PX <= y * fy <= bottom + STALE_MARGIN_PX
            for x, y in points
        )
        if not hit:
            return None
        # The app may still be painting: let it finish before we show it,
        # so the fresh view is the final one, not a half-drawn one.
        started = time.perf_counter()
        frame, _, _ = self.settle(mode, expect_change=False, before=frame)
        self.settled_frame = frame
        payload, info = self.screenshot_payload(frame, mode)
        info = dict(info, total_ms=round((time.perf_counter() - started) * 1000, 1))
        return {
            "success": False,
            "stale": True,
            "error": "The screen changed where you meant to act since your last screenshot. Nothing was done. Look at the new screenshot and try again.",
            "changed_box": [int(left / fx), int(top / fy), round(right / fx), round(bottom / fy)],
            "_image": payload,
            "timings": info,
        }

    def close(self):
        self.stop_live_view()
        if self.targets is not None:
            self.targets.close()
        if self._encoder is not None:
            self._encoder.shutdown(wait=False)
        close = getattr(self.backend, "close", None)
        if close:
            close()
