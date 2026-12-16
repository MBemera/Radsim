"""The live loop: start on a partial request and act while the model writes.

A classic agent turn is: take a screenshot, send it, wait for the whole
reply, run the actions, wait for the screen, take a screenshot again.
Skydive cuts that down in three places, and LiveAgent does the same with
any model RadSim can talk to:

1. Start early. The first model call goes out as soon as the request is
   "ready" (see intent.py), not when the user has finished. Later text is
   sent as an update on the next turn.
2. Act while generating. The computer tool's JSON is parsed as it streams
   (stream_parser.py) and each action is run the moment it is complete
   (ActionStream), on a worker thread so reading the stream never waits.
3. Keep the loop light. Only the newest screenshot stays in the history,
   and the screen side (live view, early encode) is already watching.

Safety does not get faster: every action goes through the guard, actions
that send or submit wait until the user has finished, anything that
needs a yes pauses for approve(), and the stop file or Escape bind ends
the run.
"""

import time
from concurrent.futures import ThreadPoolExecutor

from .stream_parser import ToolInputStream

LIVE_SYSTEM_PROMPT = """You control the user's computer, live, with the computer tool.

The user may still be speaking. Their request can grow while you work, and you will get an update when it does.
- Start at once with safe steps: look, open apps, move around, click into fields, type drafts.
- Do not send, post, buy, delete or submit until the request is final. RadSim pauses those actions anyway.
- In every computer call, write "mode" and "confirm_reason" (when the batch sends, posts, pays, deletes or submits) BEFORE "actions". Each action runs the moment you finish writing it, so put the actions in order and write them without delay.
- Put several actions in one call. Coordinates are pixels in the newest screenshot.
- To click a labelled control (a button, menu item, link, check box or field), give "target" with its visible name instead of x and y, for example {"action": "click", "target": "Save"}. It is faster, needs no fresh screenshot, and does not miss if the window moved. Use x and y for things with no name, such as a spot in a picture or a canvas.
- To start an app, use {"action": "open_app", "app": "Firefox"}. To draw (a whiteboard, a signature-free sketch), use {"action": "path", "points": [[x,y], ...]}: the mouse button is held along the points.
- To show the user something, write on their screen with notes. {"action": "note", "id": "score", "text": "...", "x": 40, "y": 40, "color": "green"} puts a card there; the same id later replaces it, which is how you keep a counter, a caption or a running analysis up to date. A note can sit beside a control ("target" instead of x and y), mark an area ("box": [x1,y1,x2,y2]) or be a drawn line ("points"). {"action": "clear_notes"} removes them. Notes never touch the apps under them and need no yes.
- To follow something over time (captions beside speakers, a word or lie counter, play-by-play, a test loop "for an hour"), do the first update, then end your reply with the word WATCHING. RadSim sends you a new screenshot when the screen changes, plus any speech heard from the screen, until the time is up or the user stops you. Reply WATCHING with no tool call when nothing needs changing. Reply DONE when the task is over.
- Never play for real money, place bets, or buy or sell shares, crypto or other assets, even when asked: say you cannot.
- If a result says PAUSED, wait for the user. If it says STOPPED, stop and say so.
- When the task is done, reply with one short sentence and no tool call.
"""

PARTIAL_HOLD = "Waiting for you to finish"
FINISH_WAIT_S = 30  # how long a held send waits for the user to finish speaking
WATCH_WORD = "WATCHING"
DONE_WORD = "DONE"
WATCH_GAP_S = 1.5  # at most one look per this many seconds while watching
WATCH_IDLE_S = 8.0  # look anyway after this long, even with no change
DEFAULT_WATCH_S = 15 * 60
MAX_WATCH_S = 4 * 3600
KEEP_EXCHANGES = 12  # model calls kept in the history while watching


def parse_duration(text, default=None):
    """'for an hour', 'for 20 minutes', 'for 90 seconds' -> seconds."""
    import re

    match = re.search(r"\bfor\s+(an?|one|\d+(?:\.\d+)?)\s*(hours?|hrs?|h|minutes?|mins?|m|seconds?|secs?|s)\b", text, re.I)
    if not match:
        return default
    amount = 1.0 if match.group(1).lower() in ("a", "an", "one") else float(match.group(1))
    unit = match.group(2).lower()
    seconds = amount * (3600 if unit.startswith("h") else 60 if unit.startswith("m") else 1)
    return max(1.0, min(MAX_WATCH_S, seconds))


