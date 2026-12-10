"""pip_style_clone.py — 宿主应用 PiP 虚拟光标 / 点击波纹 1:1 复刻
=================================================================
所有几何、颜色、时序常量取自 pip_main.exe 反编译与内存 dump（见
内部逆向笔记 §3/§4），非猜测。

宿主应用原实现：
  pip::cursor::VirtualCursorWindow (类名 PipVirtualCursor)
    ExStyle 0x080800A0 = LAYERED|TRANSPARENT|TOOLWINDOW|NOACTIVATE, Style WS_POPUP
    WIC 解码 PNG → Direct2D CreateWicBitmapRenderTarget(PBGRA) → 每帧 FillEllipse/DrawEllipse
    → UpdateLayeredWindow(ULW_ALPHA)；16ms SetTimer 步进
  pip::cursor::ClickRippleWindow (类名 PipClickRipple) 同套管线

本复刻：纯 ctypes + numpy 做 CPU 渲染（距离场抗锯齿），窗口样式/颜色/时序逐项对齐。

用法：
  python pip_style_clone.py                      # 光标跟随真实鼠标，每 1.2s 自动点击
  python pip_style_clone.py --move 400 300       # 平滑移动到 (400,300)
  python pip_style_clone.py --click 800 600      # 在 (800,600) 播一次点击波纹
  python pip_style_clone.py --demo               # 演示：移动 + 连点
"""
import argparse
import ctypes
import math
import os
import sys
import time
from ctypes import wintypes

import numpy as np
from PIL import Image

# ---------------- 宿主应用原版常量（pip_main.exe 内存实测，勿改） ----------------
CENTER_K       = 0.5        # 0x140227558 中心点系数
RING_DURATION  = 0.28       # 0x140227598 主环动画时长(s)
RING_R_START   = 0.45       # 0x1402275a8
RING_R_END     = 1.8        # 0x1402275d8
RING_A_START   = 0.75       # 0x1402275c0
WAVE_R_STEP    = 0.5        # 0x1402275b0 波纹环半径步进
WAVE_T_OFFSET  = 0.12       # 0x140227580
WAVE_T_GROWTH  = 0.16       # 0x140227588
WAVE_T_BASE    = 0.62       # 0x1402275b8
WAVE_A_START   = 0.18       # 0x140227590
CLAMP_MAX      = 1.0        # 0x1402275c8
ANIM_TAIL      = 1.23       # 0x1402275d0 动画超时余量
CLICK_MS_DEF   = 1230       # 0x140227600 点击波纹默认时长(ms)
CLICK_MS_MIN   = 50         # 0x140227564 = 0x32
CLICK_MS_MAX   = 5000       # 0x140227548 = 0x1388
MOVE_MS_MAX    = 1000.0     # 0x1402275f8 移动动画上限
MOVE_SPEED_DEF = 447.999969  # 0x140227620 像素/秒（移动速度）
CURSOR_SIZE_DEF = 32        # 0x1402275e8 默认光标尺寸(px)
SIZE_MIN, SIZE_MAX = 64, 1024   # 窗口尺寸 clamp（FUN_1401434b0）
COLOR_A = (0.368627, 0.811765, 1.0, 1.0)   # 0x1402278b0 #5ECFFF 主环
COLOR_B = (0.725490, 0.933333, 1.0, 1.0)   # 0x1402278c0 #B9EEFF 波纹
TIMER_MS = 16               # SetTimer(hwnd, 1, 0x10, NULL)

EXSTYLE = 0x080800A0        # LAYERED|TRANSPARENT|TOOLWINDOW|NOACTIVATE
STYLE = 0x80000000          # WS_POPUP

# 速度表（0x140224fe0，4 段：t -> 倍速），agent_cursor.set_speed_level 用
SPEED_TABLE = [(0.12, 1.49), (0.72, 1.805), (0.58, 1.77), (0.30, 1.65)]

VD_APP = os.environ.get('VD_APP', r'F:\宿主应用\the host application\app')
VD_CURSOR = os.path.join(VD_APP, 'pip', 'cursor-blue-white.png')
VD_CURSOR_GRAY = os.path.join(VD_APP, 'sdks', 'aha_cua',
                                   'resources', 'icon', 'host-app', 'cursor-gray-white.png')

user32 = ctypes.windll.user32
gdi32 = ctypes.windll.gdi32
kernel32 = ctypes.windll.kernel32

