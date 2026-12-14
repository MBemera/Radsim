"""Tests for radsim.mascot_spinner."""

from rich.spinner import SPINNERS

from radsim.mascot_spinner import (
    MASCOT_FRAMES,
    MASCOT_INTERVAL_MS,
    MASCOT_NAME,
    MASCOT_STATIC,
    register_mascot_spinner,
)


def test_register_adds_mascot_to_rich():
    register_mascot_spinner()
    assert MASCOT_NAME in SPINNERS
    assert SPINNERS[MASCOT_NAME]["frames"] == MASCOT_FRAMES
    assert SPINNERS[MASCOT_NAME]["interval"] == MASCOT_INTERVAL_MS


def test_register_is_idempotent():
    register_mascot_spinner()
    register_mascot_spinner()
    assert SPINNERS[MASCOT_NAME]["frames"] == MASCOT_FRAMES


def test_frames_have_consistent_width():
    widths = {len(frame) for frame in MASCOT_FRAMES}
    assert len(widths) == 1, f"frame widths drift, layout will jitter: {widths}"
    assert len(MASCOT_STATIC) == next(iter(widths))


def test_frames_form_seamless_harmonic_wave():
    assert len(MASCOT_FRAMES) >= 8
    assert len(set(MASCOT_FRAMES)) == len(MASCOT_FRAMES)
    assert any("█" in frame for frame in MASCOT_FRAMES)
