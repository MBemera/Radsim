# Computer use for RadSim: research and first build

Branch: `usemystuff`. Date: 15 December 2026.

## 1. Short answer

OpenAI's Skydive (launched 14 December 2026) is fast because it stops taking one screenshot per step. It streams live video of the whole screen, and your voice, straight into one model, and it starts acting before you finish talking.

RadSim cannot do that part yet, because no public model API takes a live screen video stream. What RadSim can copy is everything around the model: very fast screen capture, knowing exactly when the screen has finished changing, doing many actions in one model call, sending a picture only when something changed, and Skydive's safety ideas (you take control by moving the mouse, it pauses before sends and deletes).

This branch adds a `computer` tool to RadSim that does that. In a sandbox screen it captures the screen in about 2 ms (ImageMagick takes about 108 ms), and one "click, wait for the app, show me the result" step takes about 85 ms (fast mode) to 105 ms (default mode) on our side for a normal app. The model's own thinking time is now the slow part.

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

## 3. Other ways to do computer use

| Approach | How it works | Good | Bad |
|---|---|---|---|
| Screenshot loop (Anthropic computer use Oct 2024, OpenAI Operator and CUA Jan 2025, Gemini 2.5 Computer Use Oct 2025) | Model asks for a screenshot, picks one action, repeat. | Works with any app. Public APIs exist. | One model round trip per action. Slow. Easy to act on an old picture. |
| Accessibility tree | Read the app's UI tree (macOS AX, Windows UIA, AT-SPI) and act on named elements. | Exact, cheap, no vision needed. | Many apps expose poor trees. Games, canvases and remote desktops expose nothing. |
| Browser only (CDP, Playwright) | Drive a browser through its debug protocol. | Very fast and exact on web pages. | Web only. RadSim already has this. |
| Live video (Skydive) | Stream screen video and audio to one model. | Fastest; sees motion and timing. | Needs a model and a server built for it. No public API. |

## 4. What RadSim now has

A new `computer` tool (`radsim/computer/`, `radsim/tools/computer.py`). It is one tool for the model, with these parts:

1. **Fast capture.** On Linux X11 it reads the screen through shared memory (MIT-SHM) with plain `ctypes`, so no new Python packages. About 2 ms for a 1920x1080 screen.
2. **Know when the screen is done.** After each action it checks the screen every 2 to 3 ms (a checksum per row). It waits for the first change, then for a short quiet time (25 ms in fast mode, 40 ms in default). No fixed sleeps. Tiny changes like a blinking cursor do not count.
3. **Many actions in one call.** The model can send up to 50 actions (click a field, type, press Enter) in one call and gets one screenshot back. Short quiet waits run between actions only where needed.
4. **Picture only when something changed.** If nothing changed, no picture is sent. When something changed, the tool also says where (`changed_box`), and `zoom` gives a sharp crop for small text.
5. **Old-picture protection.** If the screen changed where the model wants to click since its last picture, the tool does nothing and sends a fresh picture instead. If an app keeps drawing after the tool thought it was done, the tool learns to wait a little longer for that session (and slowly forgets).
6. **Full keyboard.** Key combos and any Unicode text (é, €, 日本語) by temporarily mapping spare keycodes.
7. **Coordinates.** The model works in the picture's pixels; the tool maps them to the real screen (works with HiDPI).

Backends: X11 (tested here), macOS through Quartz (written, not yet run on a Mac), Wayland through grim plus ydotool or wtype (written, not yet tested).

## 5. Safety, modelled on Skydive

| Skydive | RadSim `computer` tool |
|---|---|
| Asks for screen permission | Asks once per 30 minutes before it may see or control the screen, even in auto-confirm mode. |
| Your mouse wins | Moving the mouse, holding Escape, or creating `~/.radsim/computer.stop` stops it between actions. |
| Pauses before sends and deletes | Asks you first when typing then pressing Enter or clicking in a mail, chat, bank or checkout window; when a destructive shell command is typed in a terminal; when text looks like a secret key; or when the model says the step sends, posts, pays or deletes. |
| Refuses risky actions | Never types card numbers, never controls password managers, never presses chords that end your session (Ctrl+Alt+Backspace, Ctrl+Alt+F1 to F12, Ctrl+Alt+Delete). |
| Limits on fast loops | At most 5000 actions per session. |
| Does not store video | Pictures are not saved. An audit log (`~/.radsim/computer_audit.jsonl`) records actions but never the text typed. |
| Not given to helpers | Sub-agents never get the `computer` tool. |

## 6. Test results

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


Unit tests: `tests/test_computer_use.py`, 34 tests, all pass. They cover action parsing, the safety guard, picture encoding, the old-picture protection, the kill switch, approval flow, the audit log, and one real end-to-end run on a private Xvfb screen.

How to run the benchmark yourself (Linux with Xvfb):

```
python -m benchmarks.computer_use.bench --trials 5
```

## 7. Limits

- The model is now the slow part. Our side is about 30 to 105 ms per step for normal apps; a model round trip is usually 1 to 5 seconds. Batching actions is the biggest win left.
- No live video model is available through an API, so RadSim cannot match Skydive's "act while watching" or "start while you are still talking".
- If an app draws in two steps more than about the quiet time apart, the first picture can miss the second step. RadSim catches this on the next call, refuses to click on the old picture, and learns to wait longer. In tests this cost one or two extra calls per app, and never a wrong click.
- The macOS and Wayland backends have not run on real machines yet.
- In this sandbox the full RadSim test suite already had 233 failing tests on main, because some packages from `pyproject.toml` were not installed. This branch adds no new failures.

## 8. What to build next

1. **Test the macOS backend on your Mac.** That is where RadSim users are and where Skydive runs.
2. **Use the accessibility tree too.** Give the model element names and positions with each picture, so it clicks by name when it can and by pixel when it must.
3. **Watch mode.** Return several small pictures over time (only the changed area) so the model can follow animations and video, the closest RadSim can get to Skydive's live video today.
4. **Start before the prompt ends.** Let RadSim start the first safe step (open the app) while the model is still planning the rest.
5. **When a live video API arrives,** add it as a new backend for the session. The capture and settle code is already built to feed it.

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
