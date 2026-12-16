"""Labelled speech for testing "is this meant for RadSim?".

Each line is (text, directed, context). context "idle" means RadSim has
not acted lately; "working" means it acted in the last few seconds, so
a short follow-up such as "make it bigger" is for it.

The directed lines follow the requests in the Skydive review video and
everyday desktop use. The other lines are the kinds of speech a
microphone hears in an office or at home: talk with other people, phone
calls, thinking out loud, talk about RadSim, and words from a video.
"""

CORPUS = [
    # -- for RadSim: named -------------------------------------------------------
    ("RadSim, open Excalidraw in Chrome", True, "idle"),
    ("hey radsim find me the latest Celtics score", True, "idle"),
    ("okay radsim play the chorus on this piano", True, "idle"),
    ("Radsim can you edit this video and take out the silences", True, "idle"),
    ("put the top five scorers on my screen, radsim", True, "idle"),
    ("computer, close all these ads", True, "idle"),
    ("RadSim stop", True, "working"),
    ("radsim what's on my calendar tomorrow", True, "idle"),
    # -- for RadSim: no name, clearly an instruction to a computer ------------------
    ("open up Excalidraw in Chrome and draw a chess board", True, "idle"),
    ("can you open the latest build of the game and play it", True, "idle"),
    ("annotate on the screen what each player is doing", True, "idle"),
    ("translate what they're saying and put it over their faces", True, "idle"),
    ("search YouTube for two people speaking Japanese", True, "idle"),
    ("please scroll down to the comments", True, "idle"),
    ("click the blue button", True, "idle"),
    ("open a new thread in the Astra game project", True, "idle"),
    ("could you pull that video onto the timeline", True, "idle"),
    ("zoom in on the chart", True, "idle"),
    ("keep a counter next to each person's head on the screen", True, "idle"),
    ("type my feedback into the chat box but don't send it", True, "idle"),
    ("I want you to test the game for an hour and write feedback", True, "idle"),
    ("highlight the bullish parts on screen", True, "idle"),
    ("draw a mustache on the left speaker", True, "idle"),
    ("go to the settings page", True, "idle"),
    ("show me the formations on this video", True, "idle"),
    ("find the latest build on my computer", True, "idle"),
    # -- for RadSim: short follow-ups right after it acted ----------------------------
    ("make it bigger", True, "working"),
    ("no, the other tab", False, "working"),  # a correction, but no verb: let the model or the name decide
    ("now do the black pieces", True, "working"),
    ("what does that number mean", True, "working"),
    ("stop", True, "working"),
    ("move it to the right", True, "working"),
    ("and keep it up to date", True, "working"),
    # -- not for RadSim: people in the room -----------------------------------------
    ("can you pass me the salt", False, "idle"),
    ("do you want a coffee", False, "idle"),
    ("I think the meeting is at three", False, "idle"),
    ("he said he'd be late again", False, "idle"),
    ("she was at the gym this morning", False, "idle"),
    ("we went there last summer", False, "idle"),
    ("yeah I know right", False, "idle"),
    ("haha", False, "idle"),
    ("okay", False, "idle"),
    ("mm", False, "idle"),
    ("can you believe that game last night", False, "idle"),
    ("what time is dinner", False, "idle"),
    ("are you coming to the party", False, "idle"),
    ("did you see the news", False, "idle"),
    ("let me think about it", False, "idle"),
    ("where did I put my keys", False, "idle"),
    ("make sure you lock the door", False, "idle"),
    ("tell your mum I said hi", False, "idle"),
    ("take the dog out please", False, "idle"),
    ("I'll call you back in five", False, "idle"),
    # -- not for RadSim: a phone call -------------------------------------------------
    ("hello?", False, "idle"),
    ("hi mum, yeah I'm home", False, "idle"),
    ("yeah I can do Thursday", False, "idle"),
    ("sorry, what did you say", False, "idle"),
    ("let's catch up next week", False, "idle"),
    # -- not for RadSim: talking about it -----------------------------------------------
    ("RadSim is actually really fast now", False, "idle"),
    ("I was showing radsim to my brother", False, "idle"),
    ("the computer is so slow today", False, "idle"),
    # -- not for RadSim: words from a video or a stream -------------------------------
    ("welcome back to the channel everyone", False, "idle"),
    ("this changes everything for the financial industry", False, "idle"),
    ("subscribe and turn on notifications", False, "idle"),
    ("upright while speaking, formal stance", False, "idle"),
]
