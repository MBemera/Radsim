"""Computer use and control for RadSim.

See docs/computer-use-research.md for the design and the test numbers.
Entry point for the agent is radsim.tools.computer.
"""

from .actions import ActionError, parse_actions
from .backend import NoBackend, detect_backend_name, open_backend
from .session import MODES, ComputerSession

__all__ = [
    "ActionError",
    "ComputerSession",
    "MODES",
    "NoBackend",
    "detect_backend_name",
    "open_backend",
    "parse_actions",
]