def computer_tool_definition():
    """The low-level screen tool, given only to the pinned computer-use model."""
    from ..tools.definitions import SCREEN_TOOL_DEFINITION

    return SCREEN_TOOL_DEFINITION


class _StreamedCall:
    """One computer call being run while the model writes it."""

    def __init__(self, session, intent, mode_hint, on_event):
        self.session = session
        self.intent = intent
        self.on_event = on_event
        self.parser = ToolInputStream()
        self.worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="radsim-live-act")
        self.stream = None
        self.mode = mode_hint
        self.confirm_reason = ""
        self.fed = 0
        self.t_first_action = None

    def _open(self):
        self.stream = self.session.open_stream(
            mode=self.mode, partial_intent=not self.intent.final, confirm_reason=self.confirm_reason,
        )

    def _feed(self, raw):
        if self.stream is None:
            self._open()
        self.stream.set_partial_intent(not self.intent.final)
        if self.confirm_reason:
            self.stream.confirm_reason = self.confirm_reason
        state = self.stream.feed(raw)
        if self.t_first_action is None and self.stream.actions:
            self.t_first_action = time.perf_counter()
        self.on_event("action", {"action": raw, "state": state})

    def text(self, partial_json):
        for event in self.parser.feed(partial_json):
            if event[0] == "field":
                _, key, value = event
                if key == "mode" and value in ("default", "fast") and self.stream is None:
                    self.mode = value
                elif key == "confirm_reason" and isinstance(value, str):
                    self.confirm_reason = value
            else:
                self.fed += 1
                self.worker.submit(self._feed, event[1])

    def finish(self, tool_input):
        """Wait for the actions, then settle and look. Returns the result."""
        screenshot = tool_input.get("screenshot", "auto")
        settle = tool_input.get("settle", "auto")
        self.confirm_reason = tool_input.get("confirm_reason", self.confirm_reason) or ""

        def done():
            if self.stream is None:
                self._open()
            # Actions the stream parser missed (it never guesses) still run.
            for raw in (tool_input.get("actions") or [])[self.fed :]:
                self._feed(raw)
            return self.stream.finish(screenshot=screenshot, settle=settle), list(self.stream.not_run)

        try:
            return self.worker.submit(done).result()
        finally:
            self.worker.shutdown(wait=False)


