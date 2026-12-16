"""Hands-free run with a fake mic and a scripted model; prints timings (Wayland, needs grim)."""

import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from radsim.computer.session import ComputerSession
from radsim.computer.wayland import WaylandBackend
from radsim.live.agent import LiveAgent
from radsim.live.ambient import AmbientSession, DirectedFilter

marks = {}


class FakeModel:
    def __init__(self):
        self.calls = 0

    def stream_chat(
        self, messages, system_prompt=None, tools=None, max_tokens=None, request_options=None
    ):
        self.calls += 1
        marks.setdefault("model_called", time.perf_counter())
        if self.calls > 1:
            yield {
                "type": "final_response",
                "response": {"content": [{"type": "text", "text": "Put the note up. DONE"}]},
            }
            return
        tool_input = {
            "mode": "fast",
            "actions": [
                {
                    "action": "note",
                    "id": "hello",
                    "text": "hello",
                    "x": 480,
                    "y": 270,
                    "size": "large",
                }
            ],
            "screenshot": "never",
        }
        yield {
            "type": "final_response",
            "response": {
                "content": [
                    {"type": "tool_use", "id": "c1", "name": "computer", "input": tool_input}
                ]
            },
        }


folder = Path(tempfile.mkdtemp())
session = ComputerSession(
    WaylandBackend(), audit_path=folder / "a.jsonl", stop_file=folder / "stop"
)
session.start_live_view()
model = FakeModel()
logs = []


def log(t):
    logs.append((round((time.perf_counter() - t0) * 1000), t))


real_put = session.put_note


def put(note):
    real_put(note)
    marks.setdefault("note_" + note.id, time.perf_counter())


session.put_note = put
ambient = AmbientSession(
    str(Path(__file__).with_name("fake_mic.sh")),
    lambda i, a, e: LiveAgent(model, session, i, approve=a, on_event=e),
    session,
    filter=DirectedFilter(),
    state_dir=folder,
    log=log,
)
orig_hear = ambient.hear


def hear(line):
    if "middle" in line:
        marks["final_heard"] = time.perf_counter()
    if "partial: radsim put" in line:
        marks["partial_heard"] = time.perf_counter()
    orig_hear(line)


ambient.hear = hear
ambient.mic.on_line = hear
t0 = time.perf_counter()
ambient.turn_on()
marks["mic_sign"] = marks.get("note__radsim_mic")
time.sleep(3.5)
subprocess.run(["grim", "hands_free.png"])
status = json.loads((folder / "status.json").read_text())
ambient.turn_off()
ambient.close()
session.stop_live_view()


def ms(a, b):
    return round((marks[b] - marks[a]) * 1000, 1) if a in marks and b in marks else None


print(
    json.dumps(
        {
            "mic_sign_after_on_ms": round((marks["note__radsim_mic"] - t0) * 1000, 1),
            "partial_to_model_ms": ms("partial_heard", "model_called"),
            "final_to_note_ms": ms("final_heard", "note_hello"),
            "partial_to_note_ms": ms("partial_heard", "note_hello"),
            "model_calls": model.calls,
            "ignored": ambient.ignored,
            "status_after": status["class"],
            "log": logs,
        },
        indent=1,
    )
)
