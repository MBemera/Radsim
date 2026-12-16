# Computer use for RadSim: research and the live feature

Branch: `usemystuff`. Date: 15 December 2026. No pull request; main is not changed.

## 1. Short answer

OpenAI's Skydive (launched 14 December 2026) is fast because it cuts the waiting out of the loop. It watches the screen all the time, it starts acting while you are still talking, and it acts while the model is still producing its answer. Safety checks run beside it and stop risky steps.

RadSim now does the same things itself, with any model RadSim already supports (Claude, OpenAI, OpenRouter, the ChatGPT plan). It is built into RadSim as its own feature, not as a link to OpenAI or Skydive:

1. **It watches the screen all the time.** On Wayland the compositor tells RadSim when something changed, so RadSim gets a new picture only when there is one.
2. **It starts before you finish.** The request is a growing text from typing or a speech-to-text program. RadSim starts once it has a clear first part.
3. **It acts while the model writes.** RadSim reads the model's tool call as it streams and runs each action the moment it is complete.
4. **The safety stops stay.** Nothing that sends or submits runs until you have finished speaking. Risky steps still wait for your yes. Your stop file, Escape or mouse movement stops it.

**New (16 December): click by name.** The model can now say `{"action": "click", "target": "Save"}` instead of x and y. RadSim finds the control in the desktop's accessibility tree and clicks its center, with no extra model. In a test on Sway, 60 of 60 named clicks hit the right control, and finding a control took about 22 ms. See section 10, which also covers Jev and the other fast "first layer" models.

Linux comes first. One runtime chooser picks the right path: the native Wayland backend (Hyprland on Omarchy, Sway and other wlroots desktops), the desktop portal (GNOME, KDE), or X11. macOS stays as a second path, and Windows has a reserved slot.

Numbers from this sandbox, with a scripted stand-in model (450 ms to first token, 90 tokens a second):

- Typed request: the first action runs about **0.68 s** after the request, against about **1.43 s** when RadSim waits for the whole reply. Five clicks finish about **0.4 s** sooner.
- Spoken request (150 words a minute): the clicks were done **3.2 s before the speaker finished**, and Enter went in **8 to 10 ms after** the last word. 15 of 15 runs passed.

## 2. What Skydive is

| Fact | What the sources say |
|---|---|
| What it is | A feature in the ChatGPT desktop app for macOS. It sees your screen, then clicks, types and moves between apps while you watch and talk to it. |
| How it sees | A live video feed of the whole desktop, also while actions run. No screenshot, act, screenshot loop. Frame rate and resolution are not published. |
| How it hears | Your voice goes into the model as audio tokens. There is no speech to text step. It can react to sounds, for example a finger snap. |
| Model | OpenAI's post credits the GPT-6 family and puts the safety appendix in the GPT-6.1 Terra system card. MacStories says it runs on GPT-6.1 Terra. One summary said "Astra". OpenAI's own post does not name the model directly. |
| Speed | 17x faster (Default tier) and 26x faster (Fastest tier) at "see new information, then click", compared with the old computer use on GPT-6.1 Terra. OSWorld 2.1 tasks went from about 11 minutes to about 2 minutes. Headline: "over 10x faster". News headlines repeat different single numbers (10x, 17x, 20x), so treat the headline loosely. |
| Clicks | Up to about 300 clicks a minute in Fastest mode (TechCrunch, quoted by MarkTechPost and DevelopersDigest). |
| Safety | Safety checks run at the same time as the agent and can stop an action before it happens. A fast first check flags risk; a reasoning model reviews what is flagged. It pauses for a few seconds before sending messages or deleting files. Mass deletion is slowed or refused. |
| Your control | Your mouse and keyboard always win. Moving the mouse takes control. Stop with the stop button, Escape twice, or the start shortcut. |
| Privacy | OpenAI says screen video, images and microphone audio are not saved. If a safety check flags something, it may keep a transcript, a text summary of the screen and a list of actions. |
| Limits | macOS only for now (Windows "soon"). Needs Screen Recording and Accessibility permission. Does not work when the Mac is locked. No pinch or zoom gestures. Slow apps and websites set the speed limit. |
| Who gets it | Pro outside the EEA, UK and Switzerland, and Business Premium everywhere. Fastest tier is Pro 500 only. |
| Cost | Uses your normal ChatGPT and Codex allowance, even while only listening. If you spent the whole week's allowance on Skydive: Pro 100 about 5 h, Pro 200 about 10 h, Pro 500 about 25 h (Default) or 2.7 h (Fastest), Business Premium about 5 h. |
| Developer API | None announced. You cannot call Skydive or its video stream from your own app. |
| Background | OpenAI bought Sky (Software Applications Inc.) in October 2025. Skydive grows out of that team. |

### Demos looked at

