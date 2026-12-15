"""Live computer use: RadSim's own take on how Skydive works.

* stream_parser: read the computer tool's JSON while the model writes it.
* intent: the user's request as it is spoken or typed, with "ready" rules.
* agent: the live loop. Start on a partial request, act while the model
  is still writing, keep only the newest screenshot, pause before sends.

The screen side (live capture, damage-driven watching, early encode,
ActionStream) is in radsim.computer.
"""
