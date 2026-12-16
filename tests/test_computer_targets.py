"""Click by name: the fast first layer (radsim/computer/a11y.py).

Most tests use a fake list of controls. The last one reads a real
AT-SPI bus and runs only when RADSIM_TEST_ATSPI=1 is set.
"""

import os

import pytest

from radsim.computer import guard
from radsim.computer.a11y import Element, TargetError, TargetFinder, pick, score
from radsim.computer.actions import ActionError, parse_actions
from radsim.computer.dbus_min import socket_path
from radsim.computer.session import ComputerSession

from .test_computer_use import FakeScreen, paint

BUTTON, CHECK, ENTRY, LABEL = 43, 7, 79, 29


def toolbar():
    return [
        Element("New", BUTTON, 10, 10, 40, 20),
        Element("Open", BUTTON, 60, 10, 40, 20),
        Element("Save", BUTTON, 110, 10, 40, 20),
        Element("Save As…", BUTTON, 160, 10, 40, 20),
        Element("Dark mode", CHECK, 10, 50, 60, 20),
        Element("Search", ENTRY, 80, 50, 100, 20),
        Element("Item 1", BUTTON, 10, 80, 30, 15),
        Element("Item 11", BUTTON, 50, 80, 30, 15),
        Element("OK", BUTTON, 150, 80, 30, 15),
        Element("OK", BUTTON, 150, 40, 30, 15),
    ]


# -- matching ---------------------------------------------------------------


def test_exact_name_beats_a_longer_name():
    assert score("Save", "save") == 1.0
    assert 0.75 < score("Save As", "save") < 1.0
    assert pick(toolbar(), "Save").name == "Save"


@pytest.mark.parametrize(
    "ask, expect",
    [
        ("the Save As button", "Save As…"),
        ("save as", "Save As…"),
        ("Dark mode checkbox", "Dark mode"),
        ("search field", "Search"),
        ("Item 1", "Item 1"),
        ("item 11", "Item 11"),
        ("open", "Open"),
    ],
)
def test_pick_finds_the_named_control(ask, expect):
    assert pick(toolbar(), ask).name == expect


def test_role_word_steers_the_pick():
    elements = [Element("Search", LABEL, 0, 0, 10, 10), Element("Search", ENTRY, 0, 20, 10, 10)]
    assert pick(elements, "Search box").role == ENTRY


def test_no_match_gives_close_matches():
    with pytest.raises(TargetError) as caught:
        pick(toolbar(), "Prnt preview")
    assert "No control" in str(caught.value)
    with pytest.raises(TargetError) as caught:
        pick(toolbar(), "Opne")
    assert any(e.name == "Open" for e in caught.value.candidates)


def test_two_equal_matches_need_nth_or_a_picker():
    with pytest.raises(TargetError) as caught:
        pick(toolbar(), "OK")
    assert len(caught.value.candidates) == 2
    assert pick(toolbar(), "OK", nth=1).y == 40  # counted from the top
    assert pick(toolbar(), "OK", nth=2).y == 80
    with pytest.raises(TargetError):
        pick(toolbar(), "OK", nth=3)
    chosen = pick(toolbar(), "OK", picker=lambda target, tied: tied[-1])
    assert chosen.name == "OK"


def test_focused_window_wins_a_tie():
    elements = [Element("OK", BUTTON, 0, 0, 10, 10), Element("OK", BUTTON, 0, 20, 10, 10, focused_window=True)]
    assert pick(elements, "OK").focused_window


def test_socket_path_reads_dbus_addresses():
    assert socket_path("unix:path=/run/user/1000/bus") == "/run/user/1000/bus"
    assert socket_path("unix:path=/tmp/a,guid=abc") == "/tmp/a"
    assert socket_path("unix:abstract=/tmp/dbus-x,guid=1") == "\0/tmp/dbus-x"


# -- the tool input ---------------------------------------------------------------


def test_parse_actions_takes_a_target():
    (action,) = parse_actions([{"action": "click", "target": "Save", "role": "button"}])
    assert action.target == "Save" and action.x is None
    assert action.describe() == "click on 'Save'"
    (action,) = parse_actions([{"action": "double_click", "target": "Item 1", "nth": 2}])
    assert action.nth == 2