| Demo | Where | What it shows about how Skydive works |
|---|---|---|
| 2048 game in Chrome | MacStories hands-on, DevelopersDigest chapters | Tiles move almost as soon as the person says "up" or "down". Voice goes straight to action with no wait for a full sentence. |
| Gmail email | MacStories, DevelopersDigest | It pressed Compose while the request was still being spoken, filled the recipient and edited the body "in less than a second". It starts work on a partial request. |
| Rock, paper, scissors in Photo Booth | MacStories, DevelopersDigest | It watches live camera video and draws scores over the screen. This needs continuous video, not screenshots. |
| Finding a frame in QuickTime | MacStories | It scrubbed a video "at superhuman speeds" to find one moment. Again needs continuous video. |
| Shortcuts automation | MacStories (the reviewer's own request) | It built and ran a working shortcut, then stopped at an Apple permission prompt that only the person could answer. |
| Web page in TextEdit, Target shopping cart | MacStories | Fast multi-app work; a cart built in seconds. |
| Layer masks in a photo editor | OpenAI's post | It teaches by circling where to click. It can draw on top of the screen. |
| Premiere Pro editing by voice | DevelopersDigest chapter list | Only the chapter title; no detail. |

Could not open: OpenAI's launch video and other YouTube demos (YouTube refused this browser), and posts on X (X refused the fetch). The demo videos embedded in The Decoder article have no written description. So the demo notes above come from written hands-on accounts and chapter lists, not from watching the videos.

What the demos teach us:
1. The win is the loop, not the clicking. Skydive watches the result of an action while doing the next one.
2. It starts on the first clear part of a request.
3. Slow apps are now the limit, not the model. Knowing exactly when an app has finished drawing matters.
4. Every demo stops for things only the person may do (permission prompts, sends).

## 3. How Skydive's operation maps onto RadSim

| What Skydive does | How RadSim does it | Code |
|---|---|---|
| Live video of the screen | A watcher thread on its own connection. On Wayland it asks the compositor for a copy only when the screen is damaged. On X11 it reads shared memory every 4 ms. | `radsim/computer/live_view.py` |
| Knows when the result has finished drawing | Waits for the first change, then a short quiet time, then one confirm capture. The picture is encoded while it waits, so it is ready the moment the screen is still. | `session.py` (`_settle_live`, `_encode_ahead`) |
| Voice in, no wait for the end | `IntentStream` holds the request as it grows. It is "ready" when final, or at 4 words with a clause end or a 0.35 s pause. A speech program of your choice feeds it (`RADSIM_LIVE_VOICE_CMD`). | `radsim/live/intent.py` |
| Acts while the model is still producing | The three model clients now pass on tool-input text as it streams. A streaming JSON parser hands over each action the moment its closing brace arrives, and a worker thread runs it at once. | `radsim/live/stream_parser.py`, `radsim/computer/streaming.py`, `api_client.py`, `chatgpt_client.py` |
| Safety checks beside the agent | The guard reviews every action again, together with all actions before it. It stops at the first action that is blocked, needs a yes, or would send or submit while you are still speaking. | `streaming.py` (`ActionStream.feed`) |
| Pauses before sends | A send held while you speak runs when you finish. A step that needs your yes asks you, then runs. | `radsim/live/agent.py` (`_after_pause`) |
| Small, fast context | Only the newest screenshot stays in the history. A changed request is sent as an update on the next turn. | `agent.py` |
| Your control wins | Stop file, Escape (X11, macOS), mouse movement (where the desktop reports the pointer). | `guard.py` |

How to use it: `/live open the downloads folder and sort by date`, or `/live voice` with `RADSIM_LIVE_VOICE_CMD` set to a program that prints `partial: ...` and `final: ...` lines. The first use asks once for 30 minutes of screen control.

## 4. Platforms

| Desktop | Path | Screen | Input | Tested here |
|---|---|---|---|---|
| Hyprland (Omarchy), Sway, river, Wayfire, labwc, niri | Native Wayland (`wayland.py`, `wire.py`) | wlr-screencopy with damage | virtual pointer and virtual keyboard (RadSim writes its own keymap) | Yes, on Sway headless (wlroots). Not on real Hyprland. |
| GNOME, KDE, COSMIC and other Wayland desktops | Desktop portal (`portal.py`, `dbus_min.py`) | ScreenCast through PipeWire (read with GStreamer's `pipewiresrc`), or the Screenshot portal | RemoteDesktop portal (keysyms, absolute pointer); text the layout lacks is pasted (the portal's clipboard, or `wl-copy` on KDE 5) | GNOME Shell 46 headless: yes, all checks. KDE Plasma 5.27 headless: input and typing yes; the screen picture did not come through in this sandbox. |
| Xorg sessions, Xvfb | X11 (`x11.py`) | MIT-SHM | XTest | Yes, on Xvfb. |
| macOS | Quartz (`macos.py`) | CoreGraphics, polled by the live view; `screencapture` if that call is missing | CGEvent (Unicode text, so any layout) | Against a fake CoreGraphics built in C (`tests/fake_macos`). Not on a real Mac. |
| Windows | Reserved (`windows.py`) | Plan: DXGI Desktop Duplication | Plan: SendInput | Not built. |

The chooser (`backend.py`) tries them in that order at runtime. On a Wayland desktop it never drops to X11 by itself, because through Xwayland RadSim would see only X11 apps. If both Wayland paths fail it says why and names `RADSIM_COMPUTER_BACKEND=x11` as the explicit choice. RadSim adds no Python packages for any of this: the Wayland and D-Bus protocols are spoken in plain Python.

### Omarchy setup

- Nothing to install. Hyprland already offers the protocols RadSim uses.
- If you turn on Hyprland's permission system (`ecosystem:enforce_permissions`), allow RadSim's Python for screen copy and virtual input.
- Wayland gives apps no global key state, so Escape cannot stop RadSim there. A stop key is one line in your Hyprland config, if you want it: `bind = SUPER, ESCAPE, exec, touch ~/.radsim/computer.stop`. This is your choice; RadSim does not change your config.
- Hyprland reports the pointer position, so moving the mouse stops RadSim there (on Sway it cannot).

## 5. Test results

### Native Wayland (Sway headless, wlroots, 1920x1080, 5 trials)

| Mode | Look | Click and look | 5 clicks in one call | Type 40 chars + Enter | Checks passed | Late paints |
|---|---|---|---|---|---|---|
| Normal capture | 33 | 124 | 408 | 153 | 100% | 0 |
| Live view on | 44 | 119 | 453 | 180 | 100% | 0 |

Medians in milliseconds on RadSim's side. Screen copy takes about 16 ms (the compositor's frame pace); `grim` takes 62 ms for the same screen. The test app runs under Xwayland, which redraws in two steps about 20 ms apart and recompiles its keymap when the keymap changes; RadSim keeps all plain ASCII in one keymap, so typing never reloads it.

