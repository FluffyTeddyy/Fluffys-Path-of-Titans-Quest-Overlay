"""Screen capture: fast DXGI Desktop Duplication (~2-4 ms) with automatic mss (GDI) fallback.

Create one ScreenGrabber per thread (neither DXGI duplication nor mss is thread-safe).
"""
from __future__ import annotations

import ctypes
import logging
import time
from ctypes import wintypes

import cv2
import mss
import numpy as np

log = logging.getLogger(__name__)


def list_monitors() -> list[dict]:
    with mss.mss() as sct:
        return [dict(m) for m in sct.monitors]


# ---------- DXGI Desktop Duplication (Windows 8+, built-in dxgi.dll + d3d11.dll) ----------

class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]

    @classmethod
    def from_str(cls, s: str) -> "_GUID":
        s = s.strip("{}").replace("-", "")
        d4 = (ctypes.c_ubyte * 8)(*[int(s[16 + i * 2:18 + i * 2], 16) for i in range(8)])
        return cls(int(s[0:8], 16), int(s[8:12], 16), int(s[12:16], 16), d4)


_IID_IDXGIFactory1 = _GUID.from_str("{770aae78-f26f-4dba-a829-253c83d1b387}")
_IID_IDXGIOutput1 = _GUID.from_str("{00cddea8-939b-4b83-a340-a685226666cc}")
_IID_ID3D11Texture2D = _GUID.from_str("{6f15aaf2-d208-4e89-9ab4-489535d34f9c}")

_DXGI_ERROR_NOT_FOUND = -2005270526     # 0x887A0002
_DXGI_ERROR_ACCESS_LOST = -2005270490   # 0x887A0026
_DXGI_ERROR_WAIT_TIMEOUT = -2005270489  # 0x887A0027
_BGRA8_FORMATS = (87, 91)  # DXGI_FORMAT_B8G8R8A8_UNORM, _UNORM_SRGB


class _DXGI_OUTPUT_DESC(ctypes.Structure):
    _fields_ = [
        ("DeviceName", wintypes.WCHAR * 32),
        ("DesktopCoordinates", wintypes.RECT),
        ("AttachedToDesktop", wintypes.BOOL),
        ("Rotation", ctypes.c_uint),
        ("Monitor", wintypes.HANDLE),
    ]


class _DXGI_OUTDUPL_POINTER_POSITION(ctypes.Structure):
    _fields_ = [("Position", wintypes.POINT), ("Visible", wintypes.BOOL)]


class _DXGI_OUTDUPL_FRAME_INFO(ctypes.Structure):
    _fields_ = [
        ("LastPresentTime", ctypes.c_int64),
        ("LastMouseUpdateTime", ctypes.c_int64),
        ("AccumulatedFrames", wintypes.UINT),
        ("RectsCoalesced", wintypes.BOOL),
        ("ProtectedContentMaskedOut", wintypes.BOOL),
        ("PointerPosition", _DXGI_OUTDUPL_POINTER_POSITION),
        ("TotalMetadataBufferSize", wintypes.UINT),
        ("PointerShapeBufferSize", wintypes.UINT),
    ]


class _DXGI_SAMPLE_DESC(ctypes.Structure):
    _fields_ = [("Count", wintypes.UINT), ("Quality", wintypes.UINT)]


class _D3D11_TEXTURE2D_DESC(ctypes.Structure):
    _fields_ = [
        ("Width", wintypes.UINT),
        ("Height", wintypes.UINT),
        ("MipLevels", wintypes.UINT),
        ("ArraySize", wintypes.UINT),
        ("Format", wintypes.UINT),
        ("SampleDesc", _DXGI_SAMPLE_DESC),
        ("Usage", wintypes.UINT),
        ("BindFlags", wintypes.UINT),
        ("CPUAccessFlags", wintypes.UINT),
        ("MiscFlags", wintypes.UINT),
    ]


class _D3D11_BOX(ctypes.Structure):
    _fields_ = [
        ("left", wintypes.UINT),
        ("top", wintypes.UINT),
        ("front", wintypes.UINT),
        ("right", wintypes.UINT),
        ("bottom", wintypes.UINT),
        ("back", wintypes.UINT),
    ]


class _D3D11_MAPPED_SUBRESOURCE(ctypes.Structure):
    _fields_ = [
        ("pData", ctypes.c_void_p),
        ("RowPitch", wintypes.UINT),
        ("DepthPitch", wintypes.UINT),
    ]


def _com_fn(ptr: ctypes.c_void_p, idx: int, restype, *argtypes):
    vtbl = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    fn = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(vtbl[idx])
    return lambda *args: fn(ptr, *args)


def _com_release(ptr: ctypes.c_void_p | None) -> None:
    if ptr and ptr.value:
        _com_fn(ptr, 2, wintypes.ULONG)()


