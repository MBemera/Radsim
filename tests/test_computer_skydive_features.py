"""The Skydive features: notes on screen, drawing, opening apps, watch mode,
long timed loops, hands-free listening with the hotkey, and telling
speech meant for RadSim apart from other speech."""

import json
import os
import socket
import sys
import threading
import time
from pathlib import Path

import pytest

from radsim.computer.actions import ActionError, parse_actions
from radsim.computer.overlay import MemoryOverlay, Note, NoteBoard
from radsim.computer.session import ComputerSession
from radsim.live.ambient import (
    AmbientSession,
    DirectedFilter,
    ScreenAudio,
    Verdict,
    send_command,
    serve,
)
from radsim.live.intent import IntentStream
from tests.test_computer_use import FakeScreen

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "benchmarks" / "computer_use"))
from directed_corpus import CORPUS  # noqa: E402
from directed_heldout import HELD_OUT  # noqa: E402


@pytest.fixture
def session(tmp_path):
    s = ComputerSession(FakeScreen(), audit_path=tmp_path / "audit.jsonl", stop_file=tmp_path / "stop")
    s.notes = MemoryOverlay()
    return s


# -- actions --------------------------------------------------------------------------


def test_note_actions_parse_and_check():
    note, clear = parse_actions([
        {"action": "note", "id": "score", "text": "Tatum 34", "x": 10, "y": 20, "color": "green", "seconds": 30},
        {"action": "clear_notes", "ids": ["score"]},
    ])
    assert (note.note_id, note.text, note.color, note.seconds) == ("score", "Tatum 34", "green", 30.0)
    assert clear.note_ids == ["score"]
    assert parse_actions([{"action": "clear_notes"}])[0].note_ids is None
    with pytest.raises(ActionError):
        parse_actions([{"action": "note", "text": "no id", "x": 1, "y": 1}])
    with pytest.raises(ActionError):
        parse_actions([{"action": "note", "id": "a", "text": "where?"}])
    with pytest.raises(ActionError):
        parse_actions([{"action": "note", "id": "a", "text": "x", "x": 1, "y": 1, "color": "plaid"}])


def test_path_and_open_app_parse():
    path, app = parse_actions([
        {"action": "path", "points": [[0, 0], [5, 5], [9, 2]]},
        {"action": "open_app", "app": "Firefox"},
    ])
    assert path.points == [(0, 0), (5, 5), (9, 2)]
    assert app.app == "Firefox"
    for bad in ("rm -rf /", "/usr/bin/x", "a; b", "$(x)"):
        with pytest.raises(ActionError):
            parse_actions([{"action": "open_app", "app": bad}])


def test_notes_go_on_the_notes_layer_scaled_to_the_screen(session):
    session.run({"actions": [{"action": "screenshot"}], "screenshot": "always"})
    result = session.run({"actions": [
        {"action": "note", "id": "count", "text": "words: 3", "x": 10, "y": 10},
        {"action": "note", "id": "stache", "points": [[20, 20], [30, 25]], "color": "black"},
        {"action": "note", "id": "count", "text": "words: 4", "x": 10, "y": 10},
    ], "screenshot": "never"})
    assert result["success"], result
    notes = {note.id: note for note in session.notes.board.live()}
    assert notes["count"].text == "words: 4" and len(notes) == 2
    sx, sy = session.scaler.to_screen(20, 20)
    assert notes["stache"].points[0] == (sx, sy)
    assert not session.backend.events or all(e[0] != "click" for e in session.backend.events)
    session.run({"actions": [{"action": "clear_notes"}], "screenshot": "never"})
    assert session.notes.board.live() == []


def test_notes_never_need_a_yes_even_with_risky_words(session):
    result = session.run({"actions": [{"action": "note", "id": "a", "text": "Send payment and delete all", "x": 1, "y": 1}],
                          "screenshot": "never"})
    assert result["success"] and not result.get("needs_approval")


def test_a_note_outside_the_screenshot_is_refused(session):
    session.run({"actions": [{"action": "screenshot"}], "screenshot": "always"})
    result = session.run({"actions": [{"action": "note", "id": "a", "points": [[1, 1], [99999, 5]]}]})
    assert not result["success"] and "outside" in result["error"]