### X11 (Xvfb, 1920x1080, 5 trials)

| Mode | Look | Click and look | 5 clicks in one call | Type 40 chars + Enter | Checks passed |
|---|---|---|---|---|---|
| Normal capture | 35 | 101 | 233 | 143 | 100% |
| Live view on | 40 | 103 | 241 | 136 | 100% |

### GNOME (GNOME Shell 46, headless, through the portal)

- The quick benchmark in default mode passed every check on all four app setups. Fast mode passed every check on three, and 94.7% with the app that draws 150 ms late.
- Fixes this needed, all in `portal.py`: wait for each input call's reply; paste text the keyboard layout lacks; tap Shift once and send the first pointer move twice at the start of a session (GNOME lost the first click without this); let go of held keys on close; before a look, wait until the screen stream goes quiet (at least 1.5 times the gap between stream frames).
- The portal's dialog has an "Allow Remote Interaction" switch that is off by default. Turn it on the first time, or RadSim can see but not act. After that, the restore token skips the dialog.

### KDE (Plasma 5.27, KWin headless, through the portal)

- Clicks, keys and shifted symbols reached the apps through the portal, with no lost first click or key.
- KDE's portal has no clipboard part, and it silently drops any character that is not on the keyboard layout (é, €, 日本語). RadSim now pastes those with `wl-copy` and waits until the app has read the pasted text before it types the next part, so text comes out whole and in order. Four test strings, from plain ASCII to "Ünïcödé 日本語", all came out exact. If `wl-copy` (package `wl-clipboard`) is missing, RadSim stops and says so, instead of typing text with letters missing.
- The screen picture did not come through here. KWin offered the stream, but GStreamer never connected to it in this sandbox, and KDE's Screenshot portal refused too. RadSim now stops with a clear message when the desktop gives control but no picture. This needs a real KDE machine to check.
- Apps that run through Xwayland could not be tested here, because KWin's Xwayland crashed in this sandbox.

### macOS (fake CoreGraphics)

- The macOS backend now has what the live mode needs: a live view that polls the screen on its own thread, `close()` that lets go of held keys, and a front-window check through the window list (well under a millisecond against the fake library; the old AppleScript call started a new process before every click or key batch).
- macOS 15 marks `CGDisplayCreateImage` as obsolete. If the call is missing or gives no picture, RadSim uses the `screencapture` tool and reads its BMP file itself, so Pillow is no longer needed.
- `tests/test_computer_macos.py` (25 tests) builds a fake CoreGraphics in C with the same function names, so the real ctypes calls run: clicks with click counts, right click, pointer read back, Unicode typing (é, €, an emoji), Command shortcuts, scrolling, capture at Retina size (an 8x6 picture for a 4x3 point screen) with every object freed, the `screencapture` fallback, the front window, the password-manager block, the live view seeing a change, and a whole session click landing on the right point.
- What only a real Mac can show: the Screen Recording and Accessibility prompts, real Retina scaling, how fast the polled live view is on a large screen, and whether macOS 15 still returns a picture from the old call.

### The demo (Sway headless, scripted model)

- A 30.7 second video of `/live` on a shopping-list app and a terminal, with a scripted test model (no real AI). In the first request, the first action ran 4.5 s before the spoken request ended, and the work was done about 1.1 s after the last word.

### The live loop (simulated model, 5 runs each)

The model is a scripted stand-in: it finds the targets in the real screenshot and writes a real tool call at 450 ms to first token and 90 tokens a second. The screen, input, app and guard are real. Task: click 5 targets, type "hello", press Enter.

| Backend | Way | First action | All 5 clicks done | Enter | Passed |
|---|---|---|---|---|---|
| Wayland | Classic (wait for the whole reply) | about 1430 ms | 1636 ms | 1637 ms | 5/5 |
| Wayland | Streamed (act while writing) | 683 ms | 1219 ms | 1448 ms | 5/5 |
| Wayland | Spoken (start on a partial request) | 681 ms | 3.2 s before the last word | 10 ms after the last word | 5/5 |
| X11 | Classic | about 1430 ms | 1591 ms | 1592 ms | 5/5 |
| X11 | Streamed | 683 ms | 1232 ms | 1454 ms | 5/5 |
| X11 | Spoken | 680 ms | 3.2 s before the last word | 8 ms after the last word | 5/5 |

Times are from the request (or the last spoken word). In every spoken run, Enter came after the speaker finished, never before. With a real model the gain grows with the length of the reply, because RadSim's work now overlaps the model's writing.

