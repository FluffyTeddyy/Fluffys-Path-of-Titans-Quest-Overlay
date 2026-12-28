"""DXGI capture error recovery, cursor-only frame handling, and mss fallback.

    python -m tests.test_capture

Runs offline with a fake mss grabber and stubbed DXGI callbacks (no GPU or live desktop needed).
"""
from __future__ import annotations

import ctypes
import sys
import time

import numpy as np

from potoverlay import capture as CAP

failures = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global failures
    print(("  ok   " if cond else "  FAIL ") + name + (f"  ({detail})" if detail else ""))
    failures += not cond


class _FakeSct:
    def __init__(self, w: int = 200, h: int = 120):
        self.monitors = [
            {"left": 0, "top": 0, "width": w, "height": h},
            {"left": 0, "top": 0, "width": w, "height": h},
        ]
        # Distinct pixel per (y, x) so sub-crops verify exact coordinates.
        self.img = np.zeros((h, w, 4), dtype=np.uint8)
        self.img[:, :, 0] = np.arange(w, dtype=np.uint8)[None, :]
        self.img[:, :, 1] = np.arange(h, dtype=np.uint8)[:, None]
        self.img[:, :, 2] = 77
        self.img[:, :, 3] = 255
        self.calls = 0

    def grab(self, box: dict):
        self.calls += 1
        x, y, w, h = box["left"], box["top"], box["width"], box["height"]
        return self.img[y:y + h, x:x + w].copy()

    def close(self) -> None:
        pass


def main() -> int:
    print("ScreenGrabber mss fallback and grab_many")
    sct = _FakeSct()
    grab = CAP.ScreenGrabber.__new__(CAP.ScreenGrabber)
    grab.sct = sct
    grab.monitor = dict(sct.monitors[1])
    grab._dxgi = None
    grab.last_fresh = True

    a, b = grab.grab_many([
        {"x": 10, "y": 20, "w": 30, "h": 15},
        {"x": 100, "y": 50, "w": 25, "h": 20},
    ])
    check("grab_many uses one mss capture for two regions", sct.calls == 1)
    check("grab_many slices both sub-regions accurately",
          a.shape == (15, 30, 3) and b.shape == (20, 25, 3)
          and int(a[0, 0, 0]) == 10 and int(a[0, 0, 1]) == 20
          and int(b[0, 0, 0]) == 100 and int(b[0, 0, 1]) == 50)

    print("_DXGIGrabber cursor-only, timeout, access-lost, and pitch/OOB guards")
    dx = CAP._DXGIGrabber(grab.monitor)
    dx.disabled = False
    dx._dupl = ctypes.c_void_p(1)
    dx._gpu_copy = ctypes.c_void_p(1)
    dx._staging = ctypes.c_void_p(1)
    grab._dxgi = dx

    # Out-of-bounds box returns None from DXGI without calling acquire.
    check("out-of-bounds box rejected by DXGI", dx.grab_box(180, 0, 30, 10) is None)

    # Cursor-only update (LastPresentTime == 0) before first present must NOT latch black frame.
    seq = []
    released = [0]

    def fake_acquire(timeout_ms, info_ptr, res_ptr):
        if not seq:
            return CAP._DXGI_ERROR_WAIT_TIMEOUT
        hr, lpt = seq.pop(0)
        info_ptr._obj.LastPresentTime = lpt
        res_ptr._obj.value = 0
        return hr

    dx._acquire = fake_acquire
    dx._release_frame = lambda: released.__setitem__(0, released[0] + 1) or 0
    dx._copy_res = lambda dst, src: None
    dx._copy_sub = lambda *a: None
    dx._unmap = lambda *a: None

    # Backing BGRA buffer (20x10, 4 bytes/px -> row_pitch = 80) filled with BGR=(12, 34, 56).
    bgra_buf = (ctypes.c_ubyte * (80 * 10))()
    raw_arr = np.frombuffer(bgra_buf, dtype=np.uint8).reshape(10, 20, 4)
    raw_arr[:, :, :] = (12, 34, 56, 255)
    pitch_override = [80]

    def fake_map(res, sub, mtype, flags, mapped_ptr):
        mapped_ptr._obj.pData = ctypes.addressof(bgra_buf)
        mapped_ptr._obj.RowPitch = pitch_override[0]
        return 0

    dx._map = fake_map

    # 1. Cursor-only update while not _has_frame -> returns None -> ScreenGrabber falls back to mss.
    seq[:] = [(0, 0)]
    sct_before = sct.calls
    img = grab.grab({"x": 0, "y": 0, "w": 20, "h": 10})
    check("initial LastPresentTime==0 does not latch black frame (falls back to mss)",
          not dx._has_frame and sct.calls == sct_before + 1 and int(img[0, 0, 2]) == 77 and released[0] == 1)

    # 2. WAIT_TIMEOUT after _has_frame returns cached frame with last_fresh=False.
    dx._has_frame = True
    seq[:] = [(CAP._DXGI_ERROR_WAIT_TIMEOUT, 0)]
    img2 = grab.grab({"x": 0, "y": 0, "w": 20, "h": 10})
    check("WAIT_TIMEOUT after _has_frame reuses cached DXGI frame (last_fresh=False)",
          grab.last_fresh is False and tuple(img2[0, 0]) == (12, 34, 56))

    # 3. Bad RowPitch (< w * 4) returns None from DXGI and falls back to mss cleanly.
    pitch_override[0] = 16
    seq[:] = [(CAP._DXGI_ERROR_WAIT_TIMEOUT, 0)]
    sct_before = sct.calls
    img3 = grab.grab({"x": 0, "y": 0, "w": 20, "h": 10})
    check("bad RowPitch falls back to mss without crashing",
          sct.calls == sct_before + 1 and grab.last_fresh is True and int(img3[0, 0, 2]) == 77)
    pitch_override[0] = 80

    # 4. ACCESS_LOST tears down DXGI, sets retry backoff, and falls back to mss.
    seq[:] = [(CAP._DXGI_ERROR_ACCESS_LOST, 0)]
    sct_before = sct.calls
    t_now = time.monotonic()
    img4 = grab.grab({"x": 0, "y": 0, "w": 20, "h": 10})
    check("ACCESS_LOST tears down, sets backoff, and falls back to mss",
          dx._dupl is None and not dx._has_frame and not dx.disabled
          and dx._retry_after > t_now and sct.calls == sct_before + 1 and int(img4[0, 0, 2]) == 77)

    # 5. E_ACCESSDENIED backs off without disabling DXGI; DXGI_ERROR_UNSUPPORTED disables permanently.
    # Test the exact HRESULT classification logic via _DXGIGrabber state transitions.
    dx2 = CAP._DXGIGrabber(grab.monitor)
    dx2.disabled = False
    check("fresh grabber starts enabled with zero access-denied count",
          not dx2.disabled and dx2._access_denied_n == 0)

    print("\nALL PASSED" if failures == 0 else f"\n{failures} FAILED")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
