"""pip_capture.py — 唯一正确的 GDI 窗口捕获实现（共享模块）

## 为什么单独抽出来

曾经 7 个脚本各自手写 BITMAPINFOHEADER：

    bmi = ctypes.create_string_buffer(52)
    d = ctypes.cast(bmi, ctypes.POINTER(wintypes.DWORD)); d[0] = 40
    ctypes.cast(bmi, POINTER(LONG))[1] = w          # biWidth  ok
    ctypes.cast(bmi, POINTER(LONG))[2] = -h         # biHeight ok
    ctypes.cast(bmi, POINTER(WORD))[4] = 1          # ✗ 这是 offset 8/10，落在 biHeight 里
    ctypes.cast(bmi, POINTER(WORD))[5] = 32         # ✗ 这是 offset 10/12，跨 biHeight/biPlanes

正确的 biPlanes 在 offset 12、biBitCount 在 offset 14。写错后
CreateDIBSection 得到 biPlanes=0/biBitCount=0 的无效位图，任何绘制都是黑色，
于是被误判成「DWM 合成不可捕获」「分层窗拿不到」「主窗 PrintWindow 全黑」。

## 另外：gdi32/user32 必须声明 restype/argtypes
64 位下 HDC/HBITMAP/HGDIOBJ 是 HANDLE。不声明 restype 时 ctypes 默认 c_int，
指针被截断，SelectObject 选错对象 —— 同样全黑。

## 真实结论（用本模块重测）
- 屏幕 BitBlt              可用，能拿到真实像素
- 分层窗(UpdateLayeredWindow) 屏幕 BitBlt 可用
- Chromium D3D 窗 PrintWindow 仍为 0（独立问题：DWM 合成，需 DWM/PW_RENDERFULLCONTENT）

## 迁移状态（2026-12-08）
`pip_btn_read.py` / `pip_catch_window.py` / `pip_desktop_probe.py` / `pip_hunt_live.py` /
`pip_live_snap.py` / `pip_take_live.py` 手写的 DIB 偏移已就地修正为
`WORD[6]=biPlanes / WORD[7]=biBitCount`（等价于本模块的 ctypes Structure），
可继续用；新代码请直接 `import pip_capture`。
"""
import ctypes
from ctypes import wintypes

u = ctypes.windll.user32
g = ctypes.windll.gdi32


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [('biSize', wintypes.DWORD),
                ('biWidth', wintypes.LONG),
                ('biHeight', wintypes.LONG),
                ('biPlanes', wintypes.WORD),
                ('biBitCount', wintypes.WORD),
                ('biCompression', wintypes.DWORD),
                ('biSizeImage', wintypes.DWORD),
                ('biXPelsPerMeter', wintypes.LONG),
                ('biYPelsPerMeter', wintypes.LONG),
                ('biClrUsed', wintypes.DWORD),
                ('biClrImportant', wintypes.DWORD)]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [('bmiHeader', BITMAPINFOHEADER), ('bmiColors', wintypes.DWORD * 3)]


# ---- 原型声明（缺一个就可能拿到截断的句柄） ----
g.CreateCompatibleDC.restype = wintypes.HDC
g.CreateCompatibleDC.argtypes = [wintypes.HDC]
g.CreateCompatibleBitmap.restype = wintypes.HBITMAP
g.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
g.CreateDIBSection.restype = wintypes.HBITMAP
g.CreateDIBSection.argtypes = [wintypes.HDC, ctypes.POINTER(BITMAPINFO), wintypes.UINT,
                               ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD]
g.SelectObject.restype = wintypes.HGDIOBJ
g.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
g.GetDIBits.restype = ctypes.c_int
g.GetDIBits.argtypes = [wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT,
                        ctypes.c_void_p, ctypes.POINTER(BITMAPINFO), wintypes.UINT]
g.BitBlt.restype = wintypes.BOOL
g.BitBlt.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                     wintypes.HDC, ctypes.c_int, ctypes.c_int, wintypes.DWORD]
g.DeleteObject.restype = wintypes.BOOL
g.DeleteObject.argtypes = [wintypes.HGDIOBJ]
g.DeleteDC.restype = wintypes.BOOL
g.DeleteDC.argtypes = [wintypes.HDC]
u.GetDC.restype = wintypes.HDC
u.GetDC.argtypes = [wintypes.HWND]
u.GetWindowDC.restype = wintypes.HDC
u.GetWindowDC.argtypes = [wintypes.HWND]
u.ReleaseDC.restype = ctypes.c_int
u.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
u.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
u.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
u.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
u.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
u.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]

SRCCOPY_CAPTUREBLT = 0x00CC0020 | 0x40000000


