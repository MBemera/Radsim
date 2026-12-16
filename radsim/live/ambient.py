"""Hands-free RadSim: a hotkey turns the microphone and computer use on,
and RadSim acts only on speech that is meant for it.

Skydive is "ambient": no mute button, it tells commands apart from
chatter. RadSim keeps the user in charge of the microphone instead:

* The hotkey (``radsim live toggle``) turns listening on and off. When
  it is off the speech program is not running, so the microphone is
  closed. A red "Listening" card stays on screen (and in the bar) the
  whole time it is on.
* Every utterance goes through DirectedFilter. Speech that is not for
  RadSim (a call, someone else in the room, thinking out loud) is
  dropped and never reaches the model or the screen.
* Speech that is for RadSim starts a task at once, or, while a task is
  running, is added to it. "Stop" stops it.
* Steps that need a yes (send, pay, delete) pause with a card on the
  screen; the user answers with the hotkey ``radsim live yes`` /
  ``radsim live no`` or by saying "yes, go ahead" / "no".

Nothing here sends audio anywhere. The speech-to-text program is the
user's own choice (RADSIM_LIVE_VOICE_CMD), as for ``/live voice``.
"""

import json
import os
import re
import shlex
import socket
import subprocess
import threading
import time
from pathlib import Path

from .intent import IntentStream

STATE_DIR = Path.home() / ".radsim" / "live"
SOCKET_NAME = "control.sock"
STATUS_NAME = "status.json"
FOLLOW_UP_S = 10.0  # after RadSim acts, a short follow-up needs no name
APPROVE_WAIT_S = 60.0
IDLE_OFF_S = 30 * 60  # the microphone turns itself off after this long unused
MIC_NOTE = "_radsim_mic"
ASK_NOTE = "_radsim_ask"

DEFAULT_NAMES = ("radsim", "rad sim", "rad-sim", "radsum", "red sim", "computer")
# Verbs that only make sense as an instruction to a computer.
STRONG_VERBS = {
    "open", "launch", "click", "double-click", "scroll", "type", "navigate", "annotate", "translate", "zoom",
    "minimize", "minimise", "maximize", "maximise", "screenshot", "search", "google", "bookmark", "highlight",
    "label", "underline", "caption", "subtitle", "transcribe", "draw", "paste", "unmute", "mute",
    "fullscreen", "refresh", "reload", "download", "install", "uninstall",
}
# Verbs that are instructions to a computer only with a screen word near them.
WEAK_VERBS = {
    "go", "make", "put", "add", "remove", "delete", "write", "read", "play", "pause", "stop", "start", "run", "test",
    "check", "keep", "track", "count", "edit", "fix", "move", "set", "change", "turn", "take", "save", "send",
    "reply", "fill", "sort", "organise", "organize", "mark", "tell", "explain", "give", "list", "compare", "analyse",
    "analyze", "watch", "summarise", "summarize", "look", "get", "pull", "create", "build", "help", "drag", "drop",
    "rename", "try", "do", "close", "switch", "find", "show", "copy", "select", "undo", "redo",
}
SCREEN_WORDS = {
    "screen", "window", "tab", "tabs", "app", "apps", "browser", "chrome", "firefox", "file", "files", "folder",
    "video", "page", "website", "site", "email", "emails", "inbox", "document", "doc", "game", "chart", "note", "notes",
    "desktop", "terminal", "editor", "spreadsheet", "sheet", "slide", "slides", "timeline", "settings", "menu", "button",
    "link", "song", "playlist", "youtube", "excalidraw", "excel", "photoshop", "capcut", "spotify", "music", "volume",
    "mouse", "cursor", "keyboard", "text", "image", "picture", "photo", "board", "thread", "chat", "message", "draft",
    "code", "build", "feedback", "score", "scores", "subtitles", "captions", "counter", "it", "this", "that", "these",
}
LEAD_INS = (
    "please", "can you", "could you", "would you", "will you", "can u", "i want you to", "i need you to",
    "i'd like you to", "id like you to", "go ahead and", "now", "and", "then", "also", "ok", "okay", "alright",
    "right", "so", "just", "let's", "lets", "quickly",
)
NOT_FOR_US = re.compile(
    r"^(hello\??|hi\b(?! radsim)|hey (mum|mom|dad|babe|mate|man|guys)|yeah,? (i|we|he|she|they)\b|"
    r"(he|she|they|we) (said|told|was|were|went|is|are)\b|i (was|went|think|thought|guess|mean|told|said)\b|"
    r"can you believe|you know what|did you (see|hear)\b|sorry,? (what|i)\b|"
    r"(mm+|um+|uh+|hmm+|ha(ha)+|lol|yeah|yep|nah|ok|okay|right|cool|nice|wow)[.!?]*$)",
    re.I,
)
STOP_WORDS = re.compile(r"^(stop|stop that|stop it|cancel|cancel that|never ?mind|hold on|halt|enough|that's enough)[.!]*$", re.I)
YES_WORDS = re.compile(r"^(yes|yeah|yep|yup|sure|ok(ay)?|go ahead|do it|confirm(ed)?|approved?)\b.*", re.I)
NO_WORDS = re.compile(r"^(no|nope|don'?t|do not|cancel|stop|wait)\b.*", re.I)
THIRD_PERSON = {"is", "was", "has", "had", "does", "did", "seems", "just", "really", "isn't", "wasn't", "doesn't", "can't", "keeps", "got", "will", "would", "said", "says", "s"}
SPEAKER_TAG = re.compile(r"^\s*\[(?:s|speaker\s*)?([\w-]+)\]\s*", re.I)


