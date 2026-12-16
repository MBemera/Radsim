"""How much of each model request is new: the old live loop against the new one.

The old live loop replaced every older screenshot with text and dropped
old steps on every turn, and sent a full screenshot each time. The new
loop keeps the history append-only between batch clean-ups and sends only
the changed part of the screen. A provider with a prompt cache (DeepSeek
has one, on by default) reads the unchanged start of a request from its
cache, so what costs time is the NEW part of each request.

Offline (default): runs both loops on a fake 1920x1080 screen with a
scripted model, and reports per step:
- fresh_kb: request bytes after the part shared with the request before
  (what the provider has to read again),
- fresh_mpx: new screenshot pixels in the request (image tokens scale with
  pixels, not with PNG bytes).

--real: sends the recorded requests of both loops to the pinned model
(DeepSeek V4.1 Flash 1214 through OpenRouter, OPENROUTER_API_KEY), with
max_tokens 1 and no tools run, and reports time to first token and the
cached tokens the provider reports. Nothing on your screen is touched.

    python benchmarks/computer_use/loop_design.py --steps 12
    python benchmarks/computer_use/loop_design.py --steps 12 --real
"""

import argparse
import base64
import json
import statistics
import struct
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from radsim.computer.frames import Frame  # noqa: E402
from radsim.computer.session import ComputerSession  # noqa: E402
from radsim.live import agent as agent_module  # noqa: E402
from radsim.live.agent import REMOVED_IMAGE, LiveAgent  # noqa: E402
from radsim.live.intent import IntentStream  # noqa: E402

W, H = 1920, 1080


def _frame(seed):
    """A screen with some texture, so crops and full frames are real images."""
    row = bytes((x * 7 + seed * 31) % 256 for x in range(W * 4))
    return Frame(W, H, row * H, W * 4, "BGRX")


def _paint(frame, box, value):
    raw = bytearray(frame.raw)
    left, top, right, bottom = box
    for y in range(top, bottom):
        raw[y * frame.stride + left * 4 : y * frame.stride + right * 4] = bytes([value]) * ((right - left) * 4)
    return Frame(frame.width, frame.height, bytes(raw), frame.stride, frame.pixel_format)


class Screen:
    """Each click opens a 240x120 menu there; every fourth click loads a new page."""

    name = "bench"
    width, height = W, H

    def __init__(self):
        self.frame = _frame(0)
        self.clicks = 0
        self.cursor = (0, 0)

    def capture(self):
        return self.frame

    def click(self, x, y, button=1, count=1):
        self.cursor = (x, y)
        self.clicks += 1
        if self.clicks % 4 == 0:
            self.frame = _frame(self.clicks)
        else:
            left, top = min(int(x), W - 240), min(int(y), H - 120)
            self.frame = _paint(self.frame, (left, top, left + 240, top + 120), 40 + self.clicks)

    def move(self, x, y):
        self.cursor = (x, y)

    def button(self, number, press):
        pass

    def scroll(self, *a, **k):
        pass

    def type_text(self, text):
        pass

    def keysym(self, name):
        return name

    def key_combo(self, keys):
        pass

    def pointer(self):
        return self.cursor

    def keys_down(self, names):
        return False

    def active_window_title(self):
        return ""

    def sync(self):
        pass


class Model:
    def __init__(self, steps):
        self.steps = steps
        self.requests = []

    def stream_chat(self, messages, system_prompt=None, tools=None, max_tokens=None, request_options=None):
        self.requests.append(json.loads(json.dumps(messages)))
        n = len(self.requests)
        if n > self.steps:
            yield {"type": "final_response", "response": {"content": [{"type": "text", "text": "Done."}]}}
            return
        tool_input = {"mode": "fast", "actions": [{"action": "click", "x": 100 + 61 * n % 600, "y": 80 + 37 * n % 400}]}
        yield {"type": "final_response", "response": {
            "content": [{"type": "tool_use", "id": f"c{n}", "name": "computer", "input": tool_input}]}}


class OldLoop(LiveAgent):
    """The history policy before this change: newest screenshot only, trimmed every turn."""

    def _tidy(self, trim=False):
        newest = None
        for message in self.messages:
            if message["role"] == "user" and isinstance(message["content"], list):
                for index, block in enumerate(message["content"]):
                    if block.get("type") == "image":
                        if newest is not None:
                            m, i = newest
                            m["content"][i] = dict(REMOVED_IMAGE)
                        newest = (message, index)
        if trim:
            while len(self.messages) > agent_module.BASE + 2 * agent_module.KEEP_EXCHANGES:
                del self.messages[agent_module.BASE : agent_module.BASE + 2]
        return True