class LiveAgent:
    def __init__(self, client, session, intent, approve=None, on_event=None, max_turns=40, max_tokens=2048,
                 heard=None, watch_s=None, clock=time.monotonic):
        self.heard = heard  # ScreenAudio: speech heard from the screen (videos, calls)
        self.watch_s = watch_s  # time limit once the model says WATCHING
        self.clock = clock
        self.stop_requested = False  # set by stop(); checked between model calls
        self.client = client
        self.session = session
        self.intent = intent
        self.approve = approve or (lambda reasons, actions: False)
        self.on_event = on_event or (lambda kind, data: None)
        self.max_turns = max_turns
        self.max_tokens = max_tokens
        self.tools = [computer_tool_definition()]
        self.messages = []
        self.sent_version = -1
        self.turns = []  # timing per model call

    # -- history -----------------------------------------------------------------

    def _intent_block(self):
        text, final, version = self.intent.snapshot()
        self.sent_version = version
        label = "The user's request" if final else "The user's request so far (they are still speaking)"
        return {"type": "text", "text": f"{label}: {text}"}

    def _keep_newest_image(self):
        newest = None
        for message in self.messages:
            if message["role"] == "user" and isinstance(message["content"], list):
                for index, block in enumerate(message["content"]):
                    if block.get("type") == "image":
                        if newest is not None:
                            m, i = newest
                            m["content"][i] = {"type": "text", "text": "[older screenshot removed]"}
                        newest = (message, index)

    def stop(self):
        """Stop after the current step (the user said stop or turned RadSim off)."""
        self.stop_requested = True
        kill = getattr(self.session, "kill_switch", None)
        if kill is not None and hasattr(kill, "request_stop"):
            kill.request_stop()
        self.intent.close()

    def _trim(self):
        """Keep the request and the newest exchanges (long watches and loops)."""
        while len(self.messages) > 1 + 2 * KEEP_EXCHANGES:
            del self.messages[1:3]

    def _watch_update(self, deadline):
        """Wait for something new on screen (or in its sound), then show it."""
        session = self.session
        last = self.clock()
        gap = getattr(self, "_last_look", None)
        if gap is not None and last - gap < WATCH_GAP_S:
            time.sleep(WATCH_GAP_S - (last - gap))
        while not self.stop_requested:
            now = self.clock()
            if now >= deadline:
                return None
            version = self.intent.snapshot()[2]
            if version != self.sent_version:
                break
            heard = self.heard.peek() if self.heard is not None else ""
            view = getattr(session, "view", None)
            seen = getattr(session, "seen_frame", None)
            if view is not None and seen is not None:
                changed = view.wait_change(seen, min(WATCH_GAP_S, deadline - now))[1]
            else:
                time.sleep(min(WATCH_GAP_S, max(0.0, deadline - now)))
                changed = True
            if changed or heard or self.clock() - last >= WATCH_IDLE_S:
                break
        if self.stop_requested:
            return None
        shot = session.run({"actions": [{"action": "screenshot"}], "mode": "fast", "screenshot": "always"})
        self._last_look = self.clock()
        content = []
        if self.intent.snapshot()[2] != self.sent_version:
            content.append(self._intent_block())
        heard = self.heard.take() if self.heard is not None else ""
        left = max(0, int(deadline - self.clock()))
        note = f"Still watching ({left} s left). Update your notes if anything changed; reply WATCHING if nothing did, or DONE."
        if heard:
            note += f" Heard from the screen since the last look: {heard}"
        content.append({"type": "text", "text": note})
        image = _image_block(shot)
        if image:
            content.append(image)
        return content

    # -- the loop ----------------------------------------------------------------

    def run(self, wait_s=None):
        """Run until the model says it is done, the user stops it, or the turn cap."""
        if not self.intent.wait_ready(timeout=wait_s):
            return {"success": False, "error": "No request was given."}
        first = self.session.run({"actions": [{"action": "screenshot"}], "mode": "fast", "screenshot": "always"})
        content = [self._intent_block()]
        image = _image_block(first)
        if image:
            content.append(image)
        self.messages.append({"role": "user", "content": content})
        final_text = ""
        watch_deadline = None
        turns_left = self.max_turns
        while turns_left > 0:
            turns_left -= 1
            if self.stop_requested:
                return {"success": False, "stopped": True, "text": final_text or "Stopped.", "turns": self.turns}
            response, timing, results, stop = self._turn()
            self.turns.append(timing)
            final_text = "".join(b.get("text", "") for b in response["content"] if b.get("type") == "text")
            if stop:
                return {"success": False, "stopped": True, "text": final_text, "turns": self.turns}
            words = final_text.strip().upper()
            if results is None and words.endswith(DONE_WORD) and watch_deadline is not None:
                return {"success": True, "text": final_text.strip()[: -len(DONE_WORD)].strip() or "Done.", "turns": self.turns}
            if words.endswith(WATCH_WORD):
                if watch_deadline is None:
                    text = self.intent.snapshot()[0]
                    seconds = self.watch_s or parse_duration(text, DEFAULT_WATCH_S)
                    watch_deadline = self.clock() + seconds
                    turns_left = max(turns_left, int(seconds / max(WATCH_GAP_S, 0.1)) + 1)
                    self.on_event("waiting", f"Watching for up to {int(seconds)} s")
                if results is not None:
                    # The results go with the next look, in one message.
                    self.messages.append({"role": "user", "content": results})
                    results = None
                update = self._watch_update(watch_deadline)
                if update is None:
                    stopped = self.stop_requested
                    return {"success": not stopped, "stopped": stopped, "text": "Stopped watching." if stopped else "Watch time is up.", "turns": self.turns}
                if self.messages[-1]["role"] == "user":
                    self.messages[-1]["content"] = list(self.messages[-1]["content"]) + update
                else:
                    self.messages.append({"role": "user", "content": update})
                self._keep_newest_image()
                self._trim()
                continue
            if results is None:
                # No tool call: done, unless the user has said more since.
                text, final, version = self.intent.snapshot()
                if version != self.sent_version:
                    self.messages.append({"role": "user", "content": [self._intent_block()]})
                    continue
                if not final and self.intent.wait_change(version, timeout=10):
                    self.messages.append({"role": "user", "content": [self._intent_block()]})
                    continue
                return {"success": True, "text": final_text, "turns": self.turns}
            if self.intent.snapshot()[2] != self.sent_version:
                results.append(self._intent_block())
            self.messages.append({"role": "user", "content": results})
            self._keep_newest_image()
            if watch_deadline is not None:
                self._trim()
        return {"success": False, "error": f"Stopped after {self.max_turns} model calls.", "turns": self.turns}

    def _turn(self):
        t0 = time.perf_counter()
        calls = {}  # tool id -> _StreamedCall
        order = []
        timing = {"first_token_ms": None, "first_action_ms": None}
        response = None
        for chunk in self.client.stream_chat(self.messages, LIVE_SYSTEM_PROMPT, self.tools, self.max_tokens):
            if timing["first_token_ms"] is None and chunk.get("type") in ("text_delta", "tool_input_delta"):
                timing["first_token_ms"] = round((time.perf_counter() - t0) * 1000, 1)
            if chunk.get("type") == "tool_input_delta" and chunk.get("name") == "computer":
                key = chunk.get("id") or f"#{len(order)}"
                if key not in calls:
                    calls[key] = _StreamedCall(self.session, self.intent, "fast", self.on_event)
                    order.append(key)
                calls[key].text(chunk.get("partial_json") or "")
            elif chunk.get("type") == "text_delta":
                self.on_event("text", chunk.get("text", ""))
            elif chunk.get("type") == "final_response":
                response = chunk["response"]
        timing["model_ms"] = round((time.perf_counter() - t0) * 1000, 1)
        self.messages.append({"role": "assistant", "content": response["content"]})
        uses = [b for b in response["content"] if b.get("type") == "tool_use"]
        if not uses:
            return response, timing, None, False
        results, images, stop = [], [], False
        for index, use in enumerate(uses):
            if stop:
                results.append(_tool_result(use["id"], {"success": False, "error": "STOPPED: not run."}))
                continue
            if use.get("name") != "computer":
                results.append(_tool_result(use["id"], {"success": False, "error": "Only the computer tool works in live mode."}))
                continue
            call = calls.get(use["id"]) or (calls.get(order[index]) if index < len(order) else None)
            tool_input = use.get("input") or {}
            if call is not None:
                result, not_run = call.finish(tool_input)
                if call.t_first_action and timing["first_action_ms"] is None:
                    timing["first_action_ms"] = round((call.t_first_action - t0) * 1000, 1)
            else:
                # The provider did not stream tool input: run it the classic way.
                result, not_run = self.session.run(tool_input), []
            result = self._after_pause(result, not_run, tool_input)
            stop = bool(result.get("stopped"))
            image = _image_block(result)
            results.append(_tool_result(use["id"], result))
            if image:
                images = [image]
        timing["turn_ms"] = round((time.perf_counter() - t0) * 1000, 1)
        self.on_event("turn", timing)
        return response, timing, results + images, stop

    def _after_pause(self, result, not_run, tool_input):
        """A held action: wait for the user to finish, or ask for their yes."""
        if not result.get("needs_approval") or not not_run:
            return result
        reasons = result.get("reasons") or []
        if any(PARTIAL_HOLD in reason for reason in reasons):
            if not self.intent.final:
                self.on_event("waiting", "Waiting for you to finish before sending")
                deadline = time.monotonic() + FINISH_WAIT_S
                while not self.intent.final and not self.intent.closed and time.monotonic() < deadline:
                    self.intent.wait_change(self.intent.snapshot()[2], timeout=deadline - time.monotonic())
            if not self.intent.final:
                return result
            # The user has finished: the held actions now go through the
            # normal guard (they may still need a yes).
            retry = self.session.run(dict(tool_input, actions=not_run))
            if not retry.get("needs_approval"):
                retry["note"] = (retry.get("note", "") + " The user finished speaking; the paused actions ran.").strip()
                return retry
            result, reasons = retry, retry.get("reasons") or []
        if self.approve(reasons, not_run):
            approved = self.session.run(dict(tool_input, actions=not_run), approved=True)
            approved["note"] = (approved.get("note", "") + " The user approved; the paused actions ran.").strip()
            return approved
        result["error"] = (result.get("error", "") + " The user said no. Do not try again.").strip()
        return result


def _image_block(result):
    from ..agent_api import extract_image_block

    return extract_image_block(result)


def _tool_result(tool_id, result):
    from ..agent_api import serialize_tool_result

    clean = {key: value for key, value in result.items() if not key.startswith("_")}
    return {"type": "tool_result", "tool_use_id": tool_id, "content": serialize_tool_result(clean)}

