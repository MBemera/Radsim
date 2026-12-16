"""Time RadSim's speech to text: how soon do the words arrive?

Needs Moonshine (`pip install moonshine-voice`); the first run downloads
the model. Two ways to run it:

    # A recording of you giving a command (16-bit WAV, any rate):
    python benchmarks/computer_use/voice_latency.py --wav open-firefox.wav
    python benchmarks/computer_use/voice_latency.py --wav open-firefox.wav --models tiny,small,medium

    # Live from your microphone (Ctrl+C to end):
    python benchmarks/computer_use/voice_latency.py --mic

With --wav the file is played into the model at real speed, then silence,
and three times are printed:

    first_words_ms   speech start to the first words (RadSim can start here)
    last_words_ms    speech end to the last change of the words
    line_end_ms      speech end to the finished line ("final")

With --mic only the gap from the last change of the words to the finished
line is known, which is the wait for the end of speech.
"""

import argparse
import array
import json
import statistics
import sys
import threading
import time
import wave
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from radsim.live.voice import MODELS, UPDATE_S, MoonshineVoice  # noqa: E402

CHUNK_S = 0.02
TAIL_SILENCE_S = 2.5
LOUD = 0.02  # a sample above this counts as speech


def read_wav(path):
    with wave.open(str(path), "rb") as f:
        if f.getsampwidth() != 2:
            raise SystemExit("Use a 16-bit PCM WAV file.")
        rate, channels = f.getframerate(), f.getnchannels()
        data = array.array("h", f.readframes(f.getnframes()))
    if sys.byteorder == "big":
        data.byteswap()
    samples = [data[i] / 32768.0 for i in range(0, len(data), channels)]  # first channel
    return samples, rate


def speech_bounds(samples, rate):
    loud = [i for i, s in enumerate(samples) if abs(s) > LOUD]
    if not loud:
        raise SystemExit("The file seems silent.")
    return loud[0] / rate, (loud[-1] + 1) / rate


def run_wav(samples, rate, model):
    import moonshine_voice as mv
    from moonshine_voice.transcriber import LineCompleted, LineTextChanged

    engine = MoonshineVoice(lambda line: None, model=model).load()
    stream = engine.transcriber.create_stream(UPDATE_S)
    events = []
    done = threading.Event()

    def listener(event):
        now = time.perf_counter()
        if isinstance(event, LineTextChanged) and event.line.text.strip():
            events.append(("partial", event.line.text.strip(), now))
        elif isinstance(event, LineCompleted):
            events.append(("final", event.line.text.strip(), now))
            done.set()

    stream.add_listener(listener)
    stream.start()
    start_s, end_s = speech_bounds(samples, rate)
    step = max(1, int(rate * CHUNK_S))
    tail = [0.0] * int(rate * TAIL_SILENCE_S)
    audio = samples + tail
    t0 = time.perf_counter()
    for i in range(0, len(audio), step):
        stream.add_audio(audio[i : i + step], rate)
        target = t0 + (i + step) / rate
        delay = target - time.perf_counter()
        if delay > 0:
            time.sleep(delay)
        if done.is_set() and i / rate > end_s + 0.2:
            break
    stream.stop()
    stream.close() if hasattr(stream, "close") else None
    engine.close()
    del mv
    speech_start, speech_end = t0 + start_s, t0 + end_s
    partials = [e for e in events if e[0] == "partial"]
    finals = [e for e in events if e[0] == "final"]
    return {
        "model": model,
        "load_ms": engine.load_ms,
        "text": finals[0][1] if finals else (partials[-1][1] if partials else ""),
        "first_words_ms": round((partials[0][2] - speech_start) * 1000) if partials else None,
        "last_words_ms": round((partials[-1][2] - speech_end) * 1000) if partials else None,
        "line_end_ms": round((finals[0][2] - speech_end) * 1000) if finals else None,
        "partials": len(partials),
    }


def run_mic(model):
    last = {"partial": None}

    def on_line(line):
        now = time.perf_counter()
        kind, _, text = line.partition(": ")
        if kind == "partial":
            last["partial"] = now
            print(f"  … {text}", flush=True)
        else:
            gap = round((now - last["partial"]) * 1000) if last["partial"] else None
            print(f"final ({gap} ms after the words stopped changing): {text}", flush=True)
            last["partial"] = None

    engine = MoonshineVoice(on_line, model=model)
    started = time.perf_counter()
    engine.start()
    print(f"Model {model} ready in {round((time.perf_counter() - started) * 1000)} ms. Speak; Ctrl+C to end.", flush=True)
    try:
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        engine.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--wav")
    parser.add_argument("--mic", action="store_true")
    parser.add_argument("--models", default="small", help=f"comma separated: {', '.join(MODELS)}")
    parser.add_argument("--runs", type=int, default=3)
    args = parser.parse_args()
    models = [m.strip() for m in args.models.split(",") if m.strip()]
    if args.mic:
        return run_mic(models[0])
    if not args.wav:
        parser.error("give --wav FILE or --mic")
    samples, rate = read_wav(args.wav)
    report = []
    for model in models:
        runs = [run_wav(samples, rate, model) for _ in range(args.runs)]
        row = {"model": model, "text": runs[-1]["text"], "load_ms": runs[0]["load_ms"]}
        for key in ("first_words_ms", "last_words_ms", "line_end_ms"):
            values = [r[key] for r in runs if r[key] is not None]
            row[key] = round(statistics.median(values)) if values else None
        report.append(row)
        print(json.dumps(row), flush=True)
    return report


if __name__ == "__main__":
    main()
