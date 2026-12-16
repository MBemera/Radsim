"""Record a short demo of RadSim live mode on a Linux desktop.

SCRIPTED TEST MODEL. No real AI model is called. DemoModel stands in for
the model: it reads the request text it is given, finds the shopping
list's text box and Add button in the real screenshot by colour, and
writes computer calls as streamed JSON at a set speed (--ttft-ms and
--tps). Everything else is the real /live code path: the screen backend,
the live view, IntentStream, LiveAgent, ActionStream, the guard and real
input devices on the desktop.

The "voice" is the request pushed word by word at --wpm, the same way
the voice source in /live pushes partial text.

Run it inside a Wayland session (for example sway) with the shopping app
open (shopping_app.py). It writes demo.mp4 (recorded with wf-recorder at
real speed), captions.ass, and events.json to --out.
"""

import argparse
import base64
import io
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

REQUESTS = [
    "add milk and eggs to my shopping list then open a terminal and show me the date",
    "now close the terminal and add bread too",
    "open a terminal again and show me how long this computer has been on",
]
WHITE = (255, 255, 255)
ADD_GREEN = (22, 163, 74)


def find_box(picture, colour, tolerance=6, min_pixels=200):
    """Bounding box (x0, y0, x1, y1) of the biggest blob of one colour, or None."""
    import numpy

    pixels = numpy.asarray(picture.convert("RGB")).astype(int)
    mask = (abs(pixels - numpy.array(colour)) <= tolerance).all(axis=2)
    if mask.sum() < min_pixels:
        return None
    ys, xs = numpy.nonzero(mask)
    return int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max())


def centre(box):
    return (box[0] + box[2]) // 2, (box[1] + box[3]) // 2


class DemoModel:
    """SCRIPTED TEST MODEL with the stream_chat interface of a model client."""

    def __init__(self, ttft_ms, tps):
        self.ttft = ttft_ms / 1000
        self.char_s = 1 / (tps * 3.5)
        self.added = []
        self.terminal_open = False
        self.date_shown = False
        self.uptime_shown = False
        self.done_this_request = []

    def _latest(self, messages):
        request, image = "", None
        for message in messages:
            if message["role"] != "user" or not isinstance(message["content"], list):
                continue
            for block in message["content"]:
                if block.get("type") == "text" and "request" in block.get("text", ""):
                    request = block["text"]
                elif block.get("type") == "image":
                    image = block
                elif block.get("type") == "tool_result":
                    for inner in block.get("content") or []:
                        if isinstance(inner, dict) and inner.get("type") == "image":
                            image = inner
        return request, image

    def _plan(self, request, picture):
        words = re.findall(r"[a-z]+", request.lower().split(":", 1)[-1])
        actions, said = [], []
        if "close" in words and "terminal" in words and self.terminal_open:
            # Close first. The list then fills the screen again, so its box
            # and button are found anew in the next screenshot.
            self.terminal_open = False
            actions = [{"action": "key", "keys": "super+shift+q"}]
            said.append("closed the terminal")
        else:
            new_items = [w for w in ("milk", "eggs", "bread") if w in words and w not in self.added]
            if new_items:
                box, add = find_box(picture, WHITE), find_box(picture, ADD_GREEN)
                if box and add:
                    for item in new_items:
                        actions += [
                            {"action": "click", "x": centre(box)[0], "y": centre(box)[1]},
                            {"action": "type", "text": item},
                            {"action": "click", "x": centre(add)[0], "y": centre(add)[1]},
                        ]
                        self.added.append(item)
                    said.append("added " + " and ".join(new_items))
            if "terminal" in words and "close" not in words and not self.terminal_open:
                actions += [{"action": "key", "keys": "super+Return"}, {"action": "wait", "ms": 600}]
                self.terminal_open = True
                said.append("opened a terminal")
            elif "date" in words and self.terminal_open and not self.date_shown:
                actions += [{"action": "type", "text": "date"}, {"action": "key", "keys": "Return"}]
                self.date_shown = True
                said.append("ran date")
            elif "been" in words and "on" in words and self.terminal_open and not self.uptime_shown:
                actions += [{"action": "type", "text": "uptime -p"}, {"action": "key", "keys": "Return"}]
                self.uptime_shown = True
                said.append("ran uptime")
        self.done_this_request += said
        return actions, said

    def stream_chat(self, messages, system_prompt=None, tools=None, max_tokens=None, request_options=None):
        from PIL import Image

        start = time.perf_counter()
        request, image = self._latest(messages)
        picture = Image.open(io.BytesIO(base64.b64decode(image["source"]["data"]))) if image else None
        actions, said = self._plan(request, picture) if picture is not None else ([], [])
        when = start + self.ttft
        if not actions:
            done = bool(self.done_this_request) and "still speaking" not in request
            text = ("Done: " + ", ".join(self.done_this_request) + ".") if done else ""
            if done:
                self.done_this_request = []
            _sleep_until(when)
            if text:
                yield {"type": "text_delta", "text": text}
            yield {"type": "final_response", "response": {"content": [{"type": "text", "text": text}], "stop_reason": "end_turn"}}
            return
        tool_input = {"mode": "fast", "actions": actions}
        text = json.dumps(tool_input)
        for offset in range(0, len(text), 4):
            piece = text[offset : offset + 4]
            when += len(piece) * self.char_s
            _sleep_until(when)
            yield {"type": "tool_input_delta", "id": f"call_{len(messages)}", "name": "computer", "partial_json": piece}
        yield {
            "type": "final_response",
            "response": {"content": [{"type": "tool_use", "id": f"call_{len(messages)}", "name": "computer", "input": tool_input}], "stop_reason": "tool_use"},
        }


