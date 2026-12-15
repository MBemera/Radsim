"""Kinetic harmonic wave spinner for RadSim.

Replaces the legacy ASCII kaomoji bot with a fluid, constant-width geometric
waveform tailored for Ghostty and modern TrueColor terminals.
"""

MASCOT_NAME = "mascot"

# Seamless 10-frame traveling harmonic waveform (constant 6-column width,
# zero wraparound seam, crisp on Ghostty / Nerd Fonts / standard Unicode).
_WAVE_LEVELS = "▁▁▂▄▆▇█▇▆▄"
MASCOT_FRAMES = [
    "".join(_WAVE_LEVELS[(col - step) % len(_WAVE_LEVELS)] for col in range(6))
    for step in range(len(_WAVE_LEVELS))
]

MASCOT_INTERVAL_MS = 65

# Static fallback for terminals that disable animation (same 6-column width).
MASCOT_STATIC = "▁▂▄▆▄▂"


def register_mascot_spinner():
    """Register the kinetic wave spinner with Rich. Idempotent."""
    from rich.spinner import SPINNERS

    SPINNERS[MASCOT_NAME] = {
        "interval": MASCOT_INTERVAL_MS,
        "frames": MASCOT_FRAMES,
    }