class Verdict:
    YES, NO, WAIT, STOP = "yes", "no", "wait", "stop"

    def __init__(self, kind, text, reason):
        self.kind, self.text, self.reason = kind, text, reason

    def __repr__(self):
        return f"Verdict({self.kind!r}, {self.text!r}, {self.reason!r})"


def _words(text):
    return re.findall(r"[a-z][a-z'\-]*", text.lower())


def _strip_lead_ins(text):
    lowered = text.lower().strip(" ,.")
    changed = True
    while changed:
        changed = False
        for lead in LEAD_INS:
            if lowered.startswith(lead + " ") or lowered.startswith(lead + ","):
                lowered = lowered[len(lead):].lstrip(" ,")
                changed = True
    return lowered


class DirectedFilter:
    """Is this speech for RadSim? Rules first, the pinned model for the
    few cases the rules cannot settle (when ask_model is given)."""

    def __init__(self, names=DEFAULT_NAMES, follow_up_s=FOLLOW_UP_S, ask_model=None, clock=time.monotonic):
        self.names = sorted({n.lower() for n in names}, key=len, reverse=True)
        self.follow_up_s = follow_up_s
        self.ask_model = ask_model
        self.clock = clock
        self.last_active = None  # when RadSim last acted or replied
        self.owner = None  # the speaker who has been talking to RadSim
        self.recent = []  # last few utterances, for the model's context

    def note_activity(self):
        self.last_active = self.clock()

    def in_follow_up(self):
        return self.last_active is not None and self.clock() - self.last_active <= self.follow_up_s

    def _vocative(self, text):
        """Strip the name when it is used to address RadSim. Returns (text, how)."""
        lowered = text.lower()
        for name in self.names:
            start = re.match(rf"^\s*(?:(?:hey|ok|okay|yo|hi|oi)[,]?\s+)?{re.escape(name)}\b[\s,:.!?-]*", lowered)
            if start:
                rest = text[start.end():].strip()
                follows = _words(rest)[:1]
                if follows and follows[0] in THIRD_PERSON and not re.match(rf"^\s*\S*\s*{re.escape(name)}\s*[,:]", lowered):
                    return text, "mentioned"  # "RadSim is really fast": about it, not to it
                return rest, "named"
            end = re.search(rf"[,\s]+{re.escape(name)}[.!?]*\s*$", lowered)
            if end and end.start() > 0:
                return text[: end.start()].strip(), "named"
            if re.search(rf"\b{re.escape(name)}\b", lowered):
                return text, "mentioned"
        return text, None

    def _shape(self, text):
        """'command', 'question', 'chat' or 'unclear' from the words."""
        core = _strip_lead_ins(text)
        words = _words(core)
        if not words:
            return "unclear", core
        first = words[0]
        screenish = bool(SCREEN_WORDS.intersection(words))
        if first in STRONG_VERBS:
            return "command", core
        if first in WEAK_VERBS:
            return ("command" if screenish else "weak"), core
        if first in ("what", "why", "how", "where", "when", "which", "who", "is", "are", "did", "does", "do", "can", "should"):
            return ("question" if screenish else "chat_question"), core
        return "chat", core

    def judge(self, text, final=True, speaker=None):
        text = " ".join((text or "").split())
        tag = SPEAKER_TAG.match(text)
        if tag:
            speaker, text = speaker or tag.group(1), text[tag.end():]
        if not text:
            return Verdict(Verdict.WAIT, "", "nothing said yet")
        if speaker and self.owner and speaker != self.owner:
            return Verdict(Verdict.NO, text, "another voice")
        command, how = self._vocative(text)
        if how == "named":
            if not command:
                return Verdict(Verdict.WAIT if not final else Verdict.NO, "", "only the name so far")
            if STOP_WORDS.match(command):
                return Verdict(Verdict.STOP, command, "named, stop")
            self._take(speaker, command)
            return Verdict(Verdict.YES, command, "addressed by name")
        if STOP_WORDS.match(text) and self.in_follow_up():
            return Verdict(Verdict.STOP, text, "stop while RadSim is working")
        if how == "mentioned":
            return Verdict(Verdict.NO, text, "talking about RadSim, not to it")
        if NOT_FOR_US.match(text):
            return Verdict(Verdict.NO, text, "chatter")
        shape, core = self._shape(text)
        words = _words(core)
        if shape == "command" or (shape == "question" and self.in_follow_up()):
            if not final and len(words) < 2:
                return Verdict(Verdict.WAIT, text, "too short to tell yet")
            self._take(speaker, text)
            return Verdict(Verdict.YES, text, f"{shape} for the computer")
        if shape in ("weak", "question", "chat_question") and self.in_follow_up():
            self._take(speaker, text)
            return Verdict(Verdict.YES, text, "follow-up right after RadSim acted")
        if not final:
            return Verdict(Verdict.WAIT, text, "waiting for the end of the sentence")
        if shape in ("weak", "question") and self.ask_model is not None:
            answer = self.ask_model(text, list(self.recent))
            if answer is True:
                self._take(speaker, text)
                return Verdict(Verdict.YES, text, "the model judged it an instruction")
            if answer is False:
                return Verdict(Verdict.NO, text, "the model judged it not for RadSim")
        self.recent = (self.recent + [text])[-4:]
        return Verdict(Verdict.NO, text, "not an instruction to the computer")

    def _take(self, speaker, text):
        if speaker and self.owner is None:
            self.owner = speaker
        self.recent = (self.recent + [text])[-4:]


