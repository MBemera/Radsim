"""Speech to text for hands-free RadSim.

The faster the words arrive, the sooner the fixed computer-use model can
start. RadSim uses the fastest local streaming engine it can find:

1. ``RADSIM_LIVE_VOICE_CMD``: your own program, one line per update
   (``partial: ...`` / ``final: ...``). It always wins when it is set.
2. Moonshine v2 streaming (``pip install moonshine-voice``, MIT). It runs
   on the CPU, sends the words of a line while you are still speaking, and
   ends a line about 0.15 to 0.3 s after you stop. RadSim loads the model
   once and opens the microphone only while listening is on.

Nothing here sends audio anywhere. Moonshine downloads its model once, the
first time, from download.moonshine.ai, and then works offline.
"""

import os
import threading
import time

MODELS = {
    # name: (ModelArch member, what it costs)
    "tiny": ("TINY_STREAMING", "fastest, least accurate"),
    "small": ("SMALL_STREAMING", "fast, accurate enough for commands (default)"),
    "medium": ("MEDIUM_STREAMING", "most accurate, about 100 ms slower"),
}
DEFAULT_MODEL = "small"
UPDATE_S = 0.15  # how often the words of an unfinished line are refreshed
KEYTERMS = ("RadSim",)  # bias the model towards the name you call it by


class VoiceUnavailable(RuntimeError):
    pass


def moonshine_installed():
    try:
        import moonshine_voice  # noqa: F401
    except Exception:
        return False
    return True


class MoonshineVoice:
    """Moonshine v2 streaming on the default microphone.

    on_line gets ``partial: <text so far>`` while you speak and
    ``final: <line>`` when the line ends, the same format as a voice
    command, so the rest of RadSim does not care which engine runs.
    """

    name = "moonshine"

    def __init__(self, on_line, model=None, names=(), language="en", update_s=UPDATE_S, clock=time.perf_counter):
        self.on_line = on_line
        self.model = (model or os.environ.get("RADSIM_LIVE_VOICE_MODEL") or DEFAULT_MODEL).strip().lower()
        if self.model not in MODELS:
            raise VoiceUnavailable(f"Unknown voice model {self.model!r}. Use one of: {', '.join(MODELS)}")
        self.language = language
        self.update_s = update_s
        self.keyterms = [t for t in dict.fromkeys([*KEYTERMS, *(n.title() for n in names)]) if "," not in t]
        self.clock = clock
        self.transcriber = None  # loaded once, kept between on and off
        self.mic = None  # open only while listening
        self.load_ms = None
        self.last_partial = ""
        self.timings = []  # (kind, text, clock) for the latency report
        self._lock = threading.Lock()

    @property
    def live(self):
        return self.mic is not None

    def load(self):
        """Load (and the first time, download) the model. Blocking."""
        if self.transcriber is not None:
            return self
        try:
            import moonshine_voice as mv
            from moonshine_voice.download import get_model_for_language
        except Exception as error:
            raise VoiceUnavailable(
                "Moonshine is not installed. Install it with `pip install moonshine-voice`, "
                "or set RADSIM_LIVE_VOICE_CMD to your own speech program."
            ) from error
        started = time.perf_counter()
        arch = getattr(mv.ModelArch, MODELS[self.model][0])
        path, arch = get_model_for_language(self.language, arch)
        self.transcriber = mv.Transcriber(str(path), arch)
        try:
            self.transcriber.set_keyterms(self.keyterms or None)
        except Exception:
            pass  # biasing is a bonus, not needed
        self.load_ms = round((time.perf_counter() - started) * 1000, 1)
        return self

    def start(self):
        with self._lock:
            if self.mic is not None:
                return
            self.load()
            from moonshine_voice import MicTranscriber

            mic = (
                MicTranscriber()
                .use_transcriber(self.transcriber)
                .language(self.language)
                .update_interval(self.update_s)
                .on_text(self._partial)
                .on_line(self._final)
            )
            mic.load()
            mic.start()
            self.mic = mic

    def stop(self):
        """Close the microphone. The model stays loaded so the next start is quick."""
        with self._lock:
            mic, self.mic = self.mic, None
            self.last_partial = ""
        if mic is not None:
            mic.close()  # releases the microphone; the shared model is ours to keep

    def close(self):
        self.stop()
        if self.transcriber is not None:
            try:
                self.transcriber.close()
            finally:
                self.transcriber = None

    def _partial(self, text):
        text = " ".join((text or "").split())
        if not text or text == self.last_partial:
            return
        self.last_partial = text
        self._note("partial", text)
        self.on_line(f"partial: {text}")

    def _final(self, line):
        text = " ".join((getattr(line, "text", "") or "").split())
        self.last_partial = ""
        if not text:
            return
        self._note("final", text)
        self.on_line(f"final: {text}")

    def _note(self, kind, text):
        self.timings = (self.timings + [(kind, text, self.clock())])[-200:]


def open_voice(on_line, command=None, names=()):
    """The fastest engine available, or VoiceUnavailable with what to do."""
    command = (command if command is not None else os.environ.get("RADSIM_LIVE_VOICE_CMD", "")).strip()
    if command:
        from .ambient import Microphone

        return Microphone(command, on_line)
    if moonshine_installed():
        return MoonshineVoice(on_line, names=names)
    raise VoiceUnavailable(
        "No speech-to-text found. Install Moonshine (`pip install moonshine-voice`, about 20 MB, "
        "then a one-time model download) or set RADSIM_LIVE_VOICE_CMD to your own program."
    )