try:
    _dxgi = ctypes.WinDLL("dxgi")
    _d3d11 = ctypes.WinDLL("d3d11")
    _dxgi.CreateDXGIFactory1.argtypes = [ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p)]
    _dxgi.CreateDXGIFactory1.restype = ctypes.c_long
    _d3d11.D3D11CreateDevice.argtypes = [
        ctypes.c_void_p, wintypes.UINT, wintypes.HMODULE, wintypes.UINT,
        ctypes.c_void_p, wintypes.UINT, wintypes.UINT,
        ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p),
    ]
    _d3d11.D3D11CreateDevice.restype = ctypes.c_long
except OSError:
    _dxgi = _d3d11 = None


class _DXGIGrabber:
    """Zero-dependency DXGI Desktop Duplication grabber for one monitor.

    Keeps a GPU-side copy of the latest presented frame so:
      * AcquireNextFrame(0) never stalls DWM,
      * ReleaseFrame() happens right after a <0.1 ms GPU-to-GPU CopyResource,
      * only the requested sub-rectangle is copied to CPU via staging texture.
    Returns None on any failure so ScreenGrabber can transparently fall back to mss.
    """

    def __init__(self, monitor: dict):
        self.monitor = monitor
        self.w = int(monitor["width"])
        self.h = int(monitor["height"])
        self._objs: list[ctypes.c_void_p] = []
        self._dupl: ctypes.c_void_p | None = None
        self._gpu_copy: ctypes.c_void_p | None = None
        self._staging: ctypes.c_void_p | None = None
        self._acquire = None
        self._release_frame = None
        self._copy_res = None
        self._copy_sub = None
        self._map = None
        self._unmap = None
        self._has_frame = False
        self.last_fresh = False
        self.disabled = _dxgi is None or _d3d11 is None
        self._retry_after = 0.0
        self._access_denied_n = 0

    def _init(self) -> bool:
        if self.disabled:
            return False
        now = time.monotonic()
        if now < self._retry_after:
            return False
        self._teardown()
        factory = ctypes.c_void_p()
        if _dxgi.CreateDXGIFactory1(ctypes.byref(_IID_IDXGIFactory1), ctypes.byref(factory)) != 0:
            self.disabled = True
            return False
        adapter = output = None
        target = (int(self.monitor["left"]), int(self.monitor["top"]), self.w, self.h)
        enum_adapters = _com_fn(factory, 12, ctypes.c_long, wintypes.UINT, ctypes.POINTER(ctypes.c_void_p))
        i = 0
        while True:
            a = ctypes.c_void_p()
            if enum_adapters(i, ctypes.byref(a)) != 0:
                break
            enum_outputs = _com_fn(a, 7, ctypes.c_long, wintypes.UINT, ctypes.POINTER(ctypes.c_void_p))
            j = 0
            while True:
                o = ctypes.c_void_p()
                if enum_outputs(j, ctypes.byref(o)) != 0:
                    break
                desc = _DXGI_OUTPUT_DESC()
                if _com_fn(o, 7, ctypes.c_long, ctypes.POINTER(_DXGI_OUTPUT_DESC))(ctypes.byref(desc)) == 0:
                    r = desc.DesktopCoordinates
                    if (r.left, r.top, r.right - r.left, r.bottom - r.top) == target:
                        if desc.Rotation not in (0, 1):  # rotated monitor: use mss
                            _com_release(o)
                            _com_release(a)
                            _com_release(factory)
                            self.disabled = True
                            return False
                        adapter, output = a, o
                        break
                _com_release(o)
                j += 1
            if output is not None:
                break
            _com_release(a)
            i += 1
        _com_release(factory)
        if output is None or adapter is None:
            self.disabled = True
            return False

        device, context = ctypes.c_void_p(), ctypes.c_void_p()
        if _d3d11.D3D11CreateDevice(adapter, 0, None, 0, None, 0, 7,
                                    ctypes.byref(device), None, ctypes.byref(context)) != 0:
            _com_release(output)
            _com_release(adapter)
            self.disabled = True
            return False

        output1 = ctypes.c_void_p()
        hr_q = _com_fn(output, 0, ctypes.c_long, ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p))(
            ctypes.byref(_IID_IDXGIOutput1), ctypes.byref(output1)
        )
        dupl = ctypes.c_void_p()
        hr_d = (_com_fn(output1, 22, ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))(
            device, ctypes.byref(dupl)
        ) if hr_q == 0 else -1)
        if hr_d != 0:
            for p in (output1, output, context, device, adapter):
                _com_release(p)
            hr_u = hr_d & 0xFFFFFFFF
            if hr_u == 0x887A0004:  # DXGI_ERROR_UNSUPPORTED: permanently unavailable on this display
                self.disabled = True
            elif hr_u == 0x80070005:  # E_ACCESSDENIED: transient on lock screen / UAC / secure desktop
                self._access_denied_n += 1
                self._retry_after = now + min(15.0, 2.0 * self._access_denied_n)
            else:
                self._retry_after = now + 2.0
            return False
        self._access_denied_n = 0

        create_tex = _com_fn(device, 5, ctypes.c_long, ctypes.POINTER(_D3D11_TEXTURE2D_DESC),
                             ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))
        td = _D3D11_TEXTURE2D_DESC()
        td.Width, td.Height = self.w, self.h
        td.MipLevels = td.ArraySize = 1
        td.Format = 87  # DXGI_FORMAT_B8G8R8A8_UNORM
        td.SampleDesc.Count = 1
        td.Usage = 0  # D3D11_USAGE_DEFAULT
        gpu_copy = ctypes.c_void_p()
        hr_g = create_tex(ctypes.byref(td), None, ctypes.byref(gpu_copy))
        td.Usage = 3  # D3D11_USAGE_STAGING
        td.CPUAccessFlags = 0x20000  # D3D11_CPU_ACCESS_READ
        staging = ctypes.c_void_p()
        hr_s = create_tex(ctypes.byref(td), None, ctypes.byref(staging)) if hr_g == 0 else -1
        if hr_g != 0 or hr_s != 0:
            for p in (staging, gpu_copy, dupl, output1, output, context, device, adapter):
                _com_release(p)
            self.disabled = True
            return False

        self._objs = [staging, gpu_copy, dupl, output1, output, context, device, adapter]
        self._dupl, self._gpu_copy, self._staging = dupl, gpu_copy, staging
        self._acquire = _com_fn(dupl, 8, ctypes.c_long, wintypes.UINT,
                                ctypes.POINTER(_DXGI_OUTDUPL_FRAME_INFO), ctypes.POINTER(ctypes.c_void_p))
        self._release_frame = _com_fn(dupl, 14, ctypes.c_long)
        self._copy_res = _com_fn(context, 47, None, ctypes.c_void_p, ctypes.c_void_p)
        self._copy_sub = _com_fn(context, 46, None, ctypes.c_void_p, wintypes.UINT,
                                 wintypes.UINT, wintypes.UINT, wintypes.UINT,
                                 ctypes.c_void_p, wintypes.UINT, ctypes.POINTER(_D3D11_BOX))
        self._map = _com_fn(context, 14, ctypes.c_long, ctypes.c_void_p, wintypes.UINT,
                            wintypes.UINT, wintypes.UINT, ctypes.POINTER(_D3D11_MAPPED_SUBRESOURCE))
        self._unmap = _com_fn(context, 15, None, ctypes.c_void_p, wintypes.UINT)
        self._has_frame = False
        return True

    def grab_box(self, x0: int, y0: int, w: int, h: int, wait_ms: int = 0) -> np.ndarray | None:
        if x0 < 0 or y0 < 0 or w <= 0 or h <= 0 or x0 + w > self.w or y0 + h > self.h:
            return None
        if self._dupl is None and not self._init():
            return None
        deadline = time.perf_counter() + (0.05 if not self._has_frame else (wait_ms / 1000.0 if wait_ms > 0 else 0.0))
        got_present = False
        while True:
            rem_ms = max(0, int((deadline - time.perf_counter()) * 1000))
            info = _DXGI_OUTDUPL_FRAME_INFO()
            res = ctypes.c_void_p()
            hr = self._acquire(rem_ms, ctypes.byref(info), ctypes.byref(res))
            if hr == 0:
                # Moving the mouse triggers S_OK with LastPresentTime == 0 even when desktop pixels
                # did not change (or before the first present, when the surface is still black).
                if info.LastPresentTime == 0:
                    _com_release(res)
                    self._release_frame()
                    if time.perf_counter() < deadline:
                        continue
                    if not self._has_frame:
                        return None
                    break
                tex = ctypes.c_void_p()
                hr_q = _com_fn(res, 0, ctypes.c_long, ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p))(
                    ctypes.byref(_IID_ID3D11Texture2D), ctypes.byref(tex)
                )
                bad_format = False
                if hr_q == 0 and not self._has_frame:
                    td = _D3D11_TEXTURE2D_DESC()
                    _com_fn(tex, 10, None, ctypes.POINTER(_D3D11_TEXTURE2D_DESC))(ctypes.byref(td))
                    if td.Format not in _BGRA8_FORMATS or td.Width != self.w or td.Height != self.h:
                        bad_format = True
                if hr_q == 0 and not bad_format:
                    self._copy_res(self._gpu_copy, tex)
                _com_release(tex)
                _com_release(res)
                self._release_frame()
                if bad_format:
                    log.info("DXGI desktop format unsupported (HDR/10-bit?); falling back to mss")
                    self._teardown()
                    self.disabled = True
                    return None
                if hr_q != 0:
                    return None
                self._has_frame = True
                got_present = True
                break
            if hr == _DXGI_ERROR_WAIT_TIMEOUT:
                if not self._has_frame:
                    return None
                break
            # Access lost (Alt-Tab, UAC, display change): tear down and retry later; mss covers now.
            self._teardown()
            self._retry_after = time.monotonic() + 2.0
            return None

        self.last_fresh = got_present
        box = _D3D11_BOX(x0, y0, 0, x0 + w, y0 + h, 1)
        self._copy_sub(self._staging, 0, 0, 0, 0, self._gpu_copy, 0, ctypes.byref(box))
        mapped = _D3D11_MAPPED_SUBRESOURCE()
        if self._map(self._staging, 0, 1, 0, ctypes.byref(mapped)) != 0:
            return None
        try:
            if not mapped.pData or mapped.RowPitch < w * 4 or mapped.RowPitch % 4 != 0:
                return None
            row_px = mapped.RowPitch // 4
            buf = (ctypes.c_ubyte * (mapped.RowPitch * h)).from_address(mapped.pData)
            bgra = np.frombuffer(buf, dtype=np.uint8).reshape(h, row_px, 4)[:, :w, :]
            return cv2.cvtColor(bgra, cv2.COLOR_BGRA2BGR)
        finally:
            self._unmap(self._staging, 0)

    def _teardown(self) -> None:
        for p in self._objs:
            _com_release(p)
        self._objs.clear()
        self._dupl = self._gpu_copy = self._staging = None
        self._has_frame = False

    def close(self) -> None:
        self._teardown()