def _pixels(block):
    data = base64.b64decode(block["source"]["data"])
    width, height = struct.unpack(">II", data[16:24])
    return width * height


def _measure(requests):
    rows, seen_images = [], set()
    previous = []
    for request in requests:
        parts = [json.dumps(m, sort_keys=True) for m in request]
        same = 0
        while same < min(len(parts), len(previous)) and parts[same] == previous[same]:
            same += 1
        fresh = sum(len(p) for p in parts[same:])
        new_px = 0
        for message in request:
            for block in message["content"] if isinstance(message["content"], list) else []:
                if block.get("type") == "image":
                    key = block["source"]["data"][-64:] + str(len(block["source"]["data"]))
                    if key not in seen_images:
                        seen_images.add(key)
                        new_px += _pixels(block)
        rows.append({"total_kb": sum(len(p) for p in parts) / 1024, "fresh_kb": fresh / 1024, "fresh_mpx": new_px / 1e6})
        previous = parts
    return rows


def _run(kind, steps):
    with tempfile.TemporaryDirectory() as tmp:
        session = ComputerSession(Screen(), audit_path=Path(tmp) / "a.jsonl", stop_file=Path(tmp) / "stop")
        intent = IntentStream()
        intent.push("open each menu along the top and check it", final=True)
        model = Model(steps)
        cls, delta = (OldLoop, False) if kind == "old" else (LiveAgent, True)
        agent = cls(model, session, intent, delta=delta, warm=False, max_turns=steps + 2)
        agent.run(wait_s=1)
        return model.requests, [t["turn_ms"] for t in agent.turns if "turn_ms" in t]


def _real(requests):
    """Time each recorded request against the pinned model (max_tokens 1)."""
    from radsim.computer.model import computer_use_client
    from radsim.live.agent import LIVE_SYSTEM_PROMPT, computer_tool_definition

    client = computer_use_client()
    client.session_key = f"radsim-bench-{int(time.time())}"
    out = []
    for request in requests:
        started = time.perf_counter()
        first = None
        usage = {}
        for chunk in client.stream_chat(request, LIVE_SYSTEM_PROMPT, [computer_tool_definition()], 1):
            if first is None and chunk.get("type") in ("text_delta", "tool_input_delta"):
                first = time.perf_counter() - started
            if chunk.get("type") == "final_response":
                usage = chunk["response"].get("usage") or {}
        total = time.perf_counter() - started
        out.append({"ttft_ms": round((first or total) * 1000), "input": usage.get("input_tokens"),
                    "cached": usage.get("cache_read_input_tokens")})
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--steps", type=int, default=12)
    parser.add_argument("--real", action="store_true", help="time the requests against the pinned model")
    args = parser.parse_args()
    results = {}
    for kind in ("old", "new"):
        requests, turn_ms = _run(kind, args.steps)
        rows = _measure(requests)
        later = rows[1:]  # the first request is new for both
        results[kind] = {
            "requests": len(rows),
            "median_fresh_kb": round(statistics.median(r["fresh_kb"] for r in later), 1),
            "median_fresh_mpx": round(statistics.median(r["fresh_mpx"] for r in later), 3),
            "median_total_kb": round(statistics.median(r["total_kb"] for r in later), 1),
            "sum_fresh_mpx": round(sum(r["fresh_mpx"] for r in later), 2),
            "median_local_step_ms": round(statistics.median(turn_ms), 1),  # act, settle, look, encode; model is instant here
        }
        if args.real:
            timed = _real(requests)
            results[kind]["median_ttft_ms"] = statistics.median(t["ttft_ms"] for t in timed[1:])
            results[kind]["cached_share"] = round(
                sum(t["cached"] or 0 for t in timed[1:]) / max(1, sum(t["input"] or 0 for t in timed[1:])), 3)
    old, new = results["old"], results["new"]
    results["fresh_kb_ratio"] = round(old["median_fresh_kb"] / max(new["median_fresh_kb"], 0.001), 1)
    results["fresh_pixels_ratio"] = round(old["sum_fresh_mpx"] / max(new["sum_fresh_mpx"], 0.001), 1)
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
