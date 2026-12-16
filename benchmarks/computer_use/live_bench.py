"""Simulated benchmark: classic loop against the live loop.

SIMULATED MODEL. No real model is called. A scripted model "looks" at the
real screenshot (it finds the targets by colour), then writes a computer
call as JSON at a set speed: time to first token (--ttft-ms) and tokens
per second (--tps, about 3.5 characters per token). Everything else is
real: the screen backend, the target app, the input devices, the guard.

Three ways to run the same task (click N targets, type a word, press
Enter):

* classic: the model's whole reply arrives, then RadSim runs it
  (what every computer-use agent does today).
* streamed: actions run while the model is still writing (ActionStream).
* spoken: the request arrives word by word (150 words a minute). The live
  loop starts on the partial request; Enter is held until the user has
  finished, then runs.

Times are from the user's last word (or the request, for typed input) to
the app seeing every click, and to the app seeing Enter.
"""

import argparse
import base64
import io
import json
import os
import random
import statistics
import sys
import threading
import time
from pathlib import Path

from benchmarks.computer_use.bench import App, locate_targets

REQUEST = "click the coloured squares one by one, then type hello in the box and press enter"


class ScriptedModel:
    """A stand-in for a model client with the same stream_chat interface."""

    def __init__(self, layout, clicks, ttft_ms, tps, stream_deltas, seed):
        self.layout = layout
        self.clicks = clicks
        self.ttft = ttft_ms / 1000
        self.char_s = 1 / (tps * 3.5)
        self.stream_deltas = stream_deltas
        self.rng = random.Random(seed)
        self.calls = 0

    def stream_chat(self, messages, system_prompt=None, tools=None, max_tokens=None, request_options=None):
        from PIL import Image

        self.calls += 1
        start = time.perf_counter()
        image = None
        for message in reversed(messages):
            if message["role"] == "user" and isinstance(message["content"], list):
                for block in message["content"]:
                    if block.get("type") == "image":
                        image = block
                        break
            if image:
                break
        did_act = any(
            b.get("type") == "tool_use" for m in messages if m["role"] == "assistant" for b in m["content"]
        )
        if did_act or image is None:
            _sleep_until(start + self.ttft)
            yield {"type": "text_delta", "text": "Done."}
            yield {"type": "final_response", "response": {"content": [{"type": "text", "text": "Done."}], "stop_reason": "end_turn"}}
            return
        picture = Image.open(io.BytesIO(base64.b64decode(image["source"]["data"]))).convert("RGB")
        targets = locate_targets(picture, self.layout)
        ids = list(targets)
        self.rng.shuffle(ids)
        actions = [{"action": "click", "x": targets[i][0], "y": targets[i][1]} for i in ids[: self.clicks]]
        actions += [{"action": "type", "text": "hello"}, {"action": "key", "keys": "Return"}]
        tool_input = {"mode": "fast", "actions": actions}
        text = json.dumps(tool_input)
        when = start + self.ttft
        if self.stream_deltas:
            for offset in range(0, len(text), 4):
                piece = text[offset : offset + 4]
                when += len(piece) * self.char_s
                _sleep_until(when)
                yield {"type": "tool_input_delta", "id": "call_1", "name": "computer", "partial_json": piece}
        else:
            _sleep_until(when + len(text) * self.char_s)
        yield {
            "type": "final_response",
            "response": {
                "content": [{"type": "tool_use", "id": "call_1", "name": "computer", "input": tool_input}],
                "stop_reason": "tool_use",
            },
        }


def _sleep_until(when):
    delay = when - time.perf_counter()
    if delay > 0:
        time.sleep(delay)


def speak(intent, text, wpm):
    words = text.split()
    gap = 60 / wpm
    for index in range(1, len(words) + 1):
        intent.push(" ".join(words[:index]), final=index == len(words))
        if index < len(words):
            time.sleep(gap)
    return time.monotonic()