# ---------------- Win32 结构 ----------------
class BLENDFUNCTION(ctypes.Structure):
    _fields_ = [('BlendOp', ctypes.c_ubyte), ('BlendFlags', ctypes.c_ubyte),
                ('SourceConstantAlpha', ctypes.c_ubyte), ('AlphaFormat', ctypes.c_ubyte)]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [('biSize', wintypes.DWORD), ('biWidth', wintypes.LONG),
                ('biHeight', wintypes.LONG), ('biPlanes', wintypes.WORD),
                ('biBitCount', wintypes.WORD), ('biCompression', wintypes.DWORD),
                ('biSizeImage', wintypes.DWORD), ('biXPelsPerMeter', wintypes.LONG),
                ('biYPelsPerMeter', wintypes.LONG), ('biClrUsed', wintypes.DWORD),
                ('biClrImportant', wintypes.DWORD)]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [('bmiHeader', BITMAPINFOHEADER), ('bmiColors', wintypes.DWORD * 3)]


WC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT,
                        ctypes.c_size_t, ctypes.c_ssize_t)


class WNDCLASS(ctypes.Structure):
    _fields_ = [('style', wintypes.UINT), ('lpfnWndProc', ctypes.c_void_p),
                ('cbClsExtra', ctypes.c_int), ('cbWndExtra', ctypes.c_int),
                ('hInstance', wintypes.HINSTANCE), ('hIcon', wintypes.HANDLE),
                ('hCursor', wintypes.HANDLE), ('hbrBackground', wintypes.HANDLE),
                ('lpszMenuName', wintypes.LPCWSTR), ('lpszClassName', wintypes.LPCWSTR)]


# ---------------- 缓动 / 插值（对齐 FUN_140141f10 / FUN_140143240） ----------------
def clamp01(x):
    return 0.0 if x <= 0.0 else (CLAMP_MAX if x >= CLAMP_MAX else x)


def ease_out_quad(x):
    """FUN_140141f10: 1 - (1-x)^2"""
    c = clamp01(x)
    return CLAMP_MAX - (CLAMP_MAX - c) * (CLAMP_MAX - c)


def lerp(a, b, t):
    """FUN_140143240: a + (b-a)*t"""
    return a + (b - a) * t