JUDGE_PROMPT = (
    "You hear one sentence from a room where the user has a voice assistant for their computer, called RadSim, "
    "switched on. Other people, phone calls and the user talking to themselves are also heard. Answer YES if this "
    "sentence is an instruction or question for the computer assistant, NO otherwise. One word."
)


def model_judge(client, timeout_s=2.5):
    """A DirectedFilter.ask_model that asks the pinned model (text only)."""

    def ask(text, recent):
        context = " | ".join(recent[-3:])
        messages = [{"role": "user", "content": f"Earlier: {context or '(nothing)'}\nSentence: {text}"}]
        answer = []
        started = time.monotonic()
        try:
            for chunk in client.stream_chat(messages, JUDGE_PROMPT, None, 4):
                if chunk.get("type") == "text_delta":
                    answer.append(chunk.get("text", ""))
                if time.monotonic() - started > timeout_s:
                    break
        except Exception:
            return None
        word = "".join(answer).strip().upper()
        return True if word.startswith("YES") else False if word.startswith("NO") else None

    return ask


class ScreenAudio:
    """Speech heard from the screen (a video, a call), as text, for watch
    tasks such as live captions. Fed by RADSIM_LIVE_SCREEN_AUDIO_CMD, a
    speech-to-text program reading the system's audio output."""

    def __init__(self, command=None, keep_chars=2000):
        self.keep_chars = keep_chars
        self._text = ""
        self._lock = threading.Lock()
        self.proc = None
        if command:
            self.proc = subprocess.Popen(shlex.split(command), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, bufsize=1)
            threading.Thread(target=self._read, name="radsim-screen-audio", daemon=True).start()

    def add(self, line):
        line = line.strip()
        kind, _, rest = line.partition(":")
        if kind.strip().lower() == "partial":
            return  # only finished lines; partials repeat themselves
        if kind.strip().lower() == "final":
            line = rest.strip()
        if line:
            with self._lock:
                self._text = (self._text + " " + line).strip()[-self.keep_chars:]

    def _read(self):
        for line in self.proc.stdout:
            self.add(line)

    def peek(self):
        with self._lock:
            return self._text

    def take(self):
        with self._lock:
            text, self._text = self._text, ""
            return text

    def stop(self):
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()