def test_path_holds_the_button_along_the_points(session):
    session.run({"actions": [{"action": "screenshot"}], "screenshot": "always"})
    session.run({"actions": [{"action": "path", "points": [[5, 5], [10, 10], [20, 5]]}], "screenshot": "never", "settle": "none"})
    kinds = [event[0] for event in session.backend.events]
    down, up = kinds.index("button"), len(kinds) - 1 - kinds[::-1].index("button")
    assert kinds[down + 1 : up].count("move") == 2


def test_own_notes_are_not_counted_as_a_screen_change(session):
    from radsim.computer.overlay import Note, note_area

    session.run({"actions": [{"action": "screenshot"}], "screenshot": "always"})
    result = session.run({"actions": [{"action": "note", "id": "tip", "text": "Click here next", "x": 50, "y": 40}], "screenshot": "never"})
    assert result["success"], result
    area = note_area(session.notes.board.notes["tip"], session.backend.width, session.backend.height)
    assert area in session._ignore()
    sx, sy = session.scaler.to_screen(50, 40)
    assert area[0] <= sx <= area[2] and area[1] <= sy <= area[3]
    # A note that goes away by itself is left out too.
    session.put_note(Note(id="flash", text="Done", x=10, y=10, until=time.monotonic() + 5))
    assert note_area(session.notes.board.notes["flash"], session.backend.width, session.backend.height) in session._ignore()
    # A fresh screenshot starts a clean list.
    session.take_notes(["flash"])
    session.run({"actions": [{"action": "screenshot"}], "screenshot": "always"})
    assert session.note_areas == []


def test_notes_layer_failure_is_reported_not_fatal(session):
    session.notes = None
    session.notes_error = "no layer here"
    result = session.run({"actions": [{"action": "note", "id": "a", "text": "hi", "x": 1, "y": 1}]})
    assert not result["success"] and "no layer here" in result["error"]


# -- the notes board ----------------------------------------------------------------------


def test_board_replaces_by_id_expires_and_caps():
    now = [0.0]
    board = NoteBoard(clock=lambda: now[0])
    board.set(Note(id="a", text="1", until=5))
    board.set(Note(id="a", text="2"))
    board.set(Note(id="b", text="x", until=5))
    assert [n.text for n in board.live()] == ["2", "x"]
    now[0] = 6
    assert [n.id for n in board.live()] == ["a"]
    for index in range(100):
        board.set(Note(id=f"n{index}", text="."))
    assert len(board.live()) == 64


def test_overlay_redraws_only_on_change():
    layer = MemoryOverlay()
    layer.set(Note(id="a", text="1", x=1, y=1))
    layer.refresh()
    layer.refresh()
    assert len(layer.presented) == 1


# -- apps -------------------------------------------------------------------------------------


def test_open_app_finds_desktop_entries_by_name(tmp_path):
    from radsim.computer.apps import AppError, open_app

    apps = tmp_path / "applications"
    apps.mkdir()
    (apps / "firefox.desktop").write_text("[Desktop Entry]\nType=Application\nName=Firefox\nExec=firefox %u\n")
    (apps / "capcut.desktop").write_text("[Desktop Entry]\nType=Application\nName=CapCut\nExec=/opt/capcut/capcut --flag %F\n")
    (apps / "hidden.desktop").write_text("[Desktop Entry]\nName=Secret\nExec=secret\nNoDisplay=true\n")
    started = []
    assert open_app("capcut", platform="linux", dirs=[apps], runner=lambda argv, **kw: started.append(argv)) == "CapCut"
    assert started[-1] == ["/opt/capcut/capcut", "--flag"]
    open_app("fire", platform="linux", dirs=[apps], runner=lambda argv, **kw: started.append(argv))
    assert started[-1] == ["firefox"]
    with pytest.raises(AppError):
        open_app("secret", platform="linux", dirs=[apps], runner=lambda argv, **kw: None)


# -- watch mode and timed loops -----------------------------------------------------------------


