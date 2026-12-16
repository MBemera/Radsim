"""`radsim live ...`: the hands-free RadSim behind your hotkey.

    radsim live toggle   turn the microphone and computer use on or off
    radsim live on|off   the same, one way
    radsim live yes|no   answer when RadSim pauses before a risky step
    radsim live stop     stop the task that is running (stays listening)
    radsim live status   print the state (JSON, for a bar)
    radsim live quit     end the background RadSim

The first toggle starts RadSim in the background; it stays loaded so the
next toggle is instant. Bind ``radsim live toggle`` to a key (see
docs/computer-use-research.md, "Hands-free").
"""

import json
import os
import shutil
import subprocess
import sys
import threading
import time

from .ambient import STATE_DIR, send_command, write_status

COMMANDS = ("toggle", "on", "off", "yes", "no", "stop", "status", "quit")


def _notify(text):
    if shutil.which("notify-send"):
        subprocess.run(["notify-send", "-a", "RadSim", "-t", "2500", "RadSim", text], check=False)


def handle(argv):
    """Run `radsim live <command>`. Returns an exit code."""
    command = (argv[0] if argv else "toggle").lower()
    if command in ("-h", "--help", "help"):
        print(__doc__)
        return 0
    if command == "serve":
        return serve_main(start_on="--on" in argv)
    if command not in COMMANDS:
        print(f"radsim live: unknown command {command!r}. Use one of: {', '.join(COMMANDS)}", file=sys.stderr)
        return 2
    reply = send_command(command)
    if reply is None:
        if command in ("toggle", "on"):
            return _start_background()
        if command == "status":
            print(json.dumps({"text": "RadSim off", "class": "off", "alt": "off"}))
            return 0
        print("RadSim is not running.", file=sys.stderr)
        return 1
    if command == "status":
        print(json.dumps(reply))
    elif not reply.get("ok"):
        print(reply.get("error", "failed"), file=sys.stderr)
        return 1
    elif command in ("toggle", "on", "off"):
        _notify("Listening" if reply.get("listening") else "Off: microphone closed")
    return 0


def _start_background():
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    log = open(STATE_DIR / "live.log", "a")
    subprocess.Popen(
        [sys.executable, "-m", "radsim.live.daemon", "serve", "--on"],
        stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True,
    )
    for _ in range(100):  # wait up to 10 s for it to answer
        time.sleep(0.1)
        reply = send_command("status")
        if reply is not None:
            _notify("Listening")
            return 0
    print(f"RadSim did not start; see {STATE_DIR / 'live.log'}", file=sys.stderr)
    return 1


def serve_main(start_on=True):
    """The background RadSim. Runs until `radsim live quit`."""
    from ..computer.model import ComputerModelUnavailable, computer_use_client
    from ..tools import computer as computer_tool
    from .agent import LiveAgent
    from .ambient import AmbientSession, DirectedFilter, ScreenAudio, model_judge, serve

    def fail(message):
        write_status(STATE_DIR, "off", "RadSim off", message)
        _notify(message)
        print(message, file=sys.stderr, flush=True)
        return 1

    from .voice import VoiceUnavailable, open_voice

    names = [n.strip() for n in os.environ.get("RADSIM_LIVE_NAMES", "").split(",") if n.strip()]
    try:
        open_voice(lambda line: None, names=names)  # check there is an engine before going on
    except VoiceUnavailable as error:
        return fail(str(error))
    try:
        client = computer_use_client()
    except ComputerModelUnavailable as error:
        return fail(str(error))
    try:
        session = computer_tool.get_session()
    except Exception as error:
        return fail(f"Computer use is not available: {error}")
    try:
        session.start_live_view()
    except Exception as error:
        print(f"Live view is off ({error}).", flush=True)
    use_model = os.environ.get("RADSIM_LIVE_JUDGE_WITH_MODEL", "1") != "0"
    directed = DirectedFilter(**({"names": names} if names else {}), ask_model=model_judge(client) if use_model else None)
    screen_audio = ScreenAudio(os.environ.get("RADSIM_LIVE_SCREEN_AUDIO_CMD", "").strip() or None)

    def make_agent(intent, approve, on_event):
        return LiveAgent(client, session, intent, approve=approve, on_event=on_event, heard=screen_audio)

    def log(text):
        print(time.strftime("%H:%M:%S"), text, flush=True)

    ambient = AmbientSession(lambda on_line: open_voice(on_line, names=names), make_agent, session,
                             filter=directed, screen_audio=screen_audio, log=log)
    engine = ambient.mic
    log(f"Speech to text: {getattr(engine, 'name', 'your program')} "
        f"({getattr(engine, 'model', 'RADSIM_LIVE_VOICE_CMD')}).")
    loader = getattr(engine, "load", None)
    if loader is not None and not start_on:
        # Load the model now, so the first press of the hotkey is quick.
        threading.Thread(target=loader, name="radsim-voice-load", daemon=True).start()
    if start_on:
        ambient.turn_on()
    else:
        write_status(STATE_DIR, "off", "RadSim off")
    try:
        serve(ambient)
    finally:
        ambient.close()
        session.stop_live_view()
    return 0


if __name__ == "__main__":
    sys.exit(handle(sys.argv[1:]))