### Phase 1: the computer tool on X11 (Xvfb)

All tests ran on a private virtual screen (Xvfb, 1920x1080) with a small test app, never on a real desktop. The test app draws coloured targets and a text box, logs every click and key it receives, and can be made slow on purpose.

Checks in each trial: see all targets; 5 single clicks where the returned picture must already show the clicked target changed; 5 clicks in one batch; type 40 random characters including Unicode exactly; a key chord; a drag; a scroll; the guard blocks a session-ending chord; and the kill switch stops a batch when a second "person" moves the mouse.

| Mode | App type | Look | Click and look | 5 clicks in one call | Type 40 chars + Enter | Checks passed | First-time misses |
|---|---|---|---|---|---|---|---|
| default | normal | 32 (61) | 106 (123) | 240 (267) | 157 (172) | 95/95 | 0 |
| fast | normal | 32 (49) | 83 (96) | 223 (257) | 85 (158) | 95/95 | 0 |
| default | slow (draws 150 ms late) | 41 (55) | 264 (280) | 758 (766) | 257 (283) | 95/95 | 0 |
| fast | slow (draws 150 ms late) | 32 (45) | 235 (247) | 722 (746) | 230 (241) | 95/95 | 0 |
| default | draws in two steps, 30 ms apart | 37 (47) | 193 (219) | 686 (781) | 220 (250) | 94/95 | 1 |
| fast | draws in two steps, 30 ms apart | 30 (38) | 151 (182) | 578 (579) | 130 (161) | 94/95 | 1 |
| default | draws in two steps, 60 ms apart | 43 (45) | 232 (253) | 874 (913) | 207 (214) | 94/95 | 1 |
| fast | draws in two steps, 60 ms apart | 33 (45) | 200 (225) | 749 (863) | 177 (196) | 93/95 | 2 |

Times are in milliseconds on RadSim's side (not counting the model): median, with the 95th percentile in brackets. 5 trials per row, 1920x1080 screen. Screen capture: 1.7 ms with shared memory. The usual tool, ImageMagick `import`, took 108 ms for the same screen.

What the numbers mean:
- **Normal apps: every check passed in every trial.** One click plus a fresh picture of the result takes about 85 ms in fast mode and 105 ms in default mode.
- **Slow apps** (drawing 150 ms late): every check passed. The tool waits exactly as long as the app needs, so the time is the app's delay plus about 85 to 115 ms.
- **Apps that draw in two steps** (a grey flash, then the final look): the first picture can show the grey step. On the next call the tool sees the late change, refuses to click on the old picture, sends a fresh one, and learns to wait longer. This happened once or twice per app, then never again. No click ever landed on the wrong target in any trial.

### Unit tests

- `tests/test_computer_macos.py` (25): the macOS backend against a fake CoreGraphics (see above).
- `tests/test_computer_use.py` (34) and `tests/test_computer_live.py` (21): the stream parser under random chunking, intent rules, the voice reader, ActionStream (runs early, holds Enter while you speak, blocks, asks, stops), the live agent (acts before the reply ends, falls back when a provider does not stream, keeps one screenshot, waits for the end of speech), Wayland wire encoding, the keymap, Hyprland IPC with a fake socket, the backend chooser, D-Bus encoding, and the portal backend against a fake portal on a private bus. One opt-in test runs on a real wlroots compositor (`RADSIM_TEST_WAYLAND=1`). All pass.
- Full suite in this sandbox: 234 failed before the help fixture for `/live` was added, 233 after, the same 233 as main (packages from `pyproject.toml` are not installed here). No new failures.

How to run the benchmarks:

```
python -m benchmarks.computer_use.bench --trials 5                      # X11 on Xvfb
python -m benchmarks.computer_use.bench --backend wayland --display :0 --quick --trials 5 [--live]
python -m benchmarks.computer_use.live_bench --backend wayland --trials 5 --live-view
```

## 6. Safety

| Skydive | RadSim |
|---|---|
| Asks for screen permission | Asks once per 30 minutes, even in auto-confirm mode. GNOME and KDE also show their own dialog once. |
| Your mouse wins | Stop file always; Escape on X11 and macOS; mouse movement where the desktop reports the pointer (X11, macOS, Hyprland). |
| Starts on a partial request | Yes, but nothing that sends or submits (Enter, a typed newline, anything that needs a yes) runs until the request is final. |
| Pauses before sends and deletes | Asks first for sends in mail, chat, bank or checkout windows, destructive terminal commands, secrets, and anything the model marks with `confirm_reason`. |
| Named clicks | A click on a control named like Send, Pay, Delete, Submit or Place order waits for a yes, even if the model forgot `confirm_reason`. |
| Refuses risky actions | Never types card numbers, never controls password managers, never presses session-ending chords. |
| Limits | At most 5000 actions per session; 40 model calls per live run. |
| Does not store video | Pictures are not saved. The audit log never records typed text. The portal's screenshot file is deleted at once. |
| Not given to helpers | Sub-agents never get the `computer` tool. |

## 7. Limits and what is not tested