class Microphone:
    """Runs the user's speech-to-text program only while listening is on."""

    name = "command"

    def __init__(self, command, on_line):
        self.command = command
        self.on_line = on_line
        self.proc = None

    @property
    def live(self):
        return self.proc is not None and self.proc.poll() is None

    def start(self):
        if self.live:
            return
        self.proc = subprocess.Popen(shlex.split(self.command), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, bufsize=1)
        proc = self.proc
        threading.Thread(target=self._read, args=(proc,), name="radsim-mic", daemon=True).start()

    def _read(self, proc):
        for line in proc.stdout:
            if proc is not self.proc:
                return
            self.on_line(line.rstrip("\n"))

    def stop(self):
        proc, self.proc = self.proc, None
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()


class AmbientSession:
    """The background RadSim that the hotkey turns on and off."""

    def __init__(self, voice_cmd, make_agent, session, filter=None, screen_audio=None, state_dir=STATE_DIR,
                 log=print, clock=time.monotonic, idle_off_s=IDLE_OFF_S):
        self.make_agent = make_agent  # (intent, approve, on_event) -> LiveAgent
        self.session = session
        self.filter = filter or DirectedFilter()
        self.screen_audio = screen_audio
        self.state_dir = Path(state_dir)
        self.log = log
        self.clock = clock
        self.idle_off_s = idle_off_s
        # voice_cmd: a command line, or a factory that takes the line handler
        # and returns an engine with start() and stop() (see voice.py).
        if callable(voice_cmd):
            self.mic = voice_cmd(self.hear)
        else:
            self.mic = Microphone(voice_cmd, self.hear) if voice_cmd else None
        self.listening = False
        self.agent = None  # the LiveAgent running now
        self.intent = None
        self.utterance = None  # Verdict for the utterance being spoken
        self.ask = None  # {"event", "answer", "reasons"} while a yes is awaited
        self.ignored = []  # what was heard and dropped (for status and tests)
        self.last_heard = clock()
        self.state = "off"
        self.running = True
        self._lock = threading.RLock()

    # -- on, off and the sign on screen --------------------------------------------

    def turn_on(self):
        with self._lock:
            if self.mic is not None:
                self.mic.start()
            self.listening = True
            self.last_heard = self.clock()
            self.session.kill_switch.clear_stop()
            self._show("listening")

    def turn_off(self, reason="turned off"):
        with self._lock:
            if self.mic is not None:
                self.mic.stop()
            self.listening = False
            if self.agent is not None:
                self.agent.stop()
            self._answer(False)
            self._show("off", reason)

    def toggle(self):
        (self.turn_off if self.listening else self.turn_on)()

    def _show(self, state, detail=""):
        self.state = state
        text = {
            "listening": "● RadSim is listening",
            "working": f"● RadSim: {detail[:60]}" if detail else "● RadSim is working",
            "asking": "● RadSim is waiting for your yes",
            "off": "",
        }[state]
        color = {"listening": "red", "working": "orange", "asking": "yellow", "off": "red"}[state]
        layer = None
        try:
            layer = self.session.notes_layer()
        except Exception as error:  # no notes layer here: the bar and the log still show it
            self.log(f"(notes unavailable: {error})")
        if layer is not None:
            if text:
                from ..computer.overlay import Note

                width = getattr(layer, "width", None) or getattr(self.session.backend, "width", 1920)
                # x at the far edge: the card is kept on screen, so it sits in the top right corner.
                self.session.put_note(Note(id=MIC_NOTE, text=text, x=width, y=12, color=color, size="small"))
            else:
                self.session.take_notes([MIC_NOTE, ASK_NOTE])
        write_status(self.state_dir, state, text or "RadSim off", detail)
        self.log(text or f"RadSim off ({detail})")

    # -- what was heard ---------------------------------------------------------------

    def hear(self, line):
        """One line from the speech program: 'partial: ...' or 'final: ...'."""
        kind, _, rest = line.partition(":")
        kind = kind.strip().lower()
        if kind not in ("partial", "final") or not rest.strip():
            kind, rest = "final", line
        final = kind == "final"
        with self._lock:
            if not self.listening:
                return
            self.last_heard = self.clock()
            if self.ask is not None:
                if final:
                    self._voice_answer(rest)
                return
            if self.utterance is not None and not STOP_WORDS.match(rest.strip()):
                # The rest of a sentence already judged to be for RadSim.
                command, _ = self.filter._vocative(rest)
                self._command(command or rest, final)
                if final:
                    self.utterance = None
                return
            verdict = self.filter.judge(rest, final=final)
            if self.agent is not None and final and STOP_WORDS.match(rest.strip()):
                # While a task runs, a plain "stop" is always for RadSim.
                verdict = Verdict(Verdict.STOP, rest.strip(), "stop while RadSim is working")
            if verdict.kind == Verdict.STOP:
                self.log("Heard stop.")
                if self.agent is not None:
                    self.session.kill_switch.request_stop("you said stop")
                    self.agent.stop()
                self.utterance = None
                return
            if verdict.kind == Verdict.NO:
                if final:
                    self.ignored = (self.ignored + [(verdict.text, verdict.reason)])[-20:]
                    self.utterance = None
                return
            if verdict.kind == Verdict.WAIT:
                return
            self._command(verdict.text, final)
            if final:
                self.utterance = None

    def _command(self, text, final):
        """Directed speech: start a task, or add to the running one."""
        if self.agent is not None and self.intent is not None:
            if self.utterance is None:
                # A new sentence while working: it extends the task.
                base = self.intent.snapshot()[0]
                self.utterance = base
            self.intent.push(f"{self.utterance} {text}".strip(), final=final)
            return
        self.utterance = ""
        self.intent = IntentStream()
        self.intent.push(text, final=final)
        self.session.kill_switch.clear_stop()
        agent = self.make_agent(self.intent, self._approve, self._event)
        self.agent = agent
        self._show("working", text)
        threading.Thread(target=self._run, args=(agent,), name="radsim-live-task", daemon=True).start()

    def _run(self, agent):
        try:
            result = agent.run(wait_s=15)
            self.log(result.get("text") or result.get("error") or "Done.")
        except Exception as error:
            self.log(f"RadSim stopped: {error}")
        finally:
            with self._lock:
                if self.agent is agent:
                    self.agent = None
                    self.intent = None
                    self.utterance = None
                self.filter.note_activity()
                if self.listening:
                    self._show("listening")

    def _event(self, kind, data):
        if kind in ("action", "turn", "text"):
            self.filter.note_activity()

    # -- asking for a yes ---------------------------------------------------------------

    def _approve(self, reasons, actions):
        event = threading.Event()
        with self._lock:
            self.ask = {"event": event, "answer": None, "reasons": reasons}
            self._show("asking")
            try:
                from ..computer.overlay import Note

                self.session.put_note(Note(
                    id=ASK_NOTE, x=40, y=60, color="yellow",
                    text="RadSim paused before: " + "; ".join(reasons)[:300]
                    + "\nSay \"yes, go ahead\" or \"no\", or press your yes / no keys.",
                ))
            except Exception:
                pass
        event.wait(APPROVE_WAIT_S)
        with self._lock:
            answer = bool(self.ask and self.ask["answer"])
            self.ask = None
            try:
                self.session.take_notes([ASK_NOTE])
            except Exception:
                pass
            self._show("working" if self.agent is not None else ("listening" if self.listening else "off"))
        return answer

    def _answer(self, yes):
        if self.ask is not None:
            self.ask["answer"] = yes
            self.ask["event"].set()

    def _voice_answer(self, text):
        verdict = self.filter.judge(text, final=True)
        said = verdict.text if verdict.kind == Verdict.YES else text
        if verdict.kind == Verdict.NO and verdict.reason == "another voice":
            return
        if YES_WORDS.match(said.strip()):
            self._answer(True)
        elif NO_WORDS.match(said.strip()) or verdict.kind == Verdict.STOP:
            self._answer(False)

    # -- control from the hotkey ------------------------------------------------------

    def control(self, command):
        command = command.strip().lower()
        with self._lock:
            if command == "toggle":
                self.toggle()
            elif command == "on":
                self.turn_on()
            elif command == "off":
                self.turn_off()
            elif command == "yes":
                self._answer(True)
            elif command == "no":
                self._answer(False)
            elif command == "stop":
                if self.agent is not None:
                    self.agent.stop()
            elif command == "quit":
                self.turn_off("quit")
                self.running = False
            elif command != "status":
                return {"ok": False, "error": f"unknown command {command!r}"}
            return {"ok": True, "state": self.state, "listening": self.listening, "ignored": self.ignored[-5:]}

    def tick(self):
        """Turn the microphone off after a long quiet spell (privacy)."""
        with self._lock:
            if self.listening and self.agent is None and self.clock() - self.last_heard > self.idle_off_s:
                self.turn_off("off after a quiet spell")

    def close(self):
        self.turn_off("closed")
        if self.screen_audio is not None:
            self.screen_audio.stop()
        closer = getattr(self.mic, "close", None)
        if closer is not None:
            closer()