class WatchModel:
    """Updates a counter note each look, says WATCHING, then DONE."""

    def __init__(self, looks=3):
        self.looks = looks
        self.calls = 0
        self.seen = []

    def stream_chat(self, messages, system_prompt=None, tools=None, max_tokens=None, request_options=None):
        self.calls += 1
        self.seen.append(json.dumps(messages, default=str))
        if self.calls > self.looks:
            yield {"type": "final_response", "response": {"content": [{"type": "text", "text": "All done. DONE"}]}}
            return
        tool_input = {"mode": "fast", "actions": [{"action": "note", "id": "count", "text": f"look {self.calls}", "x": 5, "y": 5}]}
        yield {"type": "final_response", "response": {"content": [
            {"type": "text", "text": "WATCHING"},
            {"type": "tool_use", "id": f"c{self.calls}", "name": "computer", "input": tool_input},
        ]}}


def test_watch_mode_keeps_looking_and_updating_notes(session, monkeypatch):
    import radsim.live.agent as agent_module

    monkeypatch.setattr(agent_module, "WATCH_GAP_S", 0.01)
    heard = ScreenAudio()
    heard.add("final: konnichiwa")
    intent = IntentStream()
    intent.push("keep a word counter next to each person for 5 minutes", final=True)
    model = WatchModel(looks=3)
    result = agent_module.LiveAgent(model, session, intent, heard=heard).run(wait_s=1)
    assert result["success"], result
    assert model.calls == 4
    assert [n.text for n in session.notes.board.live()] == ["look 3"]
    assert any("konnichiwa" in seen for seen in model.seen)  # speech from the screen reached the model


def test_watch_mode_ends_when_the_time_is_up(session, monkeypatch):
    import radsim.live.agent as agent_module

    monkeypatch.setattr(agent_module, "WATCH_GAP_S", 0.01)
    now = [0.0]
    intent = IntentStream()
    intent.push("test the game for 2 seconds", final=True)

    class Endless(WatchModel):
        def stream_chat(self, *args, **kwargs):
            now[0] += 1.0
            yield from WatchModel.stream_chat(self, *args, **kwargs)

    agent = agent_module.LiveAgent(Endless(looks=10**6), session, intent, clock=lambda: now[0])
    result = agent.run(wait_s=1)
    assert result["success"] and "time is up" in result["text"]


def test_long_watch_keeps_the_history_short(session, monkeypatch):
    import radsim.live.agent as agent_module

    monkeypatch.setattr(agent_module, "WATCH_GAP_S", 0.0)
    intent = IntentStream()
    intent.push("caption this for an hour", final=True)
    model = WatchModel(looks=40)
    tidies = []
    agent = agent_module.LiveAgent(model, session, intent, on_event=lambda kind, data: tidies.append(data) if kind == "tidy" else None)
    agent.run(wait_s=1)
    assert len(agent.messages) <= agent_module.BASE + 2 * agent_module.KEEP_EXCHANGES + 1
    # Clean-ups come in batches, so most steps leave the start of the history alone.
    assert 1 <= len(tidies) <= 40 // agent_module.KEEP_EXCHANGES + 1


def test_parse_duration():
    from radsim.live.agent import parse_duration

    assert parse_duration("run that loop for an hour") == 3600
    assert parse_duration("for 20 minutes") == 1200
    assert parse_duration("for 90 secs") == 90
    assert parse_duration("for 99 hours") == 4 * 3600
    assert parse_duration("just do it", 7) == 7


def test_stop_ends_a_watch(session, monkeypatch):
    import radsim.live.agent as agent_module

    monkeypatch.setattr(agent_module, "WATCH_GAP_S", 0.05)
    intent = IntentStream()
    intent.push("watch this for an hour", final=True)
    agent = agent_module.LiveAgent(WatchModel(looks=10**6), session, intent)
    threading.Timer(0.3, agent.stop).start()
    started = time.monotonic()
    result = agent.run(wait_s=1)
    assert result.get("stopped") and time.monotonic() - started < 3


# -- is this speech for RadSim? -----------------------------------------------------------------


