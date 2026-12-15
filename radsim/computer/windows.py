"""Windows: reserved slot.

Not built yet; Linux comes first. The plan, so the interface fits it:

* Capture: DXGI Desktop Duplication (IDXGIOutputDuplication). It gives a
  frame only when the screen changed, plus the dirty rectangles, so it
  maps onto watch_by_damage = True like the Wayland backend.
* Input: SendInput with absolute, virtual-desk coordinates
  (MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK) and KEYEVENTF_UNICODE
  for text, so no keyboard layout tricks are needed.
* Context: GetForegroundWindow + GetWindowTextW for the guard; the
  pointer from GetCursorPos (live_pointer = True), Escape from
  GetAsyncKeyState for the kill switch.
* Limits: UIPI blocks input into elevated windows unless RadSim runs
  elevated; secure desktop (UAC prompts, lock screen) cannot be seen.

All of it is reachable with ctypes, so it stays dependency-free.
"""

from .backend import NoBackend


class WindowsBackend:
    name = "windows"

    def __init__(self):
        raise NoBackend(
            "Computer use on Windows is not built yet (Linux first, then macOS). "
            "The plan is DXGI Desktop Duplication for the screen and SendInput for input."
        )