class ScreenGrabber:
    def __init__(self, monitor_index: int = 1):
        self.sct = mss.mss()
        mons = self.sct.monitors  # [0] = all monitors combined, [1..] = each monitor
        idx = monitor_index if 1 <= monitor_index < len(mons) else 1
        self.monitor = dict(mons[idx])
        self._dxgi: _DXGIGrabber | None = None
        self.last_fresh = True  # False when DXGI saw no new desktop frame since the last grab

    def enable_fast(self) -> None:
        """Use DXGI Desktop Duplication (~2-4 ms) on this grabber, falling back to mss if unavailable."""
        if self._dxgi is None:
            self._dxgi = _DXGIGrabber(self.monitor)

    def _grab_box(self, x0: int, y0: int, w: int, h: int, wait_ms: int = 0) -> np.ndarray:
        if self._dxgi is not None:
            img = self._dxgi.grab_box(x0, y0, w, h, wait_ms=wait_ms)
            if img is not None:
                self.last_fresh = self._dxgi.last_fresh
                return img
        self.last_fresh = True
        m = self.monitor
        shot = self.sct.grab({"left": m["left"] + x0, "top": m["top"] + y0, "width": w, "height": h})
        return np.ascontiguousarray(np.asarray(shot)[:, :, :3])

    @property
    def dxgi_active(self) -> bool:
        return self._dxgi is not None and not self._dxgi.disabled and self._dxgi._has_frame

    def grab(self, region: dict | None = None, wait_ms: int = 0) -> np.ndarray:
        """Return a BGR image of the whole monitor or of a region relative to it."""
        m = self.monitor
        if region is None:
            return self._grab_box(0, 0, int(m["width"]), int(m["height"]), wait_ms=wait_ms)
        return self._grab_box(int(region["x"]), int(region["y"]), int(region["w"]), int(region["h"]), wait_ms=wait_ms)

    def grab_many(self, regions: list[dict], wait_ms: int = 0) -> list[np.ndarray]:
        """BGR images of several regions (relative to the monitor) from ONE capture of the box
        around them."""
        if len(regions) == 1:
            return [self.grab(regions[0], wait_ms=wait_ms)]
        x0 = min(int(r["x"]) for r in regions)
        y0 = min(int(r["y"]) for r in regions)
        x1 = max(int(r["x"]) + int(r["w"]) for r in regions)
        y1 = max(int(r["y"]) + int(r["h"]) for r in regions)
        shot = self._grab_box(x0, y0, x1 - x0, y1 - y0, wait_ms=wait_ms)
        return [np.ascontiguousarray(shot[int(r["y"]) - y0:int(r["y"]) - y0 + int(r["h"]),
                                          int(r["x"]) - x0:int(r["x"]) - x0 + int(r["w"])])
                for r in regions]

    def close(self) -> None:
        if self._dxgi is not None:
            self._dxgi.close()
        self.sct.close()
