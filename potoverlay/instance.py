"""One overlay at a time. A second copy would draw every marker and the legend a second time, a few
pixels off (each copy finds the map by itself), and couldn't use the hotkeys. Starting the overlay
while it's running opens the running one's control panel instead.

A named Windows mutex, held for as long as the overlay runs (Windows lets go of it when the process
ends, even after a crash), and a named event the running copy checks to open its control panel.
No Qt here: the launcher uses it before Qt is loaded.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes

NAME = "Local\\FluffysPoTQuestOverlay"  # per Windows session; the Python and exe editions share it
# The control panel's Restart starts a new overlay with this flag and then quits: the new one waits
# up to RESTART_WAIT_S for the old one to be gone (so an update can replace its files) instead of
# opening the old one's control panel.
RESTART_FLAG = "--restarted"
RESTART_WAIT_S = 30.0
SYNCHRONIZE, EVENT_MODIFY_STATE = 0x00100000, 0x0002
WAIT_OBJECT_0, WAIT_ABANDONED = 0x0, 0x80

k32 = ctypes.WinDLL("kernel32", use_last_error=True)
k32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
k32.CreateMutexW.restype = wintypes.HANDLE
k32.OpenMutexW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
k32.OpenMutexW.restype = wintypes.HANDLE
k32.CreateEventW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
k32.CreateEventW.restype = wintypes.HANDLE
k32.OpenEventW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
k32.OpenEventW.restype = wintypes.HANDLE
k32.SetEvent.argtypes = [wintypes.HANDLE]
k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
k32.WaitForSingleObject.restype = wintypes.DWORD
k32.ReleaseMutex.argtypes = [wintypes.HANDLE]
k32.ReleaseMutex.restype = wintypes.BOOL
k32.CloseHandle.argtypes = [wintypes.HANDLE]


class Guard:
    """Held by the running overlay: keep it alive until the end."""

    def __init__(self, mutex, event, name: str):
        self._mutex, self._event, self.name = mutex, event, name

    def show_requested(self) -> bool:
        """Did another start ask us to open the control panel? (Resets itself once read.)"""
        return bool(self._event) and k32.WaitForSingleObject(self._event, 0) == WAIT_OBJECT_0

    def release(self) -> None:
        if self._mutex:
            k32.ReleaseMutex(self._mutex)
        for h in (self._event, self._mutex):
            if h:
                k32.CloseHandle(h)
        self._mutex = self._event = None


def acquire(wait_s: float = 2.0, name: str = NAME) -> Guard | None:
    """Become the running overlay, or None if another one is running. Waits a moment first, in case
    the other one is just quitting."""
    mutex = k32.CreateMutexW(None, False, name)
    if not mutex:
        return Guard(None, None, name)  # can't tell: better a second copy than no overlay at all
    if k32.WaitForSingleObject(mutex, int(wait_s * 1000)) not in (WAIT_OBJECT_0, WAIT_ABANDONED):
        k32.CloseHandle(mutex)
        return None
    # Auto-reset: one SetEvent from a second start, one panel opening here.
    return Guard(mutex, k32.CreateEventW(None, False, False, name + ".ShowPanel"), name)


def running(name: str = NAME) -> bool:
    """Is an overlay running? (It may be quitting right now: acquire waits for that.)"""
    h = k32.OpenMutexW(SYNCHRONIZE, False, name)
    if h:
        k32.CloseHandle(h)
    return bool(h)


def wait_until_closed(timeout_s: float, name: str = NAME) -> bool:
    """Wait for the running overlay to quit. True = none is running (anymore)."""
    import time
    end = time.monotonic() + timeout_s
    while running(name):
        if time.monotonic() >= end:
            return False
        time.sleep(0.2)
    return True


def ask_to_show(name: str = NAME) -> bool:
    """Ask the running overlay to open its control panel."""
    h = k32.OpenEventW(EVENT_MODIFY_STATE, False, name + ".ShowPanel")
    if not h:
        return False
    ok = bool(k32.SetEvent(h))
    k32.CloseHandle(h)
    return ok