@pytest.mark.parametrize(
    "bad",
    [
        [{"action": "click", "target": "Save", "x": 1, "y": 1}],
        [{"action": "type", "text": "hi", "target": "Search"}],
        [{"action": "click", "target": ""}],
        [{"action": "click", "target": "x" * 500}],
        [{"action": "click", "target": "OK", "nth": 0}],
    ],
)
def test_parse_actions_rejects_bad_targets(bad):
    with pytest.raises(ActionError):
        parse_actions(bad)


def test_guard_asks_before_clicking_a_send_or_delete_control():
    for name in ("Send", "Delete account", "Place order", "Pay now", "Submit"):
        actions = parse_actions([{"action": "click", "target": name}])
        assert guard.review_actions(actions).decision == guard.CONFIRM, name
    actions = parse_actions([{"action": "click", "target": "Settings"}])
    assert guard.review_actions(actions).decision == guard.ALLOW


# -- the session ------------------------------------------------------------------


class FakeTree:
    def __init__(self, elements):
        self.reads = 0
        self.items = elements

    def elements(self):
        self.reads += 1
        return list(self.items)

    def close(self):
        pass


@pytest.fixture
def named(tmp_path):
    tree = FakeTree(toolbar())
    screen = FakeScreen()
    session = ComputerSession(screen, audit_path=tmp_path / "audit.jsonl", stop_file=tmp_path / "stop", targets=TargetFinder(tree))
    return session, screen, tree


def test_session_clicks_a_control_by_name(named):
    session, screen, tree = named
    result = session.run({"actions": [{"action": "click", "target": "Save"}], "screenshot": "never"})
    assert result["success"], result
    assert ("click", 130, 20, 1, 1) in screen.events
    step = result["steps"][0]
    assert step["found"] == "button 'Save'"
    assert step["at"] == [130, 20]
    assert step["find_ms"] >= 0


def test_one_tree_read_serves_a_burst_of_moves(named):
    session, screen, tree = named
    session.run({"actions": [{"action": "move", "target": "Open"}, {"action": "move", "target": "Save"}], "screenshot": "never"})
    assert tree.reads == 1


def test_a_click_makes_the_next_lookup_read_again(named):
    session, screen, tree = named
    session.run({"actions": [{"action": "click", "target": "Open"}, {"action": "click", "target": "Save"}], "screenshot": "never"})
    assert tree.reads == 2


def test_unknown_name_does_nothing_and_lists_close_matches(named):
    session, screen, tree = named
    result = session.run({"actions": [{"action": "click", "target": "New"}, {"action": "click", "target": "Opne file"}], "screenshot": "never"})
    assert not result["success"]
    assert "Open" in result["error"] and "Nothing more was done" in result["error"]
    clicks = [e for e in screen.events if e[0] == "click"]
    assert len(clicks) == 1  # the first action ran, the second stopped the batch


def test_named_click_needs_no_fresh_screenshot(named):
    """An x,y click on a changed screen is refused; a named one is not."""
    session, screen, tree = named
    session.run({"actions": [{"action": "screenshot"}]})
    # The app repaints the Save button area after the model looked.
    screen.frame = paint(screen.frame, (100, 5, 160, 35), (0, 0, 255))
    stale = session.run({"actions": [{"action": "click", "x": 130, "y": 20}], "screenshot": "never"})
    assert stale.get("stale")
    fresh = session.run({"actions": [{"action": "click", "target": "Save"}], "screenshot": "never"})
    assert fresh["success"]


def test_bus_not_reachable_gives_a_clear_error(tmp_path):
    class NoBus:
        def elements(self):
            raise OSError("no such file")

        def close(self):
            pass

    session = ComputerSession(FakeScreen(), audit_path=tmp_path / "a", stop_file=tmp_path / "s", targets=TargetFinder(NoBus()))
    result = session.run({"actions": [{"action": "click", "target": "Save"}], "screenshot": "never"})
    assert not result["success"]
    assert "accessibility bus" in result["error"]


# -- a real accessibility bus (opt in) -------------------------------------------


@pytest.mark.skipif(os.environ.get("RADSIM_TEST_ATSPI") != "1", reason="set RADSIM_TEST_ATSPI=1 with an AT-SPI app running")
def test_real_accessibility_tree_lists_controls():
    finder = TargetFinder()
    try:
        elements = finder.elements()
        assert elements, "no controls found on the accessibility bus"
        assert all(e.width > 0 and e.height > 0 for e in elements)
    finally:
        finder.close()