def _score(data):
    right_yes = right_no = wrong = 0
    for text, directed, context in data:
        now = [0.0]
        f = DirectedFilter(clock=lambda now=now: now[0])
        if context == "working":
            f.note_activity()
        verdict = f.judge(text, final=True)
        acted = verdict.kind in (Verdict.YES, Verdict.STOP)
        if acted == directed:
            right_yes += acted
            right_no += not acted
        else:
            wrong += 1
    return right_yes, right_no, wrong


def test_directed_speech_on_the_labelled_sets():
    assert _score(CORPUS)[2] == 0
    yes, no, wrong = _score(HELD_OUT)
    # The held-out set was not used to write the rules; one miss is allowed.
    assert wrong <= 1 and no == sum(1 for _, d, _ in HELD_OUT if not d)


def test_partial_speech_starts_only_once_it_is_clear():
    f = DirectedFilter()
    assert f.judge("open", final=False).kind == Verdict.WAIT
    assert f.judge("open the downloads", final=False).kind == Verdict.YES
    assert f.judge("I was", final=False).kind == Verdict.NO
    assert f.judge("radsim", final=False).kind == Verdict.WAIT
    verdict = f.judge("radsim, scroll down", final=False)
    assert verdict.kind == Verdict.YES and verdict.text == "scroll down"


def test_other_voices_are_ignored_once_the_owner_is_known():
    f = DirectedFilter()
    assert f.judge("[S1] radsim open chrome").kind == Verdict.YES
    assert f.judge("[S2] open the door").kind == Verdict.NO
    assert f.judge("[S1] open the settings").kind == Verdict.YES


def test_unclear_speech_can_be_settled_by_the_model():
    asked = []

    def ask(text, recent):
        asked.append(text)
        return True

    f = DirectedFilter(ask_model=ask)
    assert f.judge("make the font larger").kind == Verdict.YES
    assert asked == ["make the font larger"]
    assert DirectedFilter(ask_model=lambda t, r: False).judge("make the font larger").kind == Verdict.NO
    # Clear cases never wait for the model.
    assert DirectedFilter(ask_model=lambda t, r: 1 / 0).judge("he said he'd be late").kind == Verdict.NO


# -- hands-free session and the hotkey --------------------------------------------------------------


class FakeAgent:
    def __init__(self, intent, approve, on_event, runs):
        self.intent, self.approve, self.on_event = intent, approve, on_event
        self.stopped = False
        self.updates = []
        runs.append(self)

    def run(self, wait_s=None):
        self.intent.wait_ready(timeout=wait_s)
        deadline = time.monotonic() + 2
        while not self.stopped and time.monotonic() < deadline:
            if self.intent.final and "keep" not in self.intent.snapshot()[0]:
                break  # a task that says "keep ..." runs until it is stopped
            time.sleep(0.01)
        self.result_text = self.intent.snapshot()[0]
        if "send" in self.result_text:
            self.approved = self.approve(["Sends a message"], [{"action": "key"}])
        return {"success": True, "text": "ok"}

    def stop(self):
        self.stopped = True


def _ambient(session, tmp_path, runs):
    logs = []
    ambient = AmbientSession(None, lambda i, a, e: FakeAgent(i, a, e, runs), session, state_dir=tmp_path, log=logs.append)
    return ambient, logs


def _wait(condition, timeout=2.0):
    deadline = time.monotonic() + timeout
    while not condition() and time.monotonic() < deadline:
        time.sleep(0.01)
    return condition()


def test_hotkey_turns_listening_on_and_off_with_a_sign_on_screen(session, tmp_path):
    runs = []
    ambient, _ = _ambient(session, tmp_path, runs)
    ambient.control("toggle")
    assert ambient.listening
    mic = [n for n in session.notes.board.live() if n.id == "_radsim_mic"]
    assert mic and "listening" in mic[0].text.lower() and mic[0].color == "red"
    status = json.loads((tmp_path / "status.json").read_text())
    assert status["class"] == "listening"
    ambient.control("toggle")
    assert not ambient.listening and session.notes.board.live() == []
    assert json.loads((tmp_path / "status.json").read_text())["class"] == "off"