def make_bmi(w, h):
    bi = BITMAPINFO()
    bi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    bi.bmiHeader.biWidth = w
    bi.bmiHeader.biHeight = -h          # 负数 = 自上而下
    bi.bmiHeader.biPlanes = 1
    bi.bmiHeader.biBitCount = 32
    bi.bmiHeader.biCompression = 0       # BI_RGB
    return bi


class Surface(object):
    """一块 32bpp 自上而下的内存位图，读出来直接是 RGB"""

    def __init__(self, w, h, ref_dc=None):
        self.w, self.h = int(w), int(h)
        self.ref = ref_dc if ref_dc is not None else u.GetDC(None)
        self._own_ref = ref_dc is None
        self._bmi = make_bmi(self.w, self.h)
        self.bits = ctypes.c_void_p()
        self.bmp = g.CreateDIBSection(self.ref, ctypes.byref(self._bmi), 0,
                                      ctypes.byref(self.bits), None, 0)
        if not self.bmp:
            raise RuntimeError('CreateDIBSection failed %dx%d' % (self.w, self.h))
        self.mem = g.CreateCompatibleDC(self.ref)
        self.old = g.SelectObject(self.mem, self.bmp)

    def read(self):
        """-> numpy uint8 (h, w, 3) RGB"""
        import numpy as np
        raw = ctypes.string_at(self.bits.value, self.w * self.h * 4)
        a = np.frombuffer(raw, np.uint8).reshape(self.h, self.w, 4)
        return a[:, :, 2::-1].copy()      # BGRA -> RGB

    def close(self):
        if self.mem:
            g.SelectObject(self.mem, self.old)
            g.DeleteDC(self.mem)
            self.mem = None
        if self.bmp:
            g.DeleteObject(self.bmp)
            self.bmp = None
        if self._own_ref and self.ref:
            u.ReleaseDC(None, self.ref)
            self.ref = None

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


def window_rect(hwnd):
    r = wintypes.RECT()
    u.GetWindowRect(hwnd, ctypes.byref(r))
    return r.left, r.top, r.right - r.left, r.bottom - r.top


def grab_screen(sx, sy, w, h, rop=SRCCOPY_CAPTUREBLT):
    """从屏幕取一块。分层窗(UpdateLayeredWindow)只能靠这条路拿真实像素。"""
    screen = u.GetDC(None)
    try:
        with Surface(w, h, ref_dc=screen) as s:
            ok = g.BitBlt(s.mem, 0, 0, w, h, screen, sx, sy, rop)
            return ok, s.read()
    finally:
        u.ReleaseDC(None, screen)


def grab_window(hwnd, rop=SRCCOPY_CAPTUREBLT):
    """按窗口矩形从屏幕取（会带上被遮挡的部分，仅作快速预览用 grab_screen）"""
    l, t, w, h = window_rect(hwnd)
    return grab_screen(l, t, w, h, rop)


def print_window(hwnd, flags=2, w=None, h=None):
    """PrintWindow。对 Chromium D3D 窗通常失败(ok=1 但全黑)，属对方渲染方式所致。"""
    _l, _t, ww, hh = window_rect(hwnd)
    w = ww if w is None else w
    h = hh if h is None else h
    hdc = u.GetWindowDC(hwnd)
    try:
        with Surface(w, h, ref_dc=hdc) as s:
            ok = u.PrintWindow(hwnd, s.mem, flags)
            return ok, s.read()
    finally:
        u.ReleaseDC(hwnd, hdc)


def blit_from_dc(hwnd, w=None, h=None, use_client_dc=False, rop=SRCCOPY_CAPTUREBLT):
    """从窗口自身 DC BitBlt（分层窗走这条路通常是空的，用 grab_screen 代替）"""
    _l, _t, ww, hh = window_rect(hwnd)
    w = ww if w is None else w
    h = hh if h is None else h
    src = u.GetDC(hwnd) if use_client_dc else u.GetWindowDC(hwnd)
    try:
        with Surface(w, h, ref_dc=src) as s:
            ok = g.BitBlt(s.mem, 0, 0, w, h, src, 0, 0, rop)
            return ok, s.read()
    finally:
        u.ReleaseDC(hwnd, src)


def stats(rgb):
    import numpy as np
    a = np.asarray(rgb)
    return dict(size=[int(a.shape[1]), int(a.shape[0])],
                uniq=int(len(np.unique(a.reshape(-1, 3), axis=0))),
                mean=[round(float(x), 1) for x in a.reshape(-1, 3).mean(axis=0)],
                std=round(float(a.std()), 2))


def cls(hwnd):
    b = ctypes.create_unicode_buffer(256)
    u.GetClassNameW(hwnd, b, 256)
    return b.value


def title(hwnd):
    b = ctypes.create_unicode_buffer(512)
    u.GetWindowTextW(hwnd, b, 512)
    return b.value