def _sleep_until(when):
    delay = when - time.perf_counter()
    if delay > 0:
        time.sleep(delay)


def _ass_time(seconds):
    seconds = max(0.0, seconds)
    return f"{int(seconds // 3600)}:{int(seconds % 3600 // 60):02d}:{seconds % 60:05.2f}"


def write_captions(path, events, end):
    """Two caption lines at the bottom: what the user has said, what RadSim did."""
    header = """[Script Info]
ScriptType: v4.00+
PlayResX: 1280
PlayResY: 720

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: You,DejaVu Sans,24,&H00FFFFFF,&H00FFFFFF,&H00000000,&HB0000000,0,0,0,0,100,100,0,0,3,10,0,1,30,30,64,1
Style: Rad,DejaVu Sans,22,&H0064E1FF,&H00FFFFFF,&H00000000,&HB0000000,0,0,0,0,100,100,0,0,3,10,0,1,30,30,16,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines = []
    for style, kind in (("You", "said"), ("Rad", "did")):
        items = [e for e in events if e["kind"] == kind]
        for index, item in enumerate(items):
            stop = items[index + 1]["t"] if index + 1 < len(items) else end
            label = "You (speaking): " if kind == "said" else "RadSim: "
            lines.append(f"Dialogue: 0,{_ass_time(item['t'])},{_ass_time(stop)},{style},,0,0,0,,{label}{item['text']}")
    Path(path).write_text(header + "\n".join(lines) + "\n")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default="demo-out")
    parser.add_argument("--wpm", type=int, default=140)
    parser.add_argument("--ttft-ms", type=int, default=350)
    parser.add_argument("--tps", type=float, default=90)
    parser.add_argument("--lead-s", type=float, default=3.0, help="quiet seconds at the start of the video")
    parser.add_argument("--pause-s", type=float, default=3.0, help="quiet seconds between requests and at the end")
    args = parser.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    from radsim.live.agent import LiveAgent
    from radsim.live.intent import IntentStream
    from radsim.tools import computer as computer_tool

    session = computer_tool.get_session()
    session.start_live_view()
    video = out / "raw.mp4"
    recorder = subprocess.Popen(["wf-recorder", "-y", "-D", "-f", str(video), "-r", "30"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    t0 = time.monotonic() + 0.15  # wf-recorder starts capturing a moment after launch
    events = []
    lock = threading.Lock()

    def log(kind, text):
        with lock:
            events.append({"t": round(time.monotonic() - t0, 3), "kind": kind, "text": text})

    log("did", "live mode on a Linux desktop (Sway). Real speed, no edits.")
    time.sleep(args.lead_s)
    model = DemoModel(args.ttft_ms, args.tps)
    runs = []

    for request in REQUESTS:
        log("did", "listening")
        intent = IntentStream()

        def speak():
            words = request.split()
            for index in range(1, len(words) + 1):
                text = " ".join(words[:index])
                intent.push(text, final=index == len(words))
                log("said", text + ("" if index == len(words) else " ..."))
                if index < len(words):
                    time.sleep(60 / args.wpm)

        def on_event(kind, data):
            if kind == "action":
                action = data["action"]
                name = action.get("action")
                detail = {"type": f"typed \"{action.get('text')}\"", "key": f"pressed {action.get('keys')}", "click": "clicked"}.get(name)
                if detail and data.get("state") == "running":
                    log("did", detail)
                elif detail:
                    log("did", f"holding: {detail.replace('pressed', 'press').replace('typed', 'type')} ({data.get('state')})")
            elif kind == "waiting":
                log("did", str(data))
            elif kind == "turn":
                log("turn", json.dumps(data))

        talker = threading.Thread(target=speak)
        t_start = time.monotonic() - t0
        talker.start()
        agent = LiveAgent(model, session, intent, approve=lambda reasons, actions: False, on_event=on_event)
        result = agent.run(wait_s=30)
        talker.join()
        t_done = time.monotonic() - t0
        log("did", result.get("text") or ("done" if result.get("success") else "stopped"))
        said = [e for e in events if e["kind"] == "said" and e["t"] >= t_start]
        acted = [e for e in events if e["kind"] == "did" and e["t"] >= t_start and e["text"] not in ("listening",)]
        runs.append({
            "request": request,
            "started_s": round(t_start, 3),
            "last_word_s": said[-1]["t"] if said else None,
            "first_action_s": acted[0]["t"] if acted else None,
            "done_s": round(t_done, 3),
            "done_after_last_word_ms": round((t_done - said[-1]["t"]) * 1000) if said else None,
            "first_action_before_last_word_ms": round((said[-1]["t"] - acted[0]["t"]) * 1000) if said and acted else None,
            "turns": agent.turns,
            "result": result.get("success"),
        })
        time.sleep(args.pause_s)

    recorder.send_signal(signal.SIGINT)  # wf-recorder finishes the file on SIGINT
    try:
        recorder.wait(timeout=20)
    except subprocess.TimeoutExpired:
        recorder.kill()
    session.stop_live_view()
    end = time.monotonic() - t0
    write_captions(out / "captions.ass", events, end)
    summary = {"model": "SCRIPTED TEST MODEL (no real AI model)", "wpm": args.wpm, "ttft_ms": args.ttft_ms,
               "tokens_per_s": args.tps, "runs": runs, "events": events}
    (out / "events.json").write_text(json.dumps(summary, indent=1))
    print(json.dumps({k: v for k, v in summary.items() if k != "events"}, indent=1))


if __name__ == "__main__":
    sys.exit(main())