# --- the control socket and status file ------------------------------------------------

def write_status(state_dir, state, text, detail=""):
    """Status for a bar (Waybar custom module) or a shell prompt."""
    state_dir = Path(state_dir)
    state_dir.mkdir(parents=True, exist_ok=True)
    data = {"text": text, "class": state, "alt": state, "tooltip": detail or text}
    temp = state_dir / (STATUS_NAME + ".tmp")
    temp.write_text(json.dumps(data))
    os.replace(temp, state_dir / STATUS_NAME)


def serve(ambient, state_dir=STATE_DIR):
    """Answer control commands on a Unix socket until quit."""
    state_dir = Path(state_dir)
    state_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(state_dir, 0o700)
    path = state_dir / SOCKET_NAME
    if path.exists():
        path.unlink()
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(str(path))
    os.chmod(path, 0o600)
    server.listen(4)
    server.settimeout(1.0)
    try:
        while ambient.running:
            ambient.tick()
            try:
                conn, _ = server.accept()
            except TimeoutError:
                continue
            with conn:
                conn.settimeout(2.0)
                try:
                    command = conn.recv(256).decode(errors="replace")
                    reply = ambient.control(command)
                except Exception as error:
                    reply = {"ok": False, "error": str(error)}
                conn.sendall(json.dumps(reply).encode())
    finally:
        server.close()
        if path.exists():
            path.unlink()


def send_command(command, state_dir=STATE_DIR, timeout=2.0):
    """Send one command to a running RadSim. Returns its reply, or None if
    none is running."""
    path = Path(state_dir) / SOCKET_NAME
    if not path.exists():
        return None
    client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    client.settimeout(timeout)
    try:
        client.connect(str(path))
        client.sendall(command.encode())
        return json.loads(client.recv(65536).decode() or "{}")
    except (OSError, ValueError):
        return None
    finally:
        client.close()
