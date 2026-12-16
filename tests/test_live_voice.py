"""Speech-to-text engine for hands-free RadSim (Moonshine stubbed, no download)."""

import enum
import sys
import types

import pytest

from radsim.live import voice
from radsim.live.voice import MoonshineVoice, VoiceUnavailable, open_voice


class FakeLine:
    def __init__(self, text):
        self.text = text


class FakeTranscriber:
    loaded = []

    def __init__(self, path, arch):
        FakeTranscriber.loaded.append((path, arch))
        self.keyterms = None
        self.closed = False

    def set_keyterms(self, terms):
        self.keyterms = terms

    def close(self):
        self.closed = True


class FakeMic:
    opened = []

    def __init__(self):
        self.text_cb = self.line_cb = None
        self.transcriber = None
        self.interval = None
        self.started = self.closed = False
        FakeMic.opened.append(self)

    def use_transcriber(self, t):
        self.transcriber = t
        return self

    def language(self, code):
        return self

    def update_interval(self, s):
        self.interval = s
        return self

    def on_text(self, cb):
        self.text_cb = cb
        return self

    def on_line(self, cb):
        self.line_cb = cb
        return self

    def load(self):
        return self

    def start(self):
        self.started = True
        return self

    def close(self):
        self.closed = True


@pytest.fixture
def fake_moonshine(monkeypatch):
    FakeTranscriber.loaded = []
    FakeMic.opened = []
    module = types.ModuleType("moonshine_voice")
    module.ModelArch = enum.IntEnum("ModelArch", {"TINY_STREAMING": 2, "SMALL_STREAMING": 4, "MEDIUM_STREAMING": 5})
    module.Transcriber = FakeTranscriber
    module.MicTranscriber = FakeMic
    download = types.ModuleType("moonshine_voice.download")
    download.get_model_for_language = lambda language, arch: (f"/models/{language}-{arch.name}", arch)
    module.download = download
    monkeypatch.setitem(sys.modules, "moonshine_voice", module)
    monkeypatch.setitem(sys.modules, "moonshine_voice.download", download)
    monkeypatch.delenv("RADSIM_LIVE_VOICE_CMD", raising=False)
    monkeypatch.delenv("RADSIM_LIVE_VOICE_MODEL", raising=False)
    return module


def test_moonshine_sends_partial_and_final_lines(fake_moonshine):
    lines = []
    engine = MoonshineVoice(lines.append, names=["computer"])
    engine.start()
    mic = FakeMic.opened[-1]
    assert mic.started and mic.interval == voice.UPDATE_S
    assert FakeTranscriber.loaded == [("/models/en-SMALL_STREAMING", fake_moonshine.ModelArch.SMALL_STREAMING)]
    assert engine.transcriber.keyterms == ["RadSim", "Computer"]
    mic.text_cb("radsim open")
    mic.text_cb("radsim open")  # unchanged text is sent once
    mic.text_cb("radsim  open firefox")
    mic.line_cb(FakeLine("RadSim, open Firefox."))
    assert lines == ["partial: radsim open", "partial: radsim open firefox", "final: RadSim, open Firefox."]
    assert [t[0] for t in engine.timings] == ["partial", "partial", "final"]


def test_moonshine_closes_the_mic_but_keeps_the_model(fake_moonshine):
    engine = MoonshineVoice(lambda line: None)
    engine.start()
    first = FakeMic.opened[-1]
    engine.stop()
    assert first.closed and not engine.live
    engine.start()
    assert FakeMic.opened[-1] is not first and len(FakeTranscriber.loaded) == 1  # loaded once
    engine.close()
    assert FakeMic.opened[-1].closed and engine.transcriber is None


def test_model_size_can_be_chosen_and_is_checked(fake_moonshine, monkeypatch):
    monkeypatch.setenv("RADSIM_LIVE_VOICE_MODEL", "medium")
    engine = MoonshineVoice(lambda line: None).load()
    assert FakeTranscriber.loaded[-1][1] == fake_moonshine.ModelArch.MEDIUM_STREAMING
    assert engine.load_ms is not None
    with pytest.raises(VoiceUnavailable):
        MoonshineVoice(lambda line: None, model="huge")


def test_your_own_program_wins_then_moonshine_then_a_clear_error(fake_moonshine, monkeypatch):
    assert open_voice(lambda line: None, command="my-stt --stream").name == "command"
    assert open_voice(lambda line: None, command="").name == "moonshine"
    monkeypatch.setitem(sys.modules, "moonshine_voice", None)  # not installed
    with pytest.raises(VoiceUnavailable, match="moonshine-voice"):
        open_voice(lambda line: None, command="")


def test_hands_free_session_takes_a_voice_engine(fake_moonshine, tmp_path):
    from radsim.computer.overlay import MemoryOverlay
    from radsim.computer.session import ComputerSession
    from radsim.live.ambient import AmbientSession
    from tests.test_computer_skydive_features import FakeScreen

    session = ComputerSession(FakeScreen(), audit_path=tmp_path / "a.jsonl", stop_file=tmp_path / "stop")
    session.notes = MemoryOverlay()
    ambient = AmbientSession(lambda on_line: MoonshineVoice(on_line), lambda *a: None, session, state_dir=tmp_path, log=lambda t: None)
    ambient.turn_on()
    mic = FakeMic.opened[-1]
    mic.line_cb(FakeLine("did you see the game last night"))
    assert ambient.ignored and ambient.ignored[-1][0] == "did you see the game last night"
    ambient.turn_off()
    assert mic.closed
    ambient.close()
    assert ambient.mic.transcriber is None