# ---------------- CPU 渲染（替代 Direct2D，几何/颜色一致） ----------------
class Renderer:
    """把主环 + 3 圈波纹画成 32bpp 预乘 BGRA 位图。"""

    def __init__(self):
        self._cache = {}

    def _grid(self, size):
        if size in self._cache:
            return self._cache[size]
        c = (np.arange(size, dtype=np.float32) + 0.5) - size * CENTER_K
        gx = c[None, :]
        gy = c[:, None]
        d = np.sqrt(gx * gx + gy * gy)
        self._cache[size] = d
        return d

    def draw(self, size, cursor_px, ring_t, wave_t):
        """返回 (size,size,4) uint8 预乘 BGRA。ring_t: 0..1 主环进度; wave_t: 点击动画进度"""
        d = self._grid(size)
        img = np.zeros((size, size, 4), dtype=np.float32)
        half = max(1.0, cursor_px * CENTER_K)

        # --- 主环（FUN_1401438f0 前半）：t<=0.28 时按 easeOutQuad 扩张并淡出
        if ring_t is not None and 0.0 <= ring_t <= RING_DURATION:
            e = ease_out_quad(ring_t / RING_DURATION)
            alpha = lerp(RING_A_START, 0.0, e)
            radius = lerp(RING_R_START, RING_R_END, e) * half
            if alpha > 0.001 and radius > 0.5:
                # 环形描边：宽度按半径等比（宿主应用用 FillEllipse 画的是实心环+中心镂空，
                # 这里用 smoothstep 得到同视觉的软边环）
                band = max(1.0, radius * 0.22)
                m = np.clip((radius + band - d) / band, 0, 1) * np.clip((d - (radius - band)) / band, 0, 1)
                a = m * alpha
                self._blend(img, COLOR_A, a)

        # --- 3 圈波纹（同函数后半）：半径步进 0.5，时间偏移 0.12、膨胀 0.16、基准 0.62
        if wave_t is not None and wave_t >= 0.0:
            for i in range(3):
                radius_scale = lerp(1.0, RING_R_END, i * WAVE_R_STEP)
                tt = (wave_t - i * WAVE_T_OFFSET) / (i * WAVE_T_GROWTH + WAVE_T_BASE)
                if 0.0 <= tt <= CLAMP_MAX:
                    a0 = lerp(WAVE_A_START, CLAMP_MAX, tt)
                    rad = clamp01(tt) * radius_scale * half
                    if rad > 0.5:
                        width = max(1.0, rad * 0.16)
                        m = np.clip((rad + width - d) / width, 0, 1) * np.clip((d - (rad - width)) / width, 0, 1)
                        self._blend(img, COLOR_B, m * a0 * 0.85)

        # --- 光标位图（256x256 缩放到 cursor_px；FUN_1401438f0 把位图左上角放在窗口中心）
        if cursor_px > 0:
            cur = self._cursor_sprite(int(max(8, round(cursor_px))))
            self._composite(img, cur)

        out = np.empty((size, size, 4), dtype=np.uint8)
        a = np.clip(img[:, :, 3], 0, 1)
        out[:, :, 0] = np.clip(img[:, :, 0] / np.maximum(a, 1e-6) * 255 * a, 0, 255)  # 预乘 B
        out[:, :, 1] = np.clip(img[:, :, 1] / np.maximum(a, 1e-6) * 255 * a, 0, 255)  # 预乘 G
        out[:, :, 2] = np.clip(img[:, :, 2] / np.maximum(a, 1e-6) * 255 * a, 0, 255)  # 预乘 R
        out[:, :, 3] = np.clip(a * 255, 0, 255)
        return out

    @staticmethod
    def _blend(img, color, mask):
        """把 color（非预乘 RGBA）按 mask 叠到 img（预乘累加）"""
        a = np.clip(mask, 0, 1) * color[3]
        for i in range(3):
            img[:, :, i] = img[:, :, i] * (1 - a) + color[i] * a
        img[:, :, 3] = img[:, :, 3] * (1 - a) + a

    def _cursor_sprite(self, px):
        key = ('sprite', px)
        if key in self._cache:
            return self._cache[key]
        path = VD_CURSOR if os.path.exists(VD_CURSOR) else VD_CURSOR_GRAY
        if not os.path.exists(path):
            self._cache[key] = None
            return None
        im = Image.open(path).convert('RGBA')
        # 裁掉透明边，让箭头尖角对齐窗口中心（宿主应用 bbox (63,61)-(215,198)）
        bbox = im.getbbox()
        if bbox:
            im = im.crop(bbox)
        # cursor_px 指箭头本身的高度（不是 256 画布），按 bbox 等比缩放
        scale = px / float(max(im.width, im.height))
        nw, nh = max(1, int(im.width * scale)), max(1, int(im.height * scale))
        im = im.resize((nw, nh), Image.LANCZOS)
        arr = np.asarray(im, dtype=np.float32) / 255.0
        sprite = np.zeros((nh, nw, 4), dtype=np.float32)
        a = arr[:, :, 3]
        for i in range(3):
            sprite[:, :, i] = arr[:, :, i] * a
        sprite[:, :, 3] = a
        self._cache[key] = sprite
        return sprite

    @staticmethod
    def _composite(img, sprite):
        if sprite is None:
            return
        H, W = img.shape[:2]
        h, w = sprite.shape[:2]
        # 箭头尖角（左上角）对准中心
        x0 = int(round(W * CENTER_K)) - 2
        y0 = int(round(H * CENTER_K)) - 2
        xs, ys = max(0, x0), max(0, y0)
        xe, ye = min(W, x0 + w), min(H, y0 + h)
        if xe <= xs or ye <= ys:
            return
        sub = sprite[ys - y0:ye - y0, xs - x0:xe - x0]
        dst = img[ys:ye, xs:xe]
        sa = sub[:, :, 3]
        for i in range(3):
            dst[:, :, i] = dst[:, :, i] * (1 - sa) + sub[:, :, i]
        dst[:, :, 3] = dst[:, :, 3] * (1 - sa) + sa