def test_only_directed_speech_starts_work(session, tmp_path):
    runs = []
    ambient, _ = _ambient(session, tmp_path, runs)
    ambient.hear("final: open chrome")  # off: nothing happens
    assert runs == []
    ambient.turn_on()
    ambient.hear("final: he said he'd be late again")
    ambient.hear("final: hi mum, yeah I'm home")
    assert runs == [] and len(ambient.ignored) == 2
    ambient.hear("partial: radsim open the")
    ambient.hear("partial: radsim open the downloads fol")
    assert len(runs) == 1  # started before the sentence ended
    ambient.hear("final: radsim open the downloads folder")
    assert _wait(lambda: ambient.agent is None)
    assert runs[0].result_text == "open the downloads folder"


def test_speech_while_working_extends_the_task_and_stop_stops_it(session, tmp_path):
    runs = []
    ambient, _ = _ambient(session, tmp_path, runs)
    ambient.turn_on()
    ambient.hear("partial: radsim open excalidraw and")
    ambient.hear("final: radsim open excalidraw and keep drawing chess boards")
    assert _wait(lambda: runs and "keep drawing" in runs[0].intent.snapshot()[0])
    ambient.hear("final: stop")
    assert _wait(lambda: ambient.agent is None)
    assert runs[0].stopped
    assert session.kill_switch.forced  # the next screen action would stop too


def test_risky_step_waits_for_a_yes_by_voice_or_key(session, tmp_path):
    runs = []
    ambient, _ = _ambient(session, tmp_path, runs)
    ambient.turn_on()
    ambient.hear("final: radsim send the draft to sam")
    assert _wait(lambda: ambient.ask is not None)
    assert any(n.id == "_radsim_ask" for n in session.notes.board.live())
    ambient.hear("final: what's for lunch")  # not an answer
    assert ambient.ask is not None
    ambient.hear("final: yes, go ahead")
    assert _wait(lambda: ambient.agent is None)
    assert runs[0].approved is True
    ambient.hear("final: radsim send it again")
    assert _wait(lambda: ambient.ask is not None)
    ambient.control("no")
    assert _wait(lambda: ambient.agent is None)
    assert runs[1].approved is False


def test_turning_off_closes_the_microphone_and_stops_work(session, tmp_path):
    script = tmp_path / "mic.py"
    script.write_text("import time\nprint('partial: hello', flush=True)\ntime.sleep(30)\n")
    runs = []
    ambient = AmbientSession(f"{sys.executable} {script}", lambda i, a, e: FakeAgent(i, a, e, runs), session,
                             state_dir=tmp_path, log=lambda text: None)
    ambient.turn_on()
    proc = ambient.mic.proc
    assert proc.poll() is None
    ambient.turn_off()
    assert _wait(lambda: proc.poll() is not None)
    assert not ambient.mic.live


def test_microphone_turns_itself_off_after_a_quiet_spell(session, tmp_path):
    now = [0.0]
    ambient = AmbientSession(None, lambda i, a, e: None, session, state_dir=tmp_path, log=lambda t: None,
                             clock=lambda: now[0], idle_off_s=60)
    ambient.turn_on()
    now[0] = 61
    ambient.tick()
    assert not ambient.listening


@pytest.mark.skipif(not hasattr(socket, "AF_UNIX"), reason="needs Unix sockets")
def test_control_socket(session, tmp_path):
    runs = []
    ambient, _ = _ambient(session, tmp_path, runs)
    server = threading.Thread(target=serve, args=(ambient, tmp_path), daemon=True)
    server.start()
    assert _wait(lambda: (tmp_path / "control.sock").exists())
    assert send_command("toggle", tmp_path)["listening"] is True
    assert send_command("status", tmp_path)["state"] == "listening"
    assert oct(os.stat(tmp_path / "control.sock").st_mode & 0o777) == "0o600"
    send_command("quit", tmp_path)
    server.join(timeout=3)
    assert send_command("status", tmp_path) is None


def test_cli_live_status_when_not_running(tmp_path, monkeypatch, capsys):
    import radsim.live.daemon as daemon

    monkeypatch.setattr(daemon, "send_command", lambda command: None)
    assert daemon.handle(["status"]) == 0
    assert json.loads(capsys.readouterr().out)["class"] == "off"
    assert daemon.handle(["bogus"]) == 2
