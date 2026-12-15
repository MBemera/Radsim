"""Read a tool call's JSON while the model is still writing it.

The model streams the computer tool's input as JSON text, a few
characters at a time:

    {"mode": "fast", "actions": [{"action": "click", "x": 10, "y": 20}, {"act...

Skydive starts acting before the model has finished its turn. To do the
same, this parser hands over each action the moment its closing brace
arrives, and each top-level value (mode, confirm_reason) as soon as it
is complete. It never guesses: a half-written action is never returned.
"""

import json


class ToolInputStream:
    """Feed JSON text in pieces; collect complete actions and fields."""

    def __init__(self, array_key="actions"):
        self.array_key = array_key
        self.text = ""
        self.pos = 0
        self.depth = 0  # nesting depth outside strings
        self.in_string = False
        self.escape = False
        self.key = None  # last top-level key read
        self.key_start = None
        self.value_start = None
        self.in_array = False
        self.item_start = None
        self.fields = {}

    def feed(self, chunk):
        """Add text. Returns a list of ("action", dict) and ("field", key, value)."""
        self.text += chunk
        events = []
        text = self.text
        while self.pos < len(text):
            char = text[self.pos]
            index = self.pos
            self.pos += 1
            if self.in_string:
                if self.escape:
                    self.escape = False
                elif char == "\\":
                    self.escape = True
                elif char == '"':
                    self.in_string = False
                    if self.depth == 1 and self.key_start is not None and self.value_start is None:
                        self.key = json.loads(text[self.key_start : index + 1])
                        self.key_start = None
                    elif self.depth == 1 and self.value_start is not None and self.value_start <= index:
                        events += self._end_scalar(index + 1)
                continue
            if char == '"':
                self.in_string = True
                if self.depth == 1 and self.value_start is None and self.key is None:
                    self.key_start = index
                elif self.depth == 1 and self.value_start is None and self.key is not None:
                    self.value_start = index
                continue
            if char in " \t\r\n":
                continue
            if char == ":" and self.depth == 1:
                continue
            if char in "{[":
                if self.depth == 1 and self.key is not None and self.value_start is None:
                    self.value_start = index
                    if char == "[" and self.key == self.array_key:
                        self.in_array = True
                elif self.in_array and self.depth == 2 and char == "{":
                    self.item_start = index
                self.depth += 1
                continue
            if char in "}]":
                self.depth -= 1
                if self.in_array and self.depth == 2 and char == "}" and self.item_start is not None:
                    item = json.loads(text[self.item_start : index + 1])
                    self.item_start = None
                    events.append(("action", item))
                elif self.depth == 1 and self.value_start is not None:
                    value = json.loads(text[self.value_start : index + 1])
                    if self.in_array:
                        self.in_array = False
                    else:
                        self.fields[self.key] = value
                        events.append(("field", self.key, value))
                    self.key, self.value_start = None, None
                continue
            if char == ",":
                if self.depth == 1 and self.value_start is not None:
                    events += self._end_scalar(index)
                continue
            # A number, true, false or null at the top level.
            if self.depth == 1 and self.key is not None and self.value_start is None:
                self.value_start = index
        return events

    def _end_scalar(self, end):
        raw = self.text[self.value_start : end].strip()
        if not raw:
            return []
        try:
            value = json.loads(raw)
        except ValueError:
            return []
        key = self.key
        self.fields[key] = value
        self.key, self.value_start = None, None
        return [("field", key, value)]

    def finish(self):
        """Call at the end; returns any last top-level scalar."""
        events = []
        if self.depth == 0 and self.value_start is not None:
            end = self.text.rfind("}")
            events += self._end_scalar(end if end >= 0 else len(self.text))
        return events
