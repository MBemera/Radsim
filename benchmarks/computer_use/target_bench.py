"""Speed and accuracy test for click-by-name (the fast first layer).

Needs a running Wayland session with the AT-SPI bus and an app that
logs its clicks as JSON lines {"kind": ..., "name": ...}. The test
asks the session to click controls by name, then checks the app's log.
It also clicks the same controls by x,y to compare the cost.

    python -m benchmarks.computer_use.target_bench --log /tmp/app.log --trials 40

Measures (median and 95th percentile):
  find_cold    read the accessibility tree and pick the control
  find_cached  pick the control from a tree read for the same screen
  call_target  one tool call: click by name, no screenshot back
  look         one screenshot call (what an x,y click needs first)
  call_xy      one tool call: click by x,y, no screenshot back
Accuracy: the app logged exactly the control we named.
"""

import argparse
import json
import random
import statistics
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent))

from radsim.computer.a11y import AccessibilityTree, TargetFinder  # noqa: E402
from radsim.computer.session import ComputerSession  # noqa: E402

# How the model might name each control, and what the app logs for it.
ASKS = [
    ("Save", "Save"),
    ("the Save As button", "Save As"),
    ("Open", "Open"),
    ("Print", "Print"),
    ("Settings button", "Settings"),
    ("OK", "OK"),
    ("Cancel", "Cancel"),
    ("Dark mode checkbox", "Dark mode"),
    ("Notifications", "Notifications"),
    ("auto save", "Auto save"),
] + [(f"Item {n}", f"Item {n}") for n in range(1, 49)]


def percentile(values, q):
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(round(q * (len(ordered) - 1))))]


def summary(values):
    return {"median": round(statistics.median(values), 1), "p95": round(percentile(values, 0.95), 1), "n": len(values)}


def last_logged(log_path, after_size, timeout=1.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        data = Path(log_path).read_bytes()[after_size:]
        if data.strip():
            return json.loads(data.strip().splitlines()[-1])
        time.sleep(0.005)
    return None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--log", required=True, help="the app's click log")
    parser.add_argument("--trials", type=int, default=40)
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--out", default=None)
    args = parser.parse_args()

    from radsim.computer.wayland import WaylandBackend

    rng = random.Random(args.seed)
    backend = WaylandBackend()
    folder = tempfile.mkdtemp(prefix="radsim-target-")
    tree = AccessibilityTree()
    finder = TargetFinder(tree)
    session = ComputerSession(backend, audit_path=Path(folder) / "audit.jsonl", stop_file=Path(folder) / "stop", targets=finder)
    session.run({"actions": [{"action": "screenshot"}], "mode": "fast"})

    stats = {"find_cold": [], "find_cached": [], "call_target": [], "look": [], "call_xy": []}
    hits, xy_hits, misses = 0, 0, []
    walk = []
    for _ in range(args.trials):
        ask, expect = rng.choice(ASKS)
        # Cold: nothing cached for this screen.
        finder.forget()
        size = Path(args.log).stat().st_size
        start = time.perf_counter()
        result = session.run({"actions": [{"action": "click", "target": ask}], "mode": "fast", "screenshot": "never", "settle": "none"})
        stats["call_target"].append((time.perf_counter() - start) * 1000)
        if not result.get("success"):
            misses.append({"ask": ask, "error": result.get("error")})
            continue
        step = result["steps"][0]
        stats["find_cold"].append(step["find_ms"])
        walk.append((tree.last_walk_ms, tree.last_nodes))
        got = last_logged(args.log, size)
        if got and got.get("name") == expect:
            hits += 1
        else:
            misses.append({"ask": ask, "expect": expect, "got": got})
        # Cached: picks on one tree read for the same screen.
        finder.find(ask, screen_key="bench")
        start = time.perf_counter()
        finder.find(rng.choice(ASKS)[0], screen_key="bench")
        stats["find_cached"].append((time.perf_counter() - start) * 1000)
        finder.forget()
        # The same click by x,y, for the cost without a lookup.
        # A model that aims by x,y must look first, so time the look too.
        at = step.get("at")
        if at:
            time.sleep(0.4)  # let the app finish its press animation, not timed
            start = time.perf_counter()
            session.run({"actions": [{"action": "screenshot"}], "mode": "fast"})
            stats["look"].append((time.perf_counter() - start) * 1000)
            size = Path(args.log).stat().st_size
            start = time.perf_counter()
            result = session.run({"actions": [{"action": "click", "x": at[0], "y": at[1]}], "mode": "fast", "screenshot": "never", "settle": "none"})
            stats["call_xy"].append((time.perf_counter() - start) * 1000)
            got = last_logged(args.log, size)
            xy_hits += bool(result.get("success") and got and got.get("name") == expect)

    report = {
        "compositor": backend.info.kind,
        "trials": args.trials,
        "hits": hits,
        "accuracy": round(hits / args.trials, 3),
        "xy_hits": xy_hits,
        "misses": misses[:10],
        "tree_nodes": walk[-1][1] if walk else None,
        "tree_walk_ms": summary([w[0] for w in walk]) if walk else None,
        "latency_ms": {name: summary(v) for name, v in stats.items() if v},
    }
    session.close()
    text = json.dumps(report, indent=2)
    print(text)
    if args.out:
        Path(args.out).write_text(text + "\n")


if __name__ == "__main__":
    main()