- **Real Hyprland on Omarchy:** not run. The protocols are the same as Sway's, but Hyprland's own screencopy damage handling and its permission prompts need your machine. RadSim keeps one confirm capture in case Hyprland reports damage differently.
- **GNOME:** run headless (GNOME Shell 46), not on a real screen with a GPU.
- **KDE:** run headless (Plasma 5.27). Input and typing work; the screen picture and Xwayland apps need a real KDE machine. Plasma 6 not tried.
- **HiDPI:** the coordinate scaling is in place but has not run on a scaled screen.
- **macOS:** tested against a fake CoreGraphics only. The polled live view is slower than the Linux damage events; ScreenCaptureKit would fix that but needs Objective-C blocks, so it would need PyObjC or a small Swift helper. **Windows:** planned, not built.
- **Voice:** RadSim reads any speech-to-text program's output. Which program to use is your choice; none is installed by RadSim.
- **Click by name:** tested on a GTK 3 app under Sway (native Wayland). Not yet tested on Hyprland, on Qt, Firefox, Chromium or Electron apps (Chromium and Electron turn their accessibility tree on only when asked), on large trees, or on GNOME and KDE Wayland, where RadSim cannot get window positions, so there it works only for Xwayland and X11 apps.
- **Real models:** the live numbers use a scripted model. With a real model, the order of fields in the tool call matters: the live prompt asks for `mode` and `confirm_reason` before `actions`.

## 8. What needs you

1. Run `/live` on your Omarchy machine, with any model you use in RadSim, and tell me what it gets wrong.
2. Decide on the Hyprland stop key bind (above), and whether to allow RadSim in Hyprland's permission system if you use it.
3. Pick a speech-to-text program for `/live voice` (for example a whisper.cpp stream script), if you want voice.
4. On KDE, install `wl-clipboard` and run the benchmark with `--backend portal`; tell me if the screen picture comes through.
5. On a Mac, allow Screen Recording and Accessibility for your terminal, then run `python -m benchmarks.computer_use.bench --backend macos --live --quick`.

6. Decide if you want a model to break ties between controls with the same name (section 10). It needs a download or a paid key, so I have not added one.

## 9. Sources

