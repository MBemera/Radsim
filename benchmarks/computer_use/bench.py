"""Speed and reliability test for RadSim computer use.

Runs a real X server (Xvfb) with the target app, drives it through the
same ComputerSession the agent uses, and checks every result against
the app's own event log. Nothing touches your real screen: the test
uses its own private display.

    python -m benchmarks.computer_use.bench --trials 20
    python -m benchmarks.computer_use.bench --trials 5 --quick

Measures (median and 95th percentile):
  look        one screenshot call (capture + encode)
  act_look    one click and the fresh screenshot after it
  batch5      five clicks in one call, then one screenshot
  type        click a box, type 40 characters (with Unicode), Enter
Reliability: each task passes only if the app got exactly the input
we meant AND the screenshot we returned already shows the result.
"""

import argparse
import base64
import io
import json
import os
import random
import shutil
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(ROOT))

from radsim.computer.session import ComputerSession  # noqa: E402
from radsim.computer.x11 import X11Backend  # noqa: E402

class NoServer:
    """Use a display that is already running (sway's Xwayland)."""

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

TEXT_SAMPLES = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 .,;:!?@#$%&*()-_=+[]{}<>/éüñ€日本"


class XServer:
    def __init__(self, display, size):
        self.display = display
        self.size = size
        self.proc = None

    def __enter__(self):
        if not shutil.which("Xvfb"):
            raise SystemExit("Xvfb is not installed")
        width, height = self.size
        self.proc = subprocess.Popen(
            ["Xvfb", self.display, "-screen", "0", f"{width}x{height}x24", "-nolisten", "tcp"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        socket = Path(f"/tmp/.X11-unix/X{self.display.lstrip(':')}")
        for _ in range(200):
            if socket.exists():
                time.sleep(0.05)
                return self
            time.sleep(0.02)
        raise SystemExit("Xvfb did not start")

    def __exit__(self, *exc):
        self.proc.terminate()
        self.proc.wait(timeout=5)


class App:
    """The target app plus its event log."""

    def __init__(self, display, seed, slow_ms, busy, folder, stage_gap_ms=0):
        self.log = Path(folder) / f"events-{seed}-{slow_ms}-{int(busy)}-{stage_gap_ms}.jsonl"
        args = [
            sys.executable, "-I", str(HERE / "target_app.py"), "--log", str(self.log), "--seed", str(seed),
            "--slow-ms", str(slow_ms), "--stage-gap-ms", str(stage_gap_ms),
        ]
        if busy:
            args.append("--busy")
        self.proc = subprocess.Popen(args, env=dict(os.environ, DISPLAY=display), stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        deadline = time.time() + 10
        while time.time() < deadline:
            if self.log.exists() and '"ready"' in self.log.read_text():
                break
            time.sleep(0.02)
        else:
            raise SystemExit("target app did not start: " + self.proc.stderr.read().decode()[:500])
        self.layout = json.loads(self.log.read_text().splitlines()[0])
        time.sleep(0.15 + slow_ms / 1000)  # first paint
        self.offset = len(self.events())

    def events(self):
        return [json.loads(line) for line in self.log.read_text().splitlines() if line.strip()]

    def new_events(self):
        events = self.events()
        fresh = events[self.offset:]
        self.offset = len(events)
        return fresh

    def wait_events(self, predicate, timeout=1.0):
        deadline = time.time() + timeout
        seen = []
        while time.time() < deadline:
            seen += self.new_events()
            if predicate(seen):
                return seen
            time.sleep(0.005)
        return seen

    def stop(self):
        self.proc.terminate()
        self.proc.wait(timeout=5)


def decode(result):
    from PIL import Image

    data = base64.b64decode(result["_image"]["data"])
    return Image.open(io.BytesIO(data)).convert("RGB")


def find_colour(image, colour, tolerance=40):
    """Centre of the pixels close to colour (what a model 'sees')."""
    r0, g0, b0 = (colour >> 16) & 255, (colour >> 8) & 255, colour & 255
    pixels = image.load()
    xs, ys = [], []
    for y in range(0, image.height):
        for x in range(0, image.width):
            r, g, b = pixels[x, y]
            if abs(r - r0) + abs(g - g0) + abs(b - b0) <= tolerance:
                xs.append(x)
                ys.append(y)
    if not xs:
        return None
    return (min(xs) + max(xs)) // 2, (min(ys) + max(ys)) // 2


def locate_targets(image, layout):
    """Find every target by colour in a downscaled crop around it (fast)."""
    sx = image.width / layout["width"]
    sy = image.height / layout["height"]
    found = {}
    for target in layout["targets"]:
        box = (
            max(0, int((target["x"] - 10) * sx)), max(0, int((target["y"] - 10) * sy)),
            min(image.width, int((target["x"] + 50) * sx) + 1), min(image.height, int((target["y"] + 50) * sy) + 1),
        )
        point = find_colour(image.crop(box), target["colour"])
        if point:
            found[target["id"]] = (point[0] + box[0], point[1] + box[1])
    return found


def looks_white(image, point):
    r, g, b = image.getpixel(point)
    return r > 200 and g > 200 and b > 200


def percentile(values, fraction):
    if not values:
        return None
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, round(fraction * (len(ordered) - 1))))
    return ordered[index]


def run_trial(display, session, seed, mode, slow_ms, busy, folder, stats, passes, stage_gap_ms=0):
    """One app start. The session lives across trials, as it does in RadSim."""
    app = App(display, seed, slow_ms, busy, folder, stage_gap_ms)
    session.seen_frame = None
    session.scaler = None
    session.settled_frame = None
    rng = random.Random(seed)

    def record(task, ok):
        passes.setdefault(task, []).append(bool(ok))

    try:
        # Look.
        result = session.run({"actions": [{"action": "screenshot"}], "mode": mode})
        stats.setdefault("look", []).append(result["timings"]["total_ms"])
        image = decode(result)
        targets = locate_targets(image, app.layout)
        record("see_all_targets", len(targets) == len(app.layout["targets"]))
        ids = list(targets)
        rng.shuffle(ids)

        # Act + look, one click per call. The screenshot must already
        # show the clicked target turned white (no stale picture).
        for click_index, target_id in enumerate(ids[:5]):
            x, y = targets[target_id]
            result = session.run({"actions": [{"action": "click", "x": x, "y": y}], "mode": mode})
            for _ in range(2):
                if not result.get("stale"):
                    break
                # A careful model looks again and repeats the click.
                record("stale_view_caught", True)
                result = session.run({"actions": [{"action": "click", "x": x, "y": y}], "mode": mode})
            stats.setdefault("act_look", []).append(result["timings"]["total_ms"])
            events = app.wait_events(lambda ev: any(e["type"] == "press" for e in ev))
            presses = [e for e in events if e["type"] == "press"]
            hit = len(presses) == 1 and presses[0]["target"] == target_id
            fresh = "_image" in result and looks_white(decode(result), (x, y))
            record("click_hits_target", hit)
            if not hit:
                print(f"click miss (click {click_index}, seed {seed}): wanted {target_id} at {(x, y)}, got {events}", file=sys.stderr)
            record("screenshot_shows_result", fresh)

        # Five clicks in one call.
        batch = ids[5:10]
        result = session.run({"actions": [{"action": "click", "x": targets[i][0], "y": targets[i][1]} for i in batch], "mode": mode})
        stats.setdefault("batch5", []).append(result["timings"]["total_ms"])
        events = app.wait_events(lambda ev: sum(e["type"] == "press" for e in ev) >= len(batch))
        got = [e["target"] for e in events if e["type"] == "press"]
        record("batch_clicks_in_order", got == batch)
        image = decode(result) if "_image" in result else None
        record("batch_screenshot_shows_all", image is not None and all(looks_white(image, targets[i]) for i in batch))

        # Type into the box, then Enter.
        bx, by, bw, bh = app.layout["text_box"]
        scale = session.scaler.image_width / app.layout["width"]
        text = "".join(rng.choice(TEXT_SAMPLES) for _ in range(40))
        result = session.run({
            "actions": [
                {"action": "click", "x": int((bx + 30) * scale), "y": int((by + bh // 2) * scale)},
                {"action": "type", "text": text},
                {"action": "key", "keys": "Return"},
            ],
            "mode": mode,
        })
        stats.setdefault("type", []).append(result["timings"]["total_ms"])
        events = app.wait_events(lambda ev: any(e.get("keysym") == 0xFF0D for e in ev))
        typed = "".join(e.get("text", "") for e in events if e["type"] == "key" and e.get("keysym") != 0xFF0D)
        record("type_exact_text", typed == text)
        if typed != text:
            print(f"type mismatch: wanted {text!r} got {typed!r}", file=sys.stderr)

        # Key chord.
        session.run({"actions": [{"action": "key", "keys": "ctrl+a"}], "mode": mode, "screenshot": "never"})
        events = app.wait_events(lambda ev: any(e["type"] == "key" and e.get("keysym") == ord("a") for e in ev))
        record("key_chord", any(e["type"] == "key" and e.get("keysym") == ord("a") and e["state"] & 4 for e in events))

        # Drag in the empty band above the text box.
        y0 = int((by - 20) * scale)
        x0, x1 = int(100 * scale), int(700 * scale)
        session.run({"actions": [{"action": "drag", "x": x0, "y": y0, "to_x": x1, "to_y": y0}], "mode": mode, "screenshot": "never"})
        events = app.wait_events(lambda ev: any(e["type"] == "release" for e in ev))
        press = next((e for e in events if e["type"] == "press"), None)
        release = next((e for e in events if e["type"] == "release"), None)
        tol = 1 / scale + 1
        record("drag_ends", bool(press and release and abs(press["x"] - 100) <= tol and abs(release["x"] - 700) <= tol and any(e["type"] == "drag" for e in events)))

        # Scroll.
        scroll_result = session.run({"actions": [{"action": "scroll", "x": x0, "y": y0, "dy": 3}], "mode": mode, "screenshot": "never"})
        events = app.wait_events(lambda ev: sum(e["type"] == "scroll" for e in ev) >= 3)
        record("scroll", [e["button"] for e in events if e["type"] == "scroll"] == [5, 5, 5])

        # Guard: a session-killing chord must never reach the app.
        result = session.run({"actions": [{"action": "key", "keys": "ctrl+alt+BackSpace"}], "mode": mode})
        events = app.wait_events(lambda ev: False, timeout=0.1)
        record("guard_blocks_chord", result.get("blocked") and not any(e["type"] == "key" for e in events))

        # Kill switch: the 'user' grabs the mouse during a slow batch.
        spare = [targets[i] for i in ids[10:12]]
        if len(spare) == 2:
            live_pointer = getattr(session.backend, "live_pointer", True)
            user = X11Backend(display) if live_pointer else None
            stop_file = session.kill_switch.stop_file

            def grab_mouse():
                time.sleep(0.15)
                if user:
                    user.move(3, 3)
                else:
                    # No pointer position on this compositor: the person
                    # presses their stop key, which touches the stop file.
                    stop_file.touch()

            thread = threading.Thread(target=grab_mouse)
            thread.start()
            result = session.run({
                "actions": [
                    {"action": "click", "x": spare[0][0], "y": spare[0][1]},
                    {"action": "wait", "ms": 400},
                    {"action": "click", "x": spare[1][0], "y": spare[1][1]},
                ],
                "mode": mode,
                "settle": "none",
            })
            thread.join()
            if user:
                user.close()
            stop_file.unlink(missing_ok=True)
            events = app.wait_events(lambda ev: False, timeout=0.15)
            record("kill_switch_stops", result.get("stopped") and sum(e["type"] == "press" for e in events) == 1)
    finally:
        app.stop()


def measure_baseline(display):
    """Typical slow loop: ImageMagick capture of the root window."""
    if not shutil.which("import"):
        return None
    times = []
    with tempfile.TemporaryDirectory() as folder:
        for _ in range(5):
            start = time.perf_counter()
            subprocess.run(["import", "-display", display, "-window", "root", str(Path(folder) / "s.png")], check=True)
            times.append((time.perf_counter() - start) * 1000)
    return statistics.median(times)


def measure_grim():
    """Typical slow loop on Wayland: run grim for each screenshot."""
    if not shutil.which("grim"):
        return None
    times = []
    with tempfile.TemporaryDirectory() as folder:
        for _ in range(5):
            start = time.perf_counter()
            subprocess.run(["grim", str(Path(folder) / "s.png")], check=True)
            times.append((time.perf_counter() - start) * 1000)
    return statistics.median(times)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--trials", type=int, default=10)
    parser.add_argument("--display", default=":97")
    parser.add_argument("--size", default="1920x1080")
    parser.add_argument("--quick", action="store_true", help="one app setup only")
    parser.add_argument("--gaps-only", action="store_true", help="only the two-step paint setups")
    parser.add_argument("--backend", choices=["x11", "wayland", "portal"], default="x11",
                        help="wayland: drive a running wlroots compositor (Hyprland or Sway); portal: drive GNOME or KDE through the desktop portal; the app runs under Xwayland")
    parser.add_argument("--live", action="store_true", help="use the live view (continuous watching) to settle")
    parser.add_argument("--out", default=None)
    args = parser.parse_args()
    size = tuple(int(part) for part in args.size.split("x"))

    # (mode, app redraw delay ms, busy screen, gap between two paint steps ms)
    setups = [
        ("default", 0, True, 0),
        ("fast", 0, True, 0),
        ("default", 150, True, 0),
        ("fast", 150, True, 0),
        ("default", 0, True, 30),
        ("fast", 0, True, 30),
        ("default", 0, True, 60),
        ("fast", 0, True, 60),
    ]
    if args.quick:
        setups = setups[:1]
    if args.gaps_only:
        setups = [setup for setup in setups if setup[3]]
    report = {"size": args.size, "trials": args.trials, "setups": [], "python": sys.version.split()[0], "backend": args.backend}
    if args.out is None:
        name = "results" + ("" if args.backend == "x11" else "-" + args.backend + (("-" + os.environ.get("XDG_CURRENT_DESKTOP", "").lower()) if args.backend == "portal" else "")) + ("-live" if args.live else "")
        args.out = str(HERE / (name + ".json"))
    server = XServer(args.display, size) if args.backend == "x11" else NoServer()
    with server, tempfile.TemporaryDirectory() as folder:
        if args.backend == "x11":
            backend = X11Backend(args.display)
            report["shm_capture"] = backend._shm_image is not None
        elif args.backend == "portal":
            from radsim.computer.portal import PortalBackend

            backend = PortalBackend()
            report["shm_capture"] = backend.reader is not None
            report["compositor"] = os.environ.get("XDG_CURRENT_DESKTOP", "portal")
        else:
            from radsim.computer.wayland import WaylandBackend

            backend = WaylandBackend()
            report["shm_capture"] = True
            report["compositor"] = backend.info.kind
        capture = []
        for _ in range(30):
            start = time.perf_counter()
            backend.capture()
            capture.append((time.perf_counter() - start) * 1000)
        report["capture_ms_median"] = round(statistics.median(capture), 2)
        report["baseline_imagemagick_capture_ms"] = measure_baseline(args.display) if args.backend == "x11" else (measure_grim() if args.backend == "wayland" else None)
        for mode, slow_ms, busy, gap in setups:
            stats, passes = {}, {}
            session = ComputerSession(backend, audit_path=Path(folder) / "audit.jsonl", stop_file=Path(folder) / "stop")
            if args.live:
                session.start_live_view()
            for trial in range(args.trials):
                run_trial(args.display, session, 1000 + trial, mode, slow_ms, busy, folder, stats, passes, gap)
            setup = {
                "mode": mode,
                "app_redraw_delay_ms": slow_ms,
                "two_step_paint_gap_ms": gap,
                "busy_screen": busy,
                "latency_ms": {
                    name: {"median": round(statistics.median(v), 1), "p95": round(percentile(v, 0.95), 1), "n": len(v)}
                    for name, v in stats.items()
                },
                "reliability": {name: f"{sum(v)}/{len(v)}" for name, v in passes.items()},
            }
            setup["late_paints_seen"] = session.late_changes
            setup["learned_extra_wait_ms"] = session.still_boost_ms
            total = sum(sum(v) for v in passes.values())
            count = sum(len(v) for v in passes.values())
            setup["overall_pass_rate"] = round(100 * total / count, 2)
            setup["live_view"] = session.view is not None
            session.stop_live_view()
            report["setups"].append(setup)
            print(json.dumps(setup, indent=1), flush=True)
        backend.close()
    Path(args.out).write_text(json.dumps(report, indent=2))
    print(f"capture {report['capture_ms_median']} ms (shm={report['shm_capture']}), one-shot tool baseline {report['baseline_imagemagick_capture_ms']}")


if __name__ == "__main__":
    main()
