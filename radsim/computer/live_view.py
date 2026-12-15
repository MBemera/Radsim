"""Live view: watch the screen all the time, like a video feed.

Skydive streams live video of the desktop into the model, so it always
knows what the screen looks like now. RadSim does the same on your own
machine: a background thread keeps the newest frame, and a log of what
changed and when.

- On Wayland (Hyprland, Sway) the compositor tells us when and where
  the screen changes (screencopy with damage). Nothing is copied while
  the screen is still, so watching costs almost nothing.
- On X11 we poll with MIT-SHM (about 2 ms per frame) every few ms.

The session asks the view "has it changed since my action?" and "has it
been still for N ms?" instead of taking new screenshots in a loop.
The view uses its own connection, so watching never blocks acting.
"""

import threading
import time
from collections import deque

TINY_CHANGE_PIXELS = 400
DAMAGE_GRACE_S = 0.02


def tiny_change(box):
    """A blinking caret or a small spinner is not 'still busy'."""
    if box is None:
        return True
    width, height = box[2] - box[0], box[3] - box[1]
    return width <= 4 or width * height <= TINY_CHANGE_PIXELS


class LiveView:
    """Newest frame, change log and keyframes, kept up to date by a thread."""

    def __init__(self, watcher, by_damage=False, poll_ms=4, keep_changes=512, keep_keyframes=8, keyframe_gap_s=1.0,
                 ignore=None):
        self.watcher = watcher
        self.ignore = ignore or (lambda: ())  # boxes to leave out (the pointer)
        self.by_damage = by_damage
        self.poll = poll_ms / 1000
        self.cond = threading.Condition()
        now = time.perf_counter()
        self.frame = watcher.capture()
        self.frame_time = now  # when the newest frame was taken
        self.seq = 0  # goes up on every real change
        self.last_change = now  # last change that is not tiny
        self.changes = deque(maxlen=keep_changes)  # (time, seq, box, tiny)
        self.keyframes = deque(maxlen=keep_keyframes)  # (time, seq, frame)
        self.keyframes.append((now, 0, self.frame))
        self.keyframe_gap = keyframe_gap_s
        self.frames_seen = 0
        self.error = None
        self._running = True
        self._thread = threading.Thread(target=self._loop, name="radsim-live-view", daemon=True)
        self._thread.start()

    # -- the watcher thread -------------------------------------------------------

    def _grab(self):
        if self.by_damage:
            # Blocks until the compositor reports damage (or timeout).
            got = self.watcher.capture(wait_for_damage=True, timeout=1.0)
            return None if got is None else got[0]
        frame = self.watcher.capture()
        return frame

    def _loop(self):
        while self._running:
            try:
                taken = time.perf_counter()
                frame = self._grab()
            except Exception as error:  # noqa: BLE001 - reported to the session
                with self.cond:
                    self.error = error
                    self._running = False
                    self.cond.notify_all()
                return
            now = time.perf_counter()
            if self.by_damage:
                # The request waited for the change, so the frame is from now.
                taken = now
            with self.cond:
                if frame is None:
                    # Damage mode: nothing changed, the frame we have is current.
                    self.frame_time = now
                    self.cond.notify_all()
                    continue
                self.frames_seen += 1
                if frame.same_as(self.frame):
                    self.frame_time = taken
                else:
                    box = frame.changed_box(self.frame, self.ignore())
                    small = tiny_change(box)
                    self.frame = frame
                    self.frame_time = taken
                    self.seq += 1
                    if not small:
                        self.last_change = taken
                    self.changes.append((taken, self.seq, box, small))
                    if not small and taken - self.keyframes[-1][0] >= self.keyframe_gap:
                        self.keyframes.append((taken, self.seq, frame))
                self.cond.notify_all()
            if not self.by_damage:
                time.sleep(self.poll)

    # -- asking the view ------------------------------------------------------------

    def _raise_if_dead(self):
        if self.error is not None:
            raise RuntimeError(f"Live view stopped: {self.error}")

    def latest(self):
        with self.cond:
            self._raise_if_dead()
            return self.frame

    def fresh(self, after=None, timeout=0.1):
        """A frame taken after `after` (default: now).

        Polling: wait for the next grab. Damage: a frame we already have
        is current unless damage is on its way, so wait one round at most.
        """
        after = time.perf_counter() if after is None else after
        if self.by_damage:
            # Damage comes within about one screen refresh of a change.
            timeout = min(timeout, DAMAGE_GRACE_S)
            with self.cond:
                seq = self.seq
                deadline = max(after, time.perf_counter()) + timeout
                while self.seq == seq and time.perf_counter() < deadline:
                    self._raise_if_dead()
                    self.cond.wait(max(0.0, deadline - time.perf_counter()))
                self._raise_if_dead()
                return self.frame
        deadline = time.perf_counter() + timeout
        with self.cond:
            while self.frame_time < after and time.perf_counter() < deadline:
                self._raise_if_dead()
                self.cond.wait(max(0.0, deadline - time.perf_counter()))
            self._raise_if_dead()
            return self.frame

    def wait_change(self, since_frame, timeout):
        """Wait until the screen differs from since_frame. Returns (frame, changed)."""
        deadline = time.perf_counter() + timeout
        with self.cond:
            while True:
                self._raise_if_dead()
                if not self.frame.same_as(since_frame):
                    return self.frame, True
                left = deadline - time.perf_counter()
                if left <= 0:
                    return self.frame, False
                self.cond.wait(left)

    def wait_still(self, still_s, deadline):
        """Wait until no real change for still_s. Returns the frame."""
        with self.cond:
            while True:
                self._raise_if_dead()
                now = time.perf_counter()
                quiet = now - self.last_change
                if quiet >= still_s or now >= deadline:
                    return self.frame
                self.cond.wait(min(still_s - quiet, deadline - now))

    def changes_since(self, when):
        with self.cond:
            return [change for change in self.changes if change[0] >= when]

    def close(self):
        self._running = False
        self._thread.join(timeout=1)
        close = getattr(self.watcher, "close", None)
        if close:
            close()