def one_run(session, display, how, seed, args, folder):
    from radsim.live.agent import LiveAgent
    from radsim.live.intent import IntentStream

    for attempt in range(5):
        try:
            app = App(display, seed, 0, False, folder)
            break
        except SystemExit:
            time.sleep(0.3)
    else:
        raise SystemExit("target app did not start")
    session.seen_frame = None
    session.scaler = None
    # Setup, not timed: wait until the app is fully on screen.
    from benchmarks.computer_use.bench import decode

    for _ in range(50):
        shot = session.run({"actions": [{"action": "screenshot"}], "mode": "fast", "screenshot": "always"})
        if len(locate_targets(decode(shot), app.layout)) == len(app.layout["targets"]):
            break
        time.sleep(0.05)
    session.seen_frame = None
    app.new_events()
    try:
        model = ScriptedModel(app.layout, args.clicks, args.ttft_ms, args.tps, how != "classic", seed)
        intent = IntentStream()
        approvals = []
        agent = LiveAgent(model, session, intent, approve=lambda reasons, acts: approvals.append(reasons) or True)
        if how == "spoken":
            spoken_end = {}
            talker = threading.Thread(target=lambda: spoken_end.setdefault("t", speak(intent, REQUEST, args.wpm)))
            talker.start()
        else:
            intent.push(REQUEST, final=True)
        t_request = time.monotonic()
        result = agent.run(wait_s=30)
        if how == "spoken":
            talker.join()
            t_request = spoken_end["t"]
        events = app.wait_events(lambda ev: any(e["type"] == "key" and e.get("keysym") == 0xFF0D for e in ev), 2.0)
        presses = [e["t"] for e in events if e["type"] == "press"]
        enter = [e["t"] for e in events if e["type"] == "key" and e.get("keysym") == 0xFF0D]
        typed = "".join(e.get("text", "") for e in events if e["type"] == "key" and e.get("keysym") != 0xFF0D)
        ok = len(presses) >= args.clicks and typed == "hello" and len(enter) == 1
        if how == "spoken":
            # Enter must not come before the user finished speaking.
            ok = ok and enter and enter[0] >= t_request - 0.005
        turn = agent.turns[0] if agent.turns else {}
        return {
            "ok": bool(ok),
            "clicks_done_ms": round((max(presses[: args.clicks]) - t_request) * 1000, 1) if len(presses) >= args.clicks else None,
            "enter_ms": round((enter[0] - t_request) * 1000, 1) if enter else None,
            "first_action_ms": turn.get("first_action_ms"),
            "model_ms": turn.get("model_ms"),
            "turn_ms": turn.get("turn_ms"),
            "result": result.get("success"),
            "approvals": len(approvals),
        }
    finally:
        app.stop()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--backend", choices=["x11", "wayland", "portal"], default="wayland")
    parser.add_argument("--display", default=":0", help="X display the target app opens on")
    parser.add_argument("--trials", type=int, default=5)
    parser.add_argument("--clicks", type=int, default=5)
    parser.add_argument("--ttft-ms", type=float, default=450)
    parser.add_argument("--tps", type=float, default=90)
    parser.add_argument("--wpm", type=float, default=150)
    parser.add_argument("--live-view", action="store_true")
    parser.add_argument("--out", default=None)
    args = parser.parse_args()

    from radsim.computer.backend import open_backend
    from radsim.computer.session import ComputerSession

    folder = Path("/tmp/radsim-live-bench")
    folder.mkdir(exist_ok=True)
    session = ComputerSession(open_backend(args.backend), audit_path=folder / "audit.jsonl", stop_file=folder / "stop")
    if args.live_view:
        session.start_live_view()
    report = {"simulated_model": {"ttft_ms": args.ttft_ms, "tokens_per_s": args.tps, "wpm": args.wpm},
              "backend": session.backend.name, "live_view": args.live_view, "clicks": args.clicks, "runs": {}}
    try:
        for how in ("classic", "streamed", "spoken"):
            runs = [one_run(session, args.display, how, 100 + trial, args, folder) for trial in range(args.trials)]
            report["runs"][how] = runs
            good = [r for r in runs if r["clicks_done_ms"] is not None]
            summary = {
                "pass": f"{sum(r['ok'] for r in runs)}/{len(runs)}",
                "clicks_done_ms": statistics.median([r["clicks_done_ms"] for r in good]) if good else None,
                "enter_ms": statistics.median([r["enter_ms"] for r in runs if r["enter_ms"] is not None] or [0]),
                "first_action_ms": statistics.median([r["first_action_ms"] for r in runs if r["first_action_ms"]] or [0]),
            }
            report.setdefault("summary", {})[how] = summary
            print(how, json.dumps(summary), flush=True)
    finally:
        session.close()
    out = args.out or str(Path(__file__).with_name(f"live_results-{args.backend}.json"))
    Path(out).write_text(json.dumps(report, indent=1))
    print("wrote", out)


if __name__ == "__main__":
    sys.exit(main())