- OpenAI, Meet Skydive: https://openai.com/index/meet-skydive/
- OpenAI, GPT-6.1 Terra Skydive safety appendix: https://deploymentsafety.openai.com/gpt-6-1-terra/skydive
- MacStories, OpenAI's Skydive Redefines Computer Use, Again: https://www.macstories.net/stories/openais-skydive-redefines-computer-use-again/
- The Decoder: https://the-decoder.com/openai-launches-skydive-to-let-chatgpt-control-computers-via-live-video/
- MarkTechPost: https://www.marktechpost.com/2026/12/15/openai-skydive-brings-real-time-voice-computer-use-to-chatgpt-on-mac/
- DevelopersDigest, OpenAI Skydive in 7 Minutes (chapter list only): https://www.developersdigest.tech/tutorials/Skj8yOAGEPI
- Seen only as search-result headlines, not read in full: MacRumors (https://www.macrumors.com/2026/12/14/openai-skydive-real-time-mac-control/), SiliconANGLE (https://siliconangle.com/2026/12/14/openai-launches-skydive-a-faster-real-time-way-for-chatgpt-to-operate-a-mac/), TechSpot "20x" (https://www.techspot.com/news/114962-openai-skydive-chatgpt-operate-computer-but-time-20x.html), Neowin "10x" (https://www.neowin.net/news/openai-introduces-skydive-bringing-10x-faster-computer-use-to-chatgpt/).
- OpenAI, acquisition of Software Applications Inc. (Sky): https://openai.com/index/openai-acquires-software-applications-incorporated/
- Could not open: YouTube demos (for example https://www.youtube.com/watch?v=suIHOhNhgao) and X posts.
- TypeSafe AI Jev on Cloudflare Workers AI: https://developers.cloudflare.com/ai/models/typesafe/jev/
- Jev on Vercel AI Gateway: https://vercel.com/ai-gateway/models/typesafe-ai/jev
- InfoQ, TypeSafe AI releases Jev: https://infoq.com/news/2026/10/typesafe-ai-jev-released
- IEEE Spectrum on TypeSafe AI decision models: https://spectrum.ieee.org/typesafe-ai-hallucination-decision-models
- Laya (open decision model, 421M): https://huggingface.co/convaiinnovations/laya
- GoClick, lightweight element grounding: https://arxiv.org/abs/2604.23941 and https://huggingface.co/HongxinLi/GoClick-Base
- Why Are GUI Agents Correct but Late? (GUI-Decisions): https://arxiv.org/abs/2607.28399
- Cua Driver docs: https://cua.ai/docs/cua-driver/guide/getting-started/introduction

## 10. A fast first layer (16 December)

### The idea

A big model is slow at the small step of "where exactly do I click". A small, fast first layer can do that step, and the big model keeps the plan. You asked about **Jev** for this.

### What Jev is

"Jev by types are ai" is **Jev by TypeSafe AI**, a hosted "System 1" decision model. It does not write text. It answers one question at a time: yes or no with a probability, a choice from up to 255 options, or a score. Image input is in beta. TypeSafe gives about 70 to 500 ms per answer. Input costs $0.042 per million tokens. It runs only as a hosted service (TypeSafe's API, Cloudflare Workers AI and AI Gateway as `typesafe/jev`, Vercel AI Gateway). There are no open weights, so it cannot run on your laptop. I could not see if Cloudflare's free tier covers it.

### Other fast models for picking click targets

| Model | Size | What it does | Published speed | Runs on your laptop? |
|---|---|---|---|---|
| Laya | 421M, Apache-2.0 | text decisions (like Jev's choice) | 33 to 40 ms on a T4 GPU; 193 to 464 ms on a CPU | yes, slowly; text only |
| GoClick | 230M (Base), 0.8B (Large) | finds a named element in a screenshot | 38 ms (Base) on an L20 GPU; ScreenSpot-v2 75 to 81% | no CPU numbers published |
| GUI-Decisions-2B | 2B | reads the next action from a screenshot | 93 ms on a workstation GPU | needs a GPU to be fast |
| GUI-JEV, PixelOne | 35B mixture | full GUI agents | 0.4 to 1.7 s per step on data-centre GPUs | no |

Your ThinkPad has no GPU, so every vision model here would take seconds per step on it, not milliseconds.

### What I built instead: click by name, no model

Most things a model clicks have a name: buttons, menu items, links, check boxes, fields. Linux already publishes these names and their positions through the accessibility bus (AT-SPI), the same one screen readers use. So the first layer needs no model at all:

1. The model writes `"target": "Save"` (optionally `"role"` and `"nth"`).
2. RadSim reads the accessibility tree over D-Bus with its own small client (`radsim/computer/a11y.py`), so nothing new is installed.
3. It matches the name (exact first, then close spellings and role words like "the Save button"), and clicks the center of that control.
4. On Hyprland and Sway it adds the window's position from the compositor. X11 and Xwayland apps give screen positions directly.
5. If no control matches, nothing is clicked and the model gets the closest names with their screenshot positions. If two controls have the same name, it gets both and can give `nth`. A model (Jev, Laya) can plug in here later as a tie-breaker (`picker`).

A named click also skips the "your screenshot is out of date" check, because the name is checked against the live tree, not an old picture.

### Measured (Sway headless, GTK 3 test app, 60 trials)

`python -m benchmarks.computer_use.target_bench --log app.log --trials 60` (results in `benchmarks/computer_use/results-target-sway.json`):

| Step | Median | 95th percentile |
|---|---|---|
| Read the tree (67 nodes) and find the control | 22 ms | 32 ms |
| Find again on the same screen (cached) | 1 ms | 1.3 ms |
| Whole named click call | 58 ms | 68 ms |
| A coordinate click needs a screenshot first | 44 ms | 57 ms |
| ...then the click call | 21 ms | 23 ms |

Accuracy: **60 of 60** named clicks hit the named control; 60 of 60 coordinate clicks also hit when aimed at the same point.

On RadSim's side the two paths cost about the same (58 ms against 65 ms). The gain is on the model's side: it can click a named control without first looking at a new screenshot, which saves the picture upload and the model's time reading it, and the click still lands if the window moved. I could not measure the model-side saving here, because no real model key is used in this sandbox.

## 11. Fixed model: DeepSeek V4.1 Flash 1214 (16 December)

Computer use always runs on DeepSeek V4.1 Flash 1214. It cannot be changed
with `/model`, the config or the main agent's model. The main agent asks
the `computer` tool for a task in words, and a separate loop on the fixed
model does the screen work (`radsim/computer/model.py`).

- Provider: OpenRouter, model id `deepseek/deepseek-v4.1-flash-1214` (a
  dated id that does not move).
- Key: `OPENROUTER_API_KEY` in `~/.radsim/.env`. Without it, computer use
  says so and does nothing.
- Settings: thinking off (it is on by default and slow for clicks),
  OpenRouter sorts its providers by speed.
- Risk: OpenRouter lists this model's input as text only. If it refuses
  screenshots, the first `/live` task says so with the provider's error.
  DeepSeek's own API takes images, but only under the moving name
  `deepseek-flash`, so it is not used.
- Not measured here: openrouter.ai is blocked from the build machine. The
  first `/live` task on your machine is the real test.

Sources: api-docs.deepseek.com/guides/computer_use/,
api-docs.deepseek.com/guides/vision, openrouter.ai/deepseek/deepseek-v4.1-flash-20261214,
ai-tldr.dev/releases/deepseek-v4-1-flash-1214/.

## 12. The Skydive features, one by one

From the "ChatGPT Skydive is AGI" review transcript. Built means code plus
tests on this branch. Times are RadSim's own work on a headless Sway
desktop (1280x720), with a scripted model, so the model's own time is not
in them.

| Feature in the review | In RadSim | Measured |
| --- | --- | --- |
| Sees the screen and hears its sound live | Live view wakes on screen change; `RADSIM_LIVE_SCREEN_AUDIO_CMD` feeds speech heard from the screen | A new look on each screen change, at least 1.5 s apart, and every 8 s if nothing changes |
| Always listening, tells commands from chatter | Hotkey turns the mic on; the speech filter decides each line | 52/52 meant for it acted on, 53/53 others ignored (see 13) |
| Acts before you finish, stops when told | Partial sentences start the task; "stop" stops it at the next action | Sentence heard to first note: 71 to 82 ms |
| Writes on the screen (lists, counters, live updates) | `note` and `clear_notes` actions on a click-through layer | First paint 15 ms, update 0.7 ms median, 2.0 ms max |
| Understands video on screen (captions, translation, counting) | Watch mode: looks again on each change, with text heard from the screen | Unit tested with a scripted model |
| Very fast direct control (drawing, key runs, closing pop-ups) | `path` action draws with the button held; key runs; click by name | Click by name: see section 10 |
| Long loops (test, write feedback, repeat for an hour) | Watch mode with a time limit: "for an hour", default 15 min, max 4 h | History trimmed to the last 12 exchanges |
| Any app | `open_app` finds installed apps by name; the screen tools work on any app | Unit tested |
| Quick voice start | `radsim live toggle` on a hotkey (section 13) | Mic sign shows 23 to 56 ms after the key |

Left out on purpose: playing poker or any game for real money, bets, and
buying or selling shares or crypto. The review shows these, but a wrong
click there loses money that cannot be got back. The model is told never
to do them, and Send, Pay, Delete and Submit still wait for your yes.

## 13. Hands-free: the hotkey and the microphone

`radsim live toggle` turns the microphone and computer use on or off. The
first press starts RadSim in the background, so later presses are instant.
While the mic is on, a red "● RadSim is listening" note shows in the top
right corner of the screen and `notify-send` pops up. The mic turns itself
off after 30 minutes with nothing heard.

Other commands: `radsim live yes` / `no` (answer a risky step),
`radsim live stop` (stop the task, keep listening), `radsim live status`
(JSON for a bar), `radsim live quit`.

### Hotkey lines

Hyprland / Omarchy (`~/.config/hypr/bindings.conf` or `hyprland.conf`):

```
bind = SUPER, R, exec, radsim live toggle
bind = SUPER SHIFT, R, exec, radsim live stop
bind = SUPER, Y, exec, radsim live yes
bind = SUPER, N, exec, radsim live no
```

Omarchy already uses some SUPER keys; pick free ones if these clash.

Sway (`~/.config/sway/config`):

```
bindsym $mod+r exec radsim live toggle
bindsym $mod+Shift+r exec radsim live stop
```

GNOME: Settings > Keyboard > View and Customise Shortcuts > Custom
Shortcuts > +, command `radsim live toggle`.

KDE Plasma: System Settings > Keyboard > Shortcuts > Add New > Command or
Script, command `radsim live toggle`.

Waybar (optional, shows the state in the bar):

```
"custom/radsim": {
  "exec": "radsim live status",
  "return-type": "json",
  "interval": 1,
  "on-click": "radsim live toggle"
}
```

### Your speech programs

The built-in speech engine is Moonshine v2 (section 14). Install it with
`pip install moonshine-voice`; the first start downloads the English model
once. These settings go in `~/.radsim/.env`:

- `RADSIM_LIVE_VOICE_MODEL` (optional): `tiny`, `small` (default) or
  `medium`.
- `RADSIM_LIVE_VOICE_CMD` (optional): your own speech-to-text program in
  place of Moonshine. It prints one line per sentence. Lines may start
  with `partial:` (still talking) or `final:` (sentence done); plain lines
  count as final. It runs only while the mic is on.
- `RADSIM_LIVE_SCREEN_AUDIO_CMD` (optional): the same, on the screen's
  sound (for example a PipeWire monitor source), for captions and
  translation.
- `RADSIM_LIVE_NAMES` (optional): extra names to call it, comma separated.
  Default: radsim, rad sim, computer.
- `RADSIM_LIVE_JUDGE_WITH_MODEL=0` turns off the model check for unclear
  lines (on by default).

### How it tells speech for it from other speech

Once the mic is on, each finished sentence is judged:

1. Said its name first ("RadSim, open Firefox"): for it. "RadSim is fast"
   is talk about it, so not for it.
2. A clear order to the computer ("open the downloads folder", "scroll
   down"): for it. A weak verb ("show", "find") counts only with a screen
   word ("show me the downloads folder").
3. Chatter, questions to people, and talk about others: not for it.
4. Within 10 s of RadSim acting, short follow-ups ("and the next one",
   "stop") are for it.
5. If the speech program tags speakers, the first speaker who gives an
   order is the owner, and other voices are ignored.
6. Lines the rules cannot settle go to the fixed model for a yes or no.

Tested with two labelled sets of English lines I wrote (they are in
`benchmarks/computer_use/`):

- Tuning set, 65 lines: 32/32 meant for it acted on, 33/33 others ignored.
- Held-out set, 40 lines, written apart and not used while tuning: 19/20
  meant for it acted on, 20/20 others ignored on the first run. The miss,
  "undo that", is fixed; it now scores 20/20 and 20/20.
- The rules take about 35 microseconds a line.
- End to end on Sway with a fake mic: chatter and "RadSim is pretty quick
  now" were ignored; "RadSim put a note saying hello in the middle" put the
  note up 71 to 82 ms after the sentence ended.

Limits: both sets are my own, so real speech will be messier. The model
check for unclear lines was not run (no key here). A real microphone and
speech program were not tested.

### Checked on the test desktop

- Clicks go through notes: a click under a note card and inside a drawn
  box both reached the app below (foot terminal logging mouse clicks).
- RadSim's own notes do not count as a screen change, so drawing a note
  never blocks the next click or wakes watch mode.
- Notes on GNOME use an X11 window through XWayland (GNOME has no layer
  shell). On macOS notes are not shown yet; RadSim says so in words.

## 14. Speech to text: Moonshine v2 streaming (16 December)

Choice: Moonshine v2, the "small" streaming model, run on the CPU on your
own machine. MIT licence. No cloud, no key, no GPU.

Why: it is the fastest open streaming model with good accuracy. It
updates the words every 0.15 s while you talk, so `IntentStream` can hand
DeepSeek the task before you stop. Published numbers (vendor, end of
speech to final text):

| Model | Apple M3 | Linux x86 | Word error rate |
|---|---|---|---|
| Moonshine v2 tiny | 50 ms | not given | 12.0% |
| Moonshine v2 small (default) | 148 ms | 165 ms | 7.8% |
| Moonshine v2 medium | 258 ms | 269 ms | 6.7% |
| Whisper tiny (for comparison) | 289 ms | | |
| Whisper large v3 | 11,286 ms | | |

Other options checked:

- NVIDIA Nemotron Speech Streaming 0.6B: 7.4% word error rate, about
  221 ms median final in Pipecat's test. The CPU build is 0.67 GB and
  slower. Licence is NVIDIA's own, not MIT.
- Kyutai STT: needs a GPU.
- Parakeet TDT: very accurate but does not stream.

How it is wired (`radsim/live/voice.py`): the model loads once when the
daemon starts and stays loaded. The hotkey only opens and closes the mic,
so turning the mic on costs no model load. The name "RadSim" is a key
term, so the model hears it well. `RADSIM_LIVE_VOICE_CMD` still wins if
you set it.

Timing it on your machine:

    python benchmarks/computer_use/voice_latency.py --wav some.wav --models tiny,small,medium --runs 3
    python benchmarks/computer_use/voice_latency.py --mic

Not yet timed here: the package and model need a download, which waits on
your yes.

## 15. The "10x" is in the loop design (16 December)

What makes Skydive 17x to 26x faster than older computer use (OpenAI's
numbers) is not a faster model alone. It is the loop:

- Old loop: take a screenshot, send it, wait for the whole answer, act,
  take a new screenshot. "Every click paid a full
  perception-inference-transport round trip."
- Skydive: one long stream. The desktop goes in as live video, the voice
  goes in as audio, and the model sees and acts in the same stream. It
  can start before you finish talking.

DeepSeek takes text and images only, so RadSim cannot copy the video and
audio part. It can copy the rest:

| Design rule | RadSim now |
|---|---|
| Start before the user stops talking | Built (`IntentStream`) |
| Run each action as soon as it is written | Built (streamed tool input) |
| Several actions per model call | Built (prompt asks for it) |
| Watch the screen by events, not a timer | Built (watch mode) |
| Keep the connection open | Built (one client per daemon) |
| Send only what changed on screen, like video | Built 16 Dec (delta frames) |
| Keep the model's prompt cache warm | Built 16 Dec (append-only history) |
| Keep one host per session | Built 16 Dec (OpenRouter `session_id`) |
| Warm the cache while the user talks | Built 16 Dec (screen sent first) |
| Change course at once when the user says more | Built 16 Dec (restart before any action) |

How each one works (`radsim/live/agent.py`, `radsim/computer/session.py`):

- Delta frames: after one full screenshot, a step sends only the changed
  area (plus 12 px), at the same scale, with its place on the screen. If
  more than 30% changed, or 6 changed parts came in a row, a full
  screenshot goes instead. If nothing changed, no picture goes.
- Append-only history: earlier messages are never rewritten between
  clean-ups, so each request starts with the whole request before it and
  the provider reads that part from its cache. A clean-up comes when 8
  screenshots are in the history (or the watch history is too long), and
  it keeps the newest full screenshot and the changed parts after it.
  Before this, two functions rewrote the history on every step.
- One host: one `session_id` per client, so OpenRouter keeps the same
  host and its cache for every run, system prompt included.
- Warm-up: the screen goes as its own first message. While the user is
  still talking, that message is sent once with a 1-token answer, so the
  provider caches it. `RADSIM_LIVE_WARM=0` turns this off.
- Restart: if the user adds 2 or more words (or changes words already
  sent) before any action of the step has run, the request is stopped and
  sent again with the new words. At most 2 restarts in a row. Once an
  action has run, new words go with the next step, as before.
- Each step logs `input_tokens` and `cached_tokens` from the provider.
- Fixed on the way: when RadSim refused a step because the screen changed
  where the model meant to act, the fresh screenshot was dropped. It is
  now sent.

Measured here (`benchmarks/computer_use/loop_design.py`, fake 1920x1080
screen, scripted model, 12 and 40 steps, each click opens a menu and
every fourth click loads a new page):

| Per step, median | Old loop | New loop |
|---|---|---|
| Request bytes the provider must read again | 15.5 KB | 3.0 KB (5.2x less) |
| New screenshot pixels | 0.59 Mpx | 0.013 Mpx (45x less) |
| New pixels over the whole task | 7.08 Mpx | 1.89 Mpx (3.7x less) |
| RadSim's own time per step (act, settle, look, encode) | 49 to 54 ms | 34 to 35 ms |

What this does not show: model time. Skydive's 17x to 26x is measured
against older computer use on OpenAI's own model and hardware. RadSim's
gain on DeepSeek depends on how fast its host reads new input against
cached input. Run this on a machine with the key to time it:

    python benchmarks/computer_use/loop_design.py --steps 12 --real

It sends the recorded requests of both loops with a 1-token answer (no
actions run) and prints time to first token and the cached share.

Sources: Latent Space AINews on Skydive; agentspulse.github.io Skydive
tutorial; vibeleaderboard.ai Skydive article; beinsure.com; DeepSeek
context caching guide (api-docs.deepseek.com/guides/kv_cache); OpenRouter
prompt caching and sticky routing guide
(openrouter.ai/blog/tutorials/prompt-caching-sticky-routing).
