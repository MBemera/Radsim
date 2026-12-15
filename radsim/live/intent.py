"""The user's request, as it arrives.

Skydive starts work before the user has finished speaking. To do that
safely RadSim keeps the request as a growing text with two flags:

* final: the user has finished (Enter, or the speech engine said so).
* ready: there is enough to start on. That is when the text is final,
  or when it has at least MIN_WORDS words and either ends a clause
  (. , ; ! ?) or the speaker has paused for PAUSE_S.

Work that starts on a request that is not final may look, point and
type, but it may not send or submit anything (see ActionStream).
"""

import shlex
import subprocess
import threading
import time

MIN_WORDS = 4
PAUSE_S = 0.35
CLAUSE_ENDS = ".,;:!?"


class IntentStream:
    def __init__(self, min_words=MIN_WORDS, pause_s=PAUSE_S, clock=time.monotonic):
        self.min_words = min_words
        self.pause_s = pause_s
        self.clock = clock
        self.text = ""
        self.final = False
        self.version = 0
        self.closed = False
        self.updated_at = clock()
        self._changed = threading.Condition()

    def push(self, text, final=False):
        """Set the request so far. Speech engines resend the whole text."""
        text = " ".join(text.split())
        with self._changed:
            if text == self.text and final == self.final:
                return
            self.text = text
            self.final = final
            self.version += 1
            self.updated_at = self.clock()
            self._changed.notify_all()

    def close(self):
        """No more input will come (the source ended)."""
        with self._changed:
            self.closed = True
            if self.text and not self.final:
                self.final = True
                self.version += 1
            self._changed.notify_all()

    def ready(self):
        if self.final:
            return bool(self.text)
        words = self.text.split()
        if len(words) < self.min_words:
            return False
        if self.text[-1] in CLAUSE_ENDS:
            return True
        return self.clock() - self.updated_at >= self.pause_s

    def snapshot(self):
        with self._changed:
            return self.text, self.final, self.version

    def wait_ready(self, timeout=None):
        """Block until there is enough to start on. Returns ready()."""
        deadline = None if timeout is None else self.clock() + timeout
        with self._changed:
            while not self.ready() and not self.closed:
                remaining = None if deadline is None else deadline - self.clock()
                if remaining is not None and remaining <= 0:
                    break
                # Wake for new text, or when the pause rule could become true.
                step = self.pause_s if self.text else None
                if remaining is not None:
                    step = remaining if step is None else min(step, remaining)
                self._changed.wait(step)
            return self.ready()

    def wait_change(self, since_version, timeout=None):
        """Block until the text changes after since_version."""
        with self._changed:
            self._changed.wait_for(lambda: self.version != since_version or self.closed, timeout)
            return self.version != since_version


class CommandVoiceSource:
    """Read a speech-to-text program's output into an IntentStream.

    The program is the user's choice (RADSIM_LIVE_VOICE_CMD). It prints
    one line per update:

        partial: open the downloads fol
        partial: open the downloads folder and
        final: open the downloads folder and sort by date

    A line with no prefix counts as final. A later utterance is added to
    the earlier ones, so "and then close it" extends the request. The program runs until it ends
    or RadSim stops it. RadSim never sends audio anywhere itself.
    """

    def __init__(self, command, intent):
        self.intent = intent
        self.said = ""  # finished utterances; a new one is added to them
        self.proc = subprocess.Popen(
            shlex.split(command), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, bufsize=1,
        )
        self.thread = threading.Thread(target=self._read, name="radsim-voice", daemon=True)
        self.thread.start()

    def _read(self):
        try:
            for line in self.proc.stdout:
                line = line.rstrip("\n")
                if not line.strip():
                    continue
                kind, _, rest = line.partition(":")
                kind = kind.strip().lower()
                if kind not in ("partial", "final") or not rest.strip():
                    kind, rest = "final", line
                text = f"{self.said} {rest.strip()}".strip()
                if kind == "final":
                    self.said = text
                self.intent.push(text, final=kind == "final")
        finally:
            self.intent.close()

    def stop(self):
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.proc.kill()