# ---------------- 分层窗口 ----------------
class LayeredWindow:
    def __init__(self, cls_name, size=64):
        self.size = size
        self.hinst = kernel32.GetModuleHandleW(None)
        self._wndproc = WC(self._proc)
        wc = WNDCLASS(0, ctypes.cast(self._wndproc, ctypes.c_void_p), 0, 0, self.hinst,
                      None, None, None, None, cls_name)
        user32.RegisterClassW(ctypes.byref(wc))
        self.hwnd = user32.CreateWindowExW(
            EXSTYLE, cls_name, cls_name, STYLE,
            0, 0, size, size, None, None, self.hinst, None)
        self._dib = None
        self._bits = None
        self._old = None
        self._make_dib(size)

    def _proc(self, h, msg, w, l):
        return user32.DefWindowProcW(h, msg, ctypes.c_size_t(w), ctypes.c_ssize_t(l))

    def _make_dib(self, size):
        bi = BITMAPINFO()
        bi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bi.bmiHeader.biWidth = size
        bi.bmiHeader.biHeight = -size        # top-down，与宿主应用一致
        bi.bmiHeader.biPlanes = 1
        bi.bmiHeader.biBitCount = 32
        bi.bmiHeader.biCompression = 0       # BI_RGB
        bits = ctypes.c_void_p()
        hdc = user32.GetDC(None)
        hbmp = gdi32.CreateDIBSection(hdc, ctypes.byref(bi), 0, ctypes.byref(bits), None, 0)
        user32.ReleaseDC(None, hdc)
        if self._dib:
            gdi32.DeleteObject(self._dib)
        self._dib, self._bits = hbmp, bits
        self.size = size

    def submit(self, bgra, cx, cy, alpha=255):
        """UpdateLayeredWindow：以 (cx,cy) 为窗口中心（FUN_140143d40）"""
        size = bgra.shape[0]
        if size != self.size:
            self._make_dib(size)
        ctypes.memmove(self._bits, bgra.ctypes.data, bgra.nbytes)
        screen = user32.GetDC(None)
        mem = gdi32.CreateCompatibleDC(screen)
        old = gdi32.SelectObject(mem, self._dib)
        bf = BLENDFUNCTION(0, 0, alpha, 1)   # AC_SRC_OVER / AC_SRC_ALPHA
        pt_dst = wintypes.POINT(int(cx - size // 2), int(cy - size // 2))
        sz = wintypes.SIZE(size, size)
        pt_src = wintypes.POINT(0, 0)
        user32.UpdateLayeredWindow(self.hwnd, screen, ctypes.byref(pt_dst), ctypes.byref(sz),
                                   mem, ctypes.byref(pt_src), 0, ctypes.byref(bf), 2)
        gdi32.SelectObject(mem, old)
        gdi32.DeleteDC(mem)
        user32.ReleaseDC(None, screen)

    def show(self):
        user32.ShowWindow(self.hwnd, 4)      # SW_SHOWNOACTIVATE
        user32.SetWindowPos(self.hwnd, -1, 0, 0, 0, 0, 0x13)

    def hide(self):
        user32.ShowWindow(self.hwnd, 0)

    def destroy(self):
        if self._dib:
            try:
                gdi32.DeleteObject(self._dib)
            except Exception:
                pass
            self._dib = None
        if self.hwnd:
            try:
                user32.DestroyWindow(self.hwnd)
            except Exception:
                pass
            self.hwnd = None


# ---------------- 服务（对齐 VirtualCursorService） ----------------
class VirtualCursor:
    """pip::cursor::VirtualCursorService 等价物"""

    def __init__(self, cursor_px=CURSOR_SIZE_DEF):
        self.renderer = Renderer()
        self.cursor_px = cursor_px
        self.win = LayeredWindow('PipVirtualCursor')
        self.x = self.y = 0
        self.visible = False
        self._anim = None      # (x0,y0,x1,y1,t0,dur)
        self._click = None     # (t0, dur, x, y)
        self.win_size = self._window_size(cursor_px)

    @staticmethod
    def _window_size(cursor_px):
        """FUN_1401434b0：2*px*(rMax*0.5 + pad) → clamp[64,1024] → 取偶"""
        raw = 2.0 * cursor_px * (RING_R_END * 0.5 + 0.0)
        raw = max(raw, 2.0 * cursor_px)
        n = int(math.floor(raw + 0.5))
        n = min(max(n, SIZE_MIN), SIZE_MAX)
        n &= ~1
        return n

    def set_cursor_size(self, px):
        self.cursor_px = max(1, int(px))
        self.win_size = self._window_size(self.cursor_px)

    def show_at(self, x, y):
        self.x, self.y = int(x), int(y)
        self.visible = True
        self._render(None, None)
        self.win.show()

    def hide(self):
        self.visible = False
        self.win.hide()

    def move_to(self, x, y, ms=None):
        """FUN_14013bca0/FUN_140143050：easeOutQuad 插值，速度 448px/s，上限 1000ms"""
        dist = math.hypot(x - self.x, y - self.y)
        if ms is None:
            ms = min(MOVE_MS_MAX, dist / MOVE_SPEED_DEF * 1000.0)
        ms = max(1.0, ms)
        self._anim = (self.x, self.y, int(x), int(y), time.perf_counter(), ms / 1000.0)
        return ms

    def click_at(self, x, y, ms=None):
        """FUN_1401432f0：默认 1230ms，clamp [50,5000]"""
        if ms is None:
            ms = CLICK_MS_DEF
        ms = min(max(int(ms), CLICK_MS_MIN), CLICK_MS_MAX)
        self._click = (time.perf_counter(), ms / 1000.0, int(x), int(y))
        return ms

    # ---- 渲染循环
    def _render(self, ring_t, wave_t):
        frame = self.renderer.draw(self.win_size, self.cursor_px, ring_t, wave_t)
        cx, cy = self._current_pos()
        self.win.submit(frame, cx, cy)

    def _current_pos(self):
        if self._anim:
            x0, y0, x1, y1, t0, dur = self._anim
            t = (time.perf_counter() - t0) / dur
            if t >= 1.0:
                self.x, self.y = x1, y1
                self._anim = None
                return self.x, self.y
            e = ease_out_quad(t)
            return int(round(lerp(x0, x1, e))), int(round(lerp(y0, y1, e)))
        return self.x, self.y

    def tick(self):
        """等价 WM_TIMER(id=1, 16ms)：推进动画并提交一帧"""
        if not self.visible:
            return
        ring_t = wave_t = None
        if self._anim:
            cx, cy = self._current_pos()
            ring_t = None
        if self._click:
            t0, dur, cxp, cyp = self._click
            t = (time.perf_counter() - t0) / dur
            if t >= ANIM_TAIL:
                self._click = None
            else:
                wave_t = t
        self._render(ring_t, wave_t)


# ---------------- 演示 ----------------
def demo_follow(seconds=8.0):
    vc = VirtualCursor()
    pt = wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(pt))
    vc.show_at(pt.x, pt.y)
    print(f'[clone] window={vc.win_size}px cursor={vc.cursor_px}px  ctrl-c 退出')
    last = time.perf_counter()
    last_click = 0.0
    try:
        while time.perf_counter() - last < seconds:
            user32.GetCursorPos(ctypes.byref(pt))
            if abs(pt.x - vc.x) > 2 or abs(pt.y - vc.y) > 2:
                vc.x, vc.y = pt.x, pt.y
            now = time.perf_counter()
            if now - last_click > 1.2:
                vc.click_at(pt.x, pt.y)
                last_click = now
            vc.tick()
            time.sleep(TIMER_MS / 1000.0)
    except KeyboardInterrupt:
        pass
    vc.win.destroy()


def demo_move(x, y, ms=None):
    vc = VirtualCursor()
    pt = wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(pt))
    vc.show_at(pt.x, pt.y)
    dur = vc.move_to(x, y, ms)
    print(f'[clone] move {pt.x},{pt.y} -> {x},{y}  {dur:.0f}ms')
    end = time.perf_counter() + dur / 1000.0 + 0.4
    while time.perf_counter() < end:
        vc.tick()
        time.sleep(TIMER_MS / 1000.0)
    vc.win.destroy()


def demo_click(x, y, ms=None):
    vc = VirtualCursor()
    vc.show_at(x, y)
    dur = vc.click_at(x, y, ms)
    print(f'[clone] click {x},{y}  {dur}ms')
    end = time.perf_counter() + dur / 1000.0 * ANIM_TAIL
    while time.perf_counter() < end:
        vc.tick()
        time.sleep(TIMER_MS / 1000.0)
    vc.win.destroy()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--move', nargs=2, type=int, metavar=('X', 'Y'))
    ap.add_argument('--click', nargs=2, type=int, metavar=('X', 'Y'))
    ap.add_argument('--ms', type=int, default=None)
    ap.add_argument('--size', type=int, default=CURSOR_SIZE_DEF)
    ap.add_argument('--demo', action='store_true')
    args = ap.parse_args()

    if args.move:
        demo_move(*args.move, args.ms)
    elif args.click:
        demo_click(*args.click, args.ms)
    elif args.demo:
        demo_move(900, 500)
        demo_click(900, 500)
    else:
        demo_follow()


if __name__ == '__main__':
    main()
