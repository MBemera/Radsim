"""Check that clicks pass through RadSim notes (Wayland, needs foot and grim)."""

import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from radsim.computer.session import ComputerSession
from radsim.computer.wayland import WaylandBackend

log = Path(tempfile.mkdtemp() + "/clicks.log")
log.write_bytes(b"")
term = subprocess.Popen(
    ["foot", "-F", "sh", "-c", f"printf '\\033[?1000h\\033[?1006h'; stty raw -echo; cat > {log}"]
)
time.sleep(1.5)
folder = tempfile.mkdtemp()
session = ComputerSession(
    WaylandBackend(), audit_path=Path(folder) / "a.jsonl", stop_file=Path(folder) / "stop"
)
shot = session.run({"actions": [{"action": "screenshot"}], "mode": "fast"})
results = {}


def click(x, y):
    before = log.stat().st_size
    session.run(
        {
            "actions": [{"action": "click", "x": x, "y": y}],
            "mode": "fast",
            "screenshot": "never",
            "settle": "none",
        }
    )
    end = time.monotonic() + 1.5
    while time.monotonic() < end and log.stat().st_size == before:
        time.sleep(0.01)
    return log.read_bytes()[before:]


results["no_note"] = click(640, 360)
r = session.run(
    {
        "actions": [
            {
                "action": "note",
                "id": "big",
                "text": "This note covers the middle of the screen",
                "x": 320,
                "y": 200,
                "color": "yellow",
                "size": "large",
            },
            {"action": "note", "id": "box", "box": [400, 240, 624, 336], "color": "red"},
        ],
        "mode": "fast",
        "screenshot": "never",
    }
)
print("NOTE", r.get("success"), r.get("error"))
ov = session.notes
time.sleep(0.3)
results["under_box"] = click(640 * 0.8, 360 * 0.8)
results["under_box2"] = click(600 * 0.8, 380 * 0.8)
results["under_card"] = click(650 * 0.8, 275 * 0.8)
results["paint_ms"] = ov.last_paint_ms
subprocess.run(["grim", "notes_clickthrough.png"], check=False)
ov.close()
term.terminate()
print(
    json.dumps({k: (v.decode("latin1") if isinstance(v, bytes) else v) for k, v in results.items()})
)
