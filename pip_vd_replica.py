# -*- coding: utf-8 -*-
"""pip_vd_replica.py — 隔离虚拟桌面 PiP 1:1 复刻 v3（2026-12-09 重写）

## 逆向依据（真实宿主前端协议，非猜测）
  biz_named/static/js/async/windows-gui-pip_page.1c601d5dfb.js
  biz_named/static/css/async/windows-gui-pip_page.1396285a51.css

  1) 形态协议 setPipPresentation({kind:"show", profile}):
     - fixed:      340x191（可用区不足时 t=min(1,(r-32)/340,(r-32)/191) 整体缩放），
                   cornerRadius 12，按钮 close(anchor top_right, offset -8,8) /
                   open(-44,8)，26x26 hitTestPadding 4，
                   placement bottom_right(-16,-16)，snap top/bottom(inset 16, threshold 24)
     - aspect_fit: 无按钮，cornerRadius 8；
                   画面 = CSS pipSurface: width=min(100cqw,177.78cqh) aspect 16:9，
                   页面 padding 20px，surface 圆角 8px（即 20px 暗色边框内居中 16:9）
  2) 稳定性三层协议（此前完全缺失 —— "切换互踩/闪退"的根因）:
     - 几何变化期间 RDP 视窗不参与绘制（hide），稳定后一次性 rect + visible
     - 窗口尺寸连续变化走防抖，只应用最后一次几何
     - revision 单调 + 单一串行通道（本实现用队列串行化全部 SDK 调用）
  3) 线程模型:
     - 主线程 = 唯一 UI 线程：建窗/绘制/按钮/消息泵全部同线程（无跨线程窗口操作）
     - SDK 工作线程 = 串行任务队列：所有 PipSdk_* 调用只在它上面发生

## 用法
  python pip_vd_replica.py                    # aspect 档（736x414，可用 --size 指定）
  python pip_vd_replica.py --chrome fixed     # fixed 悬浮小窗档
  python pip_vd_replica.py --chrome desktop   # 主桌面控制台版面（736x414）
  python pip_vd_replica.py --snap out.png     # 起窗→截图→退出（无人值守自检）
  python pip_vd_replica.py --agent-demo       # 自动演示 agent 输入

交互：拖动暗色边框移动；aspect 档拖边缘缩放；双击边框 在 fixed↔aspect 间切换；
      固定档按钮：关闭 / 展开为窗口；Esc 退出（调试路径，与宿主应用一致）。
"""
import argparse
import ctypes
import os
import queue
import sys
import threading
import time
from ctypes import wintypes

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import pip_sdk_live as L                                   # noqa: E402
import pip_style_clone as SC                               # noqa: E402
import pip_desktop_clone as DC                             # noqa: E402
import win_beauty as WB                                    # noqa: E402

user32 = SC.user32
gdi32 = SC.gdi32

# ── ctypes 原型（统一 c_void_p，避免跨模块 argtypes 污染）──────────────────
def _proto(mod, name, args, restype):
    fn = getattr(mod, name)
    fn.argtypes = args
    fn.restype = restype


_proto(user32, 'FillRect', [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p], ctypes.c_int)
_proto(gdi32, 'CreateSolidBrush', [ctypes.c_uint], ctypes.c_void_p)
_proto(gdi32, 'CreateRoundRectRgn', [ctypes.c_int] * 6, ctypes.c_void_p)
_proto(gdi32, 'FillRgn', [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p], ctypes.c_int)
_proto(gdi32, 'DeleteObject', [ctypes.c_void_p], ctypes.c_int)
# LayeredWindow 用到的 GDI —— 跨模块 argtypes 污染防护（pip_capture 会绑 LP_BITMAPINFO）
_proto(gdi32, 'CreateDIBSection', [ctypes.c_void_p] * 6, ctypes.c_void_p)
_proto(gdi32, 'SelectObject', [ctypes.c_void_p, ctypes.c_void_p], ctypes.c_void_p)
_proto(gdi32, 'CreateCompatibleDC', [ctypes.c_void_p], ctypes.c_void_p)
_proto(gdi32, 'DeleteDC', [ctypes.c_void_p], ctypes.c_int)
_proto(user32, 'GetDC', [ctypes.c_void_p], ctypes.c_void_p)
_proto(user32, 'ReleaseDC', [ctypes.c_void_p, ctypes.c_void_p], ctypes.c_int)
_proto(user32, 'ClientToScreen', [ctypes.c_void_p, ctypes.c_void_p], ctypes.c_int)
_proto(user32, 'ShowWindow', [ctypes.c_void_p, ctypes.c_int], ctypes.c_int)
_proto(user32, 'GetClassNameW', [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int], ctypes.c_int)
_proto(user32, 'GetWindow', [ctypes.c_void_p, ctypes.c_uint], ctypes.c_void_p)
_proto(user32, 'SystemParametersInfoW', [ctypes.c_uint, ctypes.c_uint,
                                         ctypes.c_void_p, ctypes.c_uint], ctypes.c_int)
_proto(user32, 'SetWindowPos', [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int,
                                ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                ctypes.c_uint], ctypes.c_int)

# ── 常量（全部来自前端协议实测，见文件头）────────────────────────────────
AR = L.DW / float(L.DH)          # 16:9
PAD = 20                         # CSS root padding（画面四周暗色边框）
FIXED_W, FIXED_H = 340, 191      # fixed 档基准尺寸
SCALE_MARGIN = 16                # fixed 缩放余量：t=min(1,(r-2*16)/340,...)
BTN_PX = 26                      # 原生按钮 26x26
BOTTOM_RIGHT_OFF = 16            # 锚定 bottom_right(-16,-16)
SNAP_THRESHOLD = 24              # 吸附阈值
SNAP_INSET = 16                  # 吸附内缩
EDGE_HIT = 12                    # 缩放边缘命中宽
MIN_W, MIN_H = 240, 160
# 主桌面控制窗：真实宿主应用窗口实测 807x614（含 33px 标题栏），客户区 792x606，
# host 面板在客户区 (28,126)，隔离桌面视图贴到窗口右缘 (489,228) 318x118。
# 依据 pip_hunt/desktop/full_ChromeWidg_807x614.png 逐像素测量（2026-12-10）。
DESKTOP_W, DESKTOP_H = 807, 614
DESKTOP_TITLE_H = 34                       # 标题栏 y0..33
DESKTOP_PANE = (489, 228, 318, 118)        # 隔离桌面 RDP 视图（窗口坐标）
DESKTOP_CAPTURE = os.environ.get(
    'VD_REF_PNG',
    os.path.join(os.path.dirname(os.path.abspath(__file__)), 'ref',
                 'full_ChromeWidg_807x614.png'))   # 缺失时自动退回合成版面
DESKTOP_DISP_SCALE = 2                     # 动态分辨率倍数（保持 pane 纵横比）
DESKTOP_BTN = {                            # 标题栏原生按钮列区（实测 x 741/763/785）
    'min': (741, 0, 22, DESKTOP_TITLE_H),
    'max': (763, 0, 22, DESKTOP_TITLE_H),
    'close': (785, 0, 22, DESKTOP_TITLE_H),
}
BG = (12, 12, 12)                # 宿主暗色底 #0C0C0C（fixed 实测）
SURF_BG = (4, 4, 6)              # 画面占位（RDP 隐藏期间）

WM = dict(SIZE=0x0005, ERASEBKGND=0x0014, PAINT=0x000F, NCHITTEST=0x0084,
          NCCALCSIZE=0x0083, TIMER=0x0113, DESTROY=0x0002, MOVE=0x0003,
          ENTERSIZEMOVE=0x0231, EXITSIZEMOVE=0x0232, GETMINMAXINFO=0x0024,
          NCLBUTTONDBLCLK=0x00A3, CLOSE=0x0010, SYSCOMMAND=0x0112,
          ACTIVATE=0x0006, SHOWWINDOW=0x0018)
WM_APP_SWITCH = 0x0400 + 101     # 按钮/双击触发的形态切换（消息循环内执行，避免自毁崩溃）
WM_APP_STATE = 0x0400 + 102      # SDK 会话就绪 → UI 重排
TIMER_DEBOUNCE = 2               # 几何防抖定时器
TIMER_ESC = 3                    # Esc 退出轮询

HT = dict(CLIENT=1, CAPTION=2, LEFT=10, RIGHT=11, TOP=12, TOPLEFT=13,
          TOPRIGHT=14, BOTTOM=15, BOTTOMLEFT=16, BOTTOMRIGHT=17)


class MINMAXINFO(ctypes.Structure):
    _fields_ = [('ptReserved', wintypes.POINT), ('ptMaxSize', wintypes.POINT),
                ('ptMaxPosition', wintypes.POINT), ('ptMinTrackSize', wintypes.POINT),
                ('ptMaxTrackSize', wintypes.POINT)]


class PAINTSTRUCT(ctypes.Structure):
    _fields_ = [('hdc', ctypes.c_void_p), ('fErase', ctypes.c_int),
                ('rcPaint', wintypes.RECT), ('fRestore', ctypes.c_int),
                ('fIncUpdate', ctypes.c_int),
                ('rgbReserved', ctypes.c_ubyte * 32)]


def rgb_color(r, g, b):
    return gdi32.CreateSolidBrush((b << 16) | (g << 8) | r)


def _cref(r, g, b):
    return (b << 16) | (g << 8) | r


def _fill(hdc, x0, y0, x1, y1, brush):
    rc = wintypes.RECT(int(x0), int(y0), int(x1), int(y1))
    user32.FillRect(hdc, ctypes.byref(rc), brush)


def _fill_round(hdc, x0, y0, x1, y1, radius, brush):
    rgn = gdi32.CreateRoundRectRgn(int(x0), int(y0), int(x1) + 1, int(y1) + 1,
                                   int(radius) * 2, int(radius) * 2)
    if rgn:
        gdi32.FillRgn(hdc, rgn, brush)
        gdi32.DeleteObject(rgn)


def surface_rect(w, h):
    """CSS pipSurface 精确复刻：width=min(100cqw,177.78cqh)，aspect 16:9，居中。
    20px padding 内，画面按 16:9 等比放入并居中（窗口非 16:9 时四周留暗色边）。"""
    iw = max(16, w - 2 * PAD)
    ih = max(16, h - 2 * PAD)
    sw = min(float(iw), ih * AR)
    sh = sw / AR
    x = int(round((w - sw) / 2.0))
    y = int(round((h - sh) / 2.0))
    return x, y, max(16, int(round(sw))), max(16, int(round(sh)))


class LayoutPainter(object):
    """desktop 档：把 pip_desktop_clone.render_host 的版面位图画到窗口"""

    def __init__(self, w, h, img):
        import numpy as np
        self.w, self.h = w, h
        a = np.asarray(img.convert('RGB')).astype(np.uint8)
        bgra = np.dstack([a[..., 2], a[..., 1], a[..., 0],
                          np.full((h, w), 255, np.uint8)])
        bgra = np.ascontiguousarray(bgra)
        bi = SC.BITMAPINFO()
        bi.bmiHeader.biSize = ctypes.sizeof(SC.BITMAPINFOHEADER)
        bi.bmiHeader.biWidth = w
        bi.bmiHeader.biHeight = -h
        bi.bmiHeader.biPlanes = 1
        bi.bmiHeader.biBitCount = 32
        bi.bmiHeader.biCompression = 0
        bits = ctypes.c_void_p()
        hdc = user32.GetDC(None)
        self.bmp = gdi32.CreateDIBSection(hdc, ctypes.byref(bi), 0,
                                          ctypes.byref(bits), None, 0)
        self.mem = gdi32.CreateCompatibleDC(hdc)
        user32.ReleaseDC(None, hdc)
        gdi32.SelectObject(self.mem, self.bmp)
        ctypes.memmove(bits, bgra.ctypes.data, bgra.nbytes)

    def paint(self, hdc):
        gdi32.BitBlt(hdc, 0, 0, self.w, self.h, self.mem, 0, 0, 0x00CC0020)

    def destroy(self):
        if self.mem:
            gdi32.DeleteDC(self.mem)
            self.mem = None
        if self.bmp:
            gdi32.DeleteObject(self.bmp)
            self.bmp = None


# ───────────────────────── 固定档按钮（原生同规格）─────────────────────────
# 按钮原图（宿主前端 closeButtonImage/openWindowButtonImage）不随包分发：
# 默认找本目录 img/，缺失时用 PIL 画同规格 ✕ / □ 兜底。
IMG_DIR = os.environ.get('VD_IMG_DIR',
                         os.path.join(os.path.dirname(os.path.abspath(__file__)), 'img'))
ICON_LIGHT = (255, 255, 255, 246)
# 前端协议原文：close(top_right, -8, 8) / open(-44, 8)，26x26
BTN_SPEC_FIXED = (('close', -8, 8, 'closeButtonImage.png'),
                  ('open', -44, 8, 'openWindowButtonImage.png'))


def _glyph_alpha(img_name, px):
    """PIL 兜底按钮 alpha 蒙版：close=✕ / open=□"""
    from PIL import Image, ImageDraw
    a = Image.new('L', (px, px), 0)
    d = ImageDraw.Draw(a)
    m = max(2, px // 5)
    if 'close' in img_name:
        x0, y0, x1, y1 = px * 0.28, px * 0.28, px * 0.72, px * 0.72
        d.line([(x0, y0), (x1, y1)], fill=255, width=m)
        d.line([(x0, y1), (x1, y0)], fill=255, width=m)
    else:
        x0, y0 = px * 0.26, px * 0.26
        d.rounded_rectangle([x0, y0, px - x0, px - y0],
                            radius=max(1, px // 8), outline=255, width=m)
    return a


def _icon_bgra(img_name, px, color=(255, 255, 255, 246)):
    """alpha 蒙版 → 预乘 BGRA（只取 alpha，填充指定色）"""
    from PIL import Image
    import numpy as np
    path = os.path.join(IMG_DIR, img_name)
    if os.path.exists(path):
        a = Image.open(path).convert('RGBA').split()[3].resize((px, px), Image.LANCZOS)
    else:
        a = _glyph_alpha(img_name, px)
    arr = np.asarray(a, dtype=np.float32) / 255.0
    k = arr * (color[3] / 255.0)
    bgra = np.zeros((px, px, 4), np.uint8)
    bgra[..., 0] = np.round(color[2] * k)
    bgra[..., 1] = np.round(color[1] * k)
    bgra[..., 2] = np.round(color[0] * k)
    bgra[..., 3] = np.round(arr * color[3])
    return bgra


class ButtonWindow(SC.LayeredWindow):
    """一个独立分层按钮窗（原生 ModernPipPresentationO 按钮等价物）"""

    _seq = 0

    def __init__(self, owner_hwnd, name, img_name, on_click):
        self.owner = owner_hwnd
        self.on_click = on_click
        ButtonWindow._seq += 1
        cls = 'PipReplicaBtn_%s_%d' % (name, ButtonWindow._seq)
        super(ButtonWindow, self).__init__(cls, size=BTN_PX)
        GWL_EXSTYLE = -20
        user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
        user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
        ex = user32.GetWindowLongPtrW(self.hwnd, GWL_EXSTYLE)
        user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_void_p]
        user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
        # 剥掉 WS_EX_TRANSPARENT：按钮必须可命中（否则点击穿透）
        user32.SetWindowLongPtrW(self.hwnd, GWL_EXSTYLE, ex & ~0x00000020)
        # 设 owner（ownered 窗天然在 owner 之上）
        user32.SetWindowLongPtrW(self.hwnd, -8, owner_hwnd)

    def _proc(self, h, m, w, l):
        if m == 0x0202:                      # WM_LBUTTONUP
            try:
                self.on_click()
            except Exception:
                pass
            return 0
        return user32.DefWindowProcW(h, m, ctypes.c_size_t(w), ctypes.c_ssize_t(l))

    def place(self, left, top, img_name, color=(255, 255, 255, 246)):
        self.submit(_icon_bgra(img_name, BTN_PX, color),
                    left + BTN_PX // 2, top + BTN_PX // 2)
        user32.ShowWindow(self.hwnd, 4)
        user32.SetWindowPos(self.hwnd, 0, 0, 0, 0, 0, 0x0013)   # TOP|NOSIZE|NOMOVE|NOACTIVATE


class ChromeButtons(object):
    def __init__(self, owner_hwnd, on_close, on_open):
        self.owner = owner_hwnd
        self.items = []
        for bid, ox, oy, img in BTN_SPEC_FIXED:
            cb = on_close if bid == 'close' else on_open
            w = ButtonWindow(owner_hwnd, bid, img, cb)
            self.items.append((bid, ox, oy, img, w))

    def layout(self, win_w):
        pt = wintypes.POINT(0, 0)
        user32.ClientToScreen(self.owner, ctypes.byref(pt))
        for bid, ox, oy, img, w in self.items:
            left = pt.x + win_w - BTN_PX + ox
            top = pt.y + oy
            w.place(left, top, img, ICON_LIGHT)

    def destroy(self):
        for _, _, _, _, w in self.items:
            try:
                w.destroy()
            except Exception:
                pass


# ───────────────────────────── 主宿主 ─────────────────────────────
class VdReplica(L.LiveShell):
    """宿主应用 PiP 1:1 宿主：fixed 悬浮小窗 / aspect_fit 窗口 / desktop 控制台"""

    CLS = 'the host applicationPipReplica'

    def __init__(self, size=None, snap_path=None, agent_demo=False, password='',
                 chrome='aspect', hold=False, exec_app=None):
        self.exec_app = exec_app
        self.chrome_mode = chrome
        if chrome == 'desktop':
            self.win_w, self.win_h = DESKTOP_W, DESKTOP_H
        elif chrome == 'fixed':
            self.win_w, self.win_h = FIXED_W, FIXED_H
        else:
            self.win_w, self.win_h = size or (L.W, L.H)
        self._aspect_size = (self.win_w, self.win_h) if chrome == 'aspect' \
            else (size or (L.W, L.H))
        self.snap_path = snap_path
        self.agent_demo = agent_demo
        self.hold = hold
        self.buttons = None
        self.painter = None
        self.popup_list = []
        self._view = (DESKTOP_PANE if chrome == 'desktop'
                      else surface_rect(self.win_w, self.win_h))
        self._last_rect = None                 # 上次下发的 view 几何（去重用）
        self._win_state = 'normal'          # normal / max / min
        self._normal_rect = None
        self._topmost = False
        self._dwm_shape = None
        self._ui_tid = None
        self._debounce_pending = False
        self._in_sizemove = False
        self._rdp_hidden = False
        self._stop = False
        self._sdk_lock = threading.Lock()
        self.cmds = queue.Queue()           # agent 输入命令（任意线程 → worker 串行执行）
        self._jobs = queue.Queue()          # 内部 SDK 任务（几何/可见性）
        self.session_ready = threading.Event()
        self._defer_window = True            # 窗口延迟到 run() 的线程创建：创建线程必须=泵线程
        super(VdReplica, self).__init__(password=password, max_frames=0, verbose=True)
        # 剪贴板 / 建进程 C ABI（char* UTF-8，见 _clip_abi_test3 与 pip_sdk 日志实测）
        lib = self.lib
        lib.PipSdk_SetClipboardText.argtypes = [ctypes.c_char_p]
        lib.PipSdk_GetClipboardText.argtypes = [ctypes.POINTER(ctypes.c_void_p)]
        lib.PipSdk_FreeMemory.argtypes = [ctypes.c_void_p]
        lib.PipSdk_CreateProcess.argtypes = [ctypes.c_char_p, ctypes.c_char_p,
                                             ctypes.c_void_p, ctypes.c_ubyte,
                                             ctypes.c_ubyte,
                                             ctypes.POINTER(ctypes.c_uint)]
        # 动态分辨率 ABI（2026-12-10 反汇编 + SDK 自身日志实锤）：
        #   SetShadowSessionDisplaySettings(x, y, width, height,
        #                                   display_width, display_height)
        lib.PipSdk_SetShadowSessionDisplaySettings.restype = ctypes.c_ubyte
        lib.PipSdk_SetShadowSessionDisplaySettings.argtypes = [ctypes.c_int] * 6

    # ---------------- 窗口 ----------------
    def _initial_pos(self):
        wa = self._work_area()
        if self.chrome_mode == 'fixed':
            return (wa.right - self.win_w - BOTTOM_RIGHT_OFF,
                    wa.bottom - self.win_h - BOTTOM_RIGHT_OFF)
        return (wa.left + (wa.right - wa.left - self.win_w) // 2,
                wa.top + (wa.bottom - wa.top - self.win_h) // 2)

    def _make_window(self):
        """LiveShell.__init__ 会在构造线程调本函数。若启用延迟（默认），
        只绑定 user32/kernel32，真正的窗口创建延迟到 run() 的泵线程——
        否则「A 线程建窗 + B 线程泵消息」会让宿主窗口线程永不泵消息，
        pip_main 跨进程在它下面建 RDP 子窗时同步等待卡死 → ret=3（已实测）。"""
        self.u = ctypes.windll.user32
        self.k32 = ctypes.windll.kernel32
        if getattr(self, '_defer_window', False):
            return
        self._make_window_real()

    def _make_window_real(self):
        u = self.u
        k32 = self.k32
        WC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT,
                                ctypes.c_size_t, ctypes.c_ssize_t)
        self._wp = WC(self._wndproc)

        class WNDCLASS(ctypes.Structure):
            _fields_ = [('style', wintypes.UINT), ('lpfnWndProc', ctypes.c_void_p),
                        ('cbClsExtra', ctypes.c_int), ('cbWndExtra', ctypes.c_int),
                        ('hInstance', wintypes.HINSTANCE), ('hIcon', wintypes.HANDLE),
                        ('hCursor', wintypes.HANDLE), ('hbrBackground', wintypes.HANDLE),
                        ('lpszMenuName', wintypes.LPCWSTR),
                        ('lpszClassName', wintypes.LPCWSTR)]
        hinst = k32.GetModuleHandleW(None)
        wc = WNDCLASS(0, ctypes.cast(self._wp, ctypes.c_void_p), 0, 0, hinst,
                      None, None, rgb_color(*BG), None, self.CLS)
        # 不设 RegisterClassW 的 argtypes（与其他模块共享函数对象，已踩坑）
        u.RegisterClassW(ctypes.byref(wc))

        u.CreateWindowExW.restype = wintypes.HWND
        u.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR,
                                      wintypes.DWORD, ctypes.c_int, ctypes.c_int,
                                      ctypes.c_int, ctypes.c_int, wintypes.HWND,
                                      wintypes.HMENU, wintypes.HINSTANCE, ctypes.c_void_p]
        # 无边框：POPUP|VISIBLE；aspect/desktop 加 THICKFRAME 供边缘缩放（fixed 不加）
        style = 0x80000000 | 0x10000000
        if self.chrome_mode != 'fixed':
            style |= 0x00040000
        ex = 0x00040000 | 0x02000000          # APPWINDOW | COMPOSITED（DWM 双缓冲）
        x, y = self._initial_pos()
        self.hwnd = u.CreateWindowExW(ex, self.CLS, '隔离虚拟桌面',
                                      style, x, y, self.win_w, self.win_h,
                                      None, None, hinst, None)
        if not self.hwnd:
            raise ctypes.WinError(ctypes.get_last_error())
        self._ui_tid = k32.GetCurrentThreadId()
        self._apply_round_region(force=True)
        if self.chrome_mode == 'desktop':
            try:
                self.painter = LayoutPainter(self.win_w, self.win_h,
                                             self._desktop_background())
            except Exception as e:
                print('!! desktop 版面绘制失败:', e, flush=True)
        u.ShowWindow(self.hwnd, 5)
        u.UpdateWindow(self.hwnd)
        u.SetTimer(self.hwnd, TIMER_ESC, 200, None)
        self._layout()
        if self.chrome_mode == 'fixed':
            self._create_buttons()
            self.buttons.layout(self.win_w)
        self._save_normal_rect()

    def _apply_round_region(self, force=False):
        """DWM 原生抗锯齿圆角（aspect/fixed 走 DWM 圆角；desktop 用系统默认圆角）。"""
        if not self.hwnd:
            return
        if not force and self._dwm_shape == self.chrome_mode:
            return
        self._dwm_shape = self.chrome_mode
        WB.disable_region_round(self.hwnd)
        if self.chrome_mode == 'desktop':
            WB.modern(self.hwnd, dark=True, corner=WB.DWMWCP_ROUND,
                      border='#2E3036', caption='#657E9B', text='#E6E6EA')
        else:
            WB.modern(self.hwnd, dark=True, corner=WB.DWMWCP_ROUND,
                      border='#202024', caption='#0C0C0C', text='#E6E6EA')

    def _work_area(self):
        rc = wintypes.RECT()
        ctypes.windll.user32.SystemParametersInfoW(48, 0, ctypes.byref(rc), 0)
        return rc

    # ---------------- 版面 ----------------
    @property
    def view(self):
        return self._view

    def _desktop_background(self):
        """desktop 档背景：真实宿主应用窗口整图 807x614（逐像素 1:1）。
        缺真实截图时退回 pip_desktop_clone 合成版（792x606 客户区 + 暗框）。"""
        from PIL import Image
        if os.path.exists(DESKTOP_CAPTURE):
            img = Image.open(DESKTOP_CAPTURE).convert('RGB')
            if img.size != (self.win_w, self.win_h):
                img = img.resize((self.win_w, self.win_h), Image.LANCZOS)
            return img
        host = DC.render_host(DC.HOST_W, DC.HOST_H)
        client = DC.render(DC.CLIENT_W, DC.CLIENT_H, host_img=host)
        im = Image.new('RGB', (self.win_w, self.win_h), (12, 12, 12))
        im.paste(client, (7, 0))           # 真窗客户区在窗口坐标 (7,0)
        return im

    def _layout(self):
        if self.chrome_mode == 'desktop':
            self._view = DESKTOP_PANE
            return
        self._view = surface_rect(self.win_w, self.win_h)

    # ---------------- 绘制 ----------------
    def _paint(self, h):
        u = self.u
        ps = PAINTSTRUCT()
        u.BeginPaint(h, ctypes.byref(ps))
        rc = wintypes.RECT()
        u.GetClientRect(h, ctypes.byref(rc))
        w, hgt = max(1, rc.right), max(1, rc.bottom)
        br = rgb_color(*BG)
        _fill(ps.hdc, 0, 0, w, hgt, br)
        gdi32.DeleteObject(br)
        if self.chrome_mode == 'desktop' and self.painter:
            self.painter.paint(ps.hdc)
        else:
            vx, vy, vw, vh = self._view
            sb = rgb_color(*SURF_BG)
            _fill_round(ps.hdc, vx, vy, vx + vw, vy + vh, 8, sb)
            gdi32.DeleteObject(sb)
        u.EndPaint(h, ctypes.byref(ps))

    # ---------------- 几何防抖 / RDP 视窗同步 ----------------
    def _schedule_rect(self):
        self._debounce_pending = True
        self.u.SetTimer(self.hwnd, TIMER_DEBOUNCE, 120, None)   # 连续变化只保留末次

    def _flush_rect(self, show=True):
        if self._debounce_pending:
            self._debounce_pending = False
            self.u.KillTimer(self.hwnd, TIMER_DEBOUNCE)
        x, y, w, h = self._view
        self._jobs.put(('rect', x, y, w, h, bool(show)))

    def _hide_rdp_once(self):
        if not self._rdp_hidden:
            self._rdp_hidden = True
            self._jobs.put(('visible', 0))

    # ---------------- 按钮 ----------------
    def _create_buttons(self):
        self._destroy_buttons()
        self.buttons = ChromeButtons(self.hwnd,
                                     on_close=self._on_close_btn,
                                     on_open=self._on_open_btn)

    def _destroy_buttons(self):
        if self.buttons:
            self.buttons.destroy()
            self.buttons = None

    def _layout_buttons(self):
        if self.buttons:
            try:
                self.buttons.layout(self.win_w)
            except Exception:
                pass

    def _on_close_btn(self):
        self.u.PostMessageW(self.hwnd, WM['CLOSE'], 0, 0)

    def _on_open_btn(self):
        self.u.PostMessageW(self.hwnd, WM_APP_SWITCH, 0, 0)

    # 兼容 host-app_control.stop()
    def _on_close_btn_compat(self):
        self._on_close_btn()

    # ---------------- 窗口状态机 ----------------
    def _save_normal_rect(self):
        rc = wintypes.RECT()
        user32.GetWindowRect(self.hwnd, ctypes.byref(rc))
        self._normal_rect = (rc.left, rc.top, rc.right - rc.left, rc.bottom - rc.top)

    def maximize(self):
        if self._win_state == 'max':
            return
        if self._win_state == 'normal':
            self._save_normal_rect()
        self._win_state = 'max'
        self.u.ShowWindow(self.hwnd, 3)

    def minimize(self):
        self._win_state = 'min'
        self.u.ShowWindow(self.hwnd, 6)

    def restore(self):
        self._win_state = 'normal'
        self.u.ShowWindow(self.hwnd, 9)
        if self._normal_rect:
            x, y, w, h = self._normal_rect
            self.u.SetWindowPos(self.hwnd, 0, x, y, w, h, 0x0004 | 0x0010)

    def toggle_max(self):
        if self._win_state == 'max':
            self.restore()
        else:
            self.maximize()

    def set_topmost(self, on=None):
        self._topmost = (not self._topmost) if on is None else bool(on)
        flag = -1 if self._topmost else -2
        user32.SetWindowPos(self.hwnd, flag, 0, 0, 0, 0, 0x0001 | 0x0002)

    # ---------------- 形态切换（UI 线程内执行）----------------
    def switch_chrome(self, mode):
        """fixed ↔ aspect。外部线程调用会自动投递到 UI 线程消息循环。"""
        if mode not in ('fixed', 'aspect'):
            return
        if threading.get_ident() != self._ui_tid:
            self.u.PostMessageW(self.hwnd, WM_APP_SWITCH, 0,
                                {'fixed': 1, 'aspect': 2}[mode])
            return
        if mode == self.chrome_mode:
            return
        self._hide_rdp_once()
        self._destroy_buttons()
        self.chrome_mode = mode
        self._dwm_shape = None
        wa = self._work_area()
        if mode == 'fixed':
            self.win_w, self.win_h = FIXED_W, FIXED_H
            x = wa.right - FIXED_W - BOTTOM_RIGHT_OFF
            y = wa.bottom - FIXED_H - BOTTOM_RIGHT_OFF
        else:
            w, h = self._aspect_size
            w = max(MIN_W, int(w))
            h = max(MIN_H, int(h))
            self.win_w, self.win_h = w, h
            x = wa.left + (wa.right - wa.left - w) // 2
            y = wa.top + (wa.bottom - wa.top - h) // 2
        self._set_resizable(mode != 'fixed')
        self._layout()
        self.u.SetWindowPos(self.hwnd, 0, x, y, self.win_w, self.win_h,
                            0x0004 | 0x0010)          # NOZORDER|NOACTIVATE
        self._apply_round_region(force=True)
        self.u.InvalidateRect(self.hwnd, None, True)
        if mode == 'fixed':
            self._create_buttons()
            self.buttons.layout(self.win_w)
        self._save_normal_rect()
        self._flush_rect(show=True)
        self._rdp_hidden = False

    def _set_resizable(self, on):
        GWL_STYLE = -16
        WS_THICKFRAME = 0x00040000
        user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
        user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_void_p]
        user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
        st = user32.GetWindowLongPtrW(self.hwnd, GWL_STYLE)
        st = (st | WS_THICKFRAME) if on else (st & ~WS_THICKFRAME)
        user32.SetWindowLongPtrW(self.hwnd, GWL_STYLE, st)

    def _snap_edges(self):
        if self.chrome_mode != 'fixed':
            return
        wa = self._work_area()
        rc = wintypes.RECT()
        user32.GetWindowRect(self.hwnd, ctypes.byref(rc))
        y = None
        if abs(rc.top - (wa.top + SNAP_INSET)) <= SNAP_THRESHOLD:
            y = wa.top + SNAP_INSET
        elif abs(rc.bottom - (wa.bottom - SNAP_INSET)) <= SNAP_THRESHOLD:
            y = wa.bottom - SNAP_INSET - (rc.bottom - rc.top)
        if y is not None:
            user32.SetWindowPos(self.hwnd, 0, rc.left, y, 0, 0, 0x0001 | 0x0004)

    # ---------------- 消息处理 ----------------
    def _wndproc(self, h, m, w, l):
        u = self.u
        try:
            if m == WM['NCCALCSIZE']:
                if w:
                    return 0               # wParam=1：客户区 = 整窗
                # wParam=0（创建时）：lParam=RECT*，改写成全窗矩形，否则客户区
                # 被系统边框吃掉一圈（实测 736x414 → 716x394，边框 10px@150%DPI）
                rc = wintypes.RECT()
                u.GetWindowRect(h, ctypes.byref(rc))
                ctypes.memmove(l, ctypes.byref(rc), ctypes.sizeof(rc))
                return 0
            if m == WM['NCHITTEST']:
                px = ctypes.c_short(l & 0xFFFF).value
                py = ctypes.c_short((l >> 16) & 0xFFFF).value
                pt = wintypes.POINT(px, py)
                u.ScreenToClient(h, ctypes.byref(pt))
                x, y = pt.x, pt.y
                rc = wintypes.RECT()
                u.GetClientRect(h, ctypes.byref(rc))
                cw, ch = rc.right, rc.bottom
                if self.chrome_mode == 'desktop':
                    if y < DESKTOP_TITLE_H:
                        for _n, (bx, _by, bw, _bh) in DESKTOP_BTN.items():
                            if bx <= x < bx + bw:
                                return HT['CLIENT']   # 按钮区自行处理
                        return HT['CAPTION']
                    return HT['CLIENT']
                if self.chrome_mode == 'aspect':
                    if x < EDGE_HIT and y < EDGE_HIT + PAD:
                        return HT['TOPLEFT']
                    if x >= cw - EDGE_HIT and y < EDGE_HIT + PAD:
                        return HT['TOPRIGHT']
                    if x < EDGE_HIT and y >= ch - EDGE_HIT:
                        return HT['BOTTOMLEFT']
                    if x >= cw - EDGE_HIT and y >= ch - EDGE_HIT:
                        return HT['BOTTOMRIGHT']
                    if x < EDGE_HIT:
                        return HT['LEFT']
                    if x >= cw - EDGE_HIT:
                        return HT['RIGHT']
                    if y < EDGE_HIT:
                        return HT['TOP']
                    if y >= ch - EDGE_HIT:
                        return HT['BOTTOM']
                vx, vy, vw, vh = self._view
                inside = (vx <= x < vx + vw) and (vy <= y < vy + vh)
                return HT['CLIENT'] if inside else HT['CAPTION']
            if m == WM['NCLBUTTONDBLCLK']:
                if self.chrome_mode in ('fixed', 'aspect'):
                    self._on_open_btn()        # 双击边框：fixed↔aspect
                return 0
            if m == WM['SIZE']:
                nw, nh = (l & 0xFFFF), ((l >> 16) & 0xFFFF)
                if nw < 1 or nh < 1:
                    return 0
                self.win_w, self.win_h = nw, nh
                if self.chrome_mode == 'aspect' and self._win_state == 'normal':
                    self._aspect_size = (nw, nh)
                self._layout()
                self._layout_buttons()
                u.InvalidateRect(h, None, True)
                if self._in_sizemove:
                    self._hide_rdp_once()      # 缩放期间不出画面，避免旧尺寸互踩
                else:
                    self._schedule_rect()
                return 0
            if m == WM['ENTERSIZEMOVE']:
                self._in_sizemove = True
                return 0
            if m == WM['EXITSIZEMOVE']:
                self._in_sizemove = False
                self._snap_edges()
                self._layout_buttons()
                self._flush_rect(show=True)
                self._rdp_hidden = False
                return 0
            if m == WM['MOVE']:
                self._layout_buttons()
                if not self._in_sizemove:
                    self._schedule_rect()      # 拖动中让 RDP 跟随（防抖）
                return 0
            if m == WM['TIMER'] and w == TIMER_DEBOUNCE:
                u.KillTimer(h, TIMER_DEBOUNCE)
                self._debounce_pending = False
                self._flush_rect(show=True)
                self._rdp_hidden = False
                return 0
            if m == WM['TIMER'] and w == TIMER_ESC:
                if ctypes.windll.user32.GetAsyncKeyState(0x1B) & 0x8000:
                    self._request_close()
                return 0
            if m == WM['GETMINMAXINFO']:
                mmi = ctypes.cast(l, ctypes.POINTER(MINMAXINFO)).contents
                if self.chrome_mode in ('fixed', 'desktop'):
                    mmi.ptMinTrackSize.x = mmi.ptMaxTrackSize.x = self.win_w
                    mmi.ptMinTrackSize.y = mmi.ptMaxTrackSize.y = self.win_h
                else:
                    mmi.ptMinTrackSize.x, mmi.ptMinTrackSize.y = MIN_W, MIN_H
                    wa = self._work_area()
                    mmi.ptMaxPosition.x = wa.left
                    mmi.ptMaxPosition.y = wa.top
                    mmi.ptMaxSize.x = wa.right - wa.left
                    mmi.ptMaxSize.y = wa.bottom - wa.top
                return 0
            if m == 0x0202 and self.chrome_mode == 'desktop':      # WM_LBUTTONUP
                # 按钮走 HTCLIENT → lParam 已是客户区坐标，不再 ScreenToClient
                px = ctypes.c_short(l & 0xFFFF).value
                py = ctypes.c_short((l >> 16) & 0xFFFF).value
                for _n, (bx, by, bw, bh) in DESKTOP_BTN.items():
                    if bx <= px < bx + bw and by <= py < by + bh:
                        if _n == 'close':
                            self._request_close()
                        elif _n == 'min':
                            self.minimize()
                        # max：desktop 档尺寸锁定（真实最大化版面未逆向），保持无操作
                        return 0
            if m == WM['PAINT']:
                self._paint(h)
                return 0
            if m == WM['ERASEBKGND']:
                return 1
            if m == WM_APP_SWITCH:
                target = 'fixed' if self.chrome_mode == 'aspect' else 'aspect'
                self.switch_chrome(target)
                return 0
            if m == WM_APP_STATE:
                self._layout()
                self._flush_rect(show=True)
                u.InvalidateRect(h, None, True)
                return 0
            if m == WM['CLOSE']:
                self._request_close()
                return 0
            if m == WM['SYSCOMMAND']:
                cmd = w & 0xFFF0
                if cmd == 0xF030:              # SC_MAXIMIZE
                    self._win_state = 'max'
                elif cmd == 0xF020:            # SC_MINIMIZE
                    self._win_state = 'min'
                elif cmd == 0xF120:            # SC_RESTORE
                    self._win_state = 'normal'
                return u.DefWindowProcW(h, m, ctypes.c_size_t(w), ctypes.c_size_t(l))
            if m == WM['DESTROY']:
                u.KillTimer(h, TIMER_ESC)
                u.PostQuitMessage(0)
                return 0
            return u.DefWindowProcW(h, m, ctypes.c_size_t(w), ctypes.c_size_t(l))
        except Exception:
            return u.DefWindowProcW(h, m, ctypes.c_size_t(w), ctypes.c_size_t(l))

    def _request_close(self):
        self._stop = True
        self.u.PostMessageW(self.hwnd, self.WM_QUIT, 0, 0)

    # ---------------- SDK（工作线程串行）----------------
    def _on_event(self, name, data, extra):
        n = (name or b'').decode('utf-8', 'replace')
        self.events.append(n)
        print('  [EVENT]', n, flush=True)
        if 'LoginCompleted' in n:
            self.login_ok = True
        if 'PasswordRequest' in n:
            self._ready.set()

    def _run_job(self, job):
        lib = self.lib
        kind = job[0]
        if kind == 'rect':
            _, x, y, w, h, show = job
            if self._last_rect == (x, y, w, h):       # 去重：同几何不重复下发
                return
            self._last_rect = (x, y, w, h)
            with self._sdk_lock:
                if self.chrome_mode == 'desktop':
                    # 动态分辨率（2026-12-10 实测语义）：
                    #   DisplaySettings(x,y,w,h,dw,dh) → 会话分辨率=dw×dh，
                    #   RDP 容器(AtlAxWin140) 定位到 (x,y) 但尺寸归 0×0，
                    #   由宿主 SetWindowPos 摆到 pane rect，mstscax 等比缩放。
                    # pane 318×118 是 2.7:1，须按 pane 纵横比设分辨率否则压扁。
                    s = DESKTOP_DISP_SCALE
                    lib.PipSdk_SetShadowSessionDisplaySettings(
                        int(x), int(y), int(w), int(h),
                        int(w * s), int(h * s))
                    self._place_rdp_child(int(x), int(y), int(w), int(h))
                else:
                    lib.PipSdk_SetShadowSessionRect(int(x), int(y), int(w), int(h))
                if show:
                    lib.PipSdk_SetShadowSessionVisible(1)
            self._round_popups()
        elif kind == 'visible':
            with self._sdk_lock:
                lib.PipSdk_SetShadowSessionVisible(int(job[1]))

    def _place_rdp_child(self, x, y, w, h):
        """desktop 档：把 pip_main 的 RDP 容器（本窗直接子窗 AtlAxWin140）
        摆到 pane 矩形。DisplaySettings 后该容器为 0×0，必须由宿主定位；
        嵌套子窗随父链等比缩放，不能单独挪（P6 实测挪嵌套=白屏）。"""
        GA_PARENT = 1
        targets = []

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def cb(h, _):
            if user32.GetAncestor(h, GA_PARENT) == self.hwnd:
                buf = ctypes.create_unicode_buffer(256)
                user32.GetClassNameW(h, buf, 256)
                if 'atlax' in buf.value.lower():
                    targets.append(h)
            return True
        try:
            user32.EnumChildWindows(self.hwnd, cb, 0)
        except Exception:
            pass
        for hw in targets:
            user32.SetWindowPos(hw, 0, int(x), int(y), int(w), int(h),
                                0x0004)                     # NOZORDER

    def _round_popups(self):
        """RDP 容器（pip_main 的 AtlAxWin140，实测是本宿主的 WS_CHILD）上 8px 圆角
        region，对齐 CSS pipSurface 的 border-radius:8px。
        只裁容器窗本身，不动它内部的 ActiveX 子窗（子窗加 region 会黑屏，已踩）。"""
        try:
            wins = self._find_popup()
            if wins:
                self.popup_list = wins
            vw, vh = self._view[2], self._view[3]
            for hw, cls in (wins or []):
                lc = cls.lower()
                if 'atlax' in lc:
                    rc = wintypes.RECT()
                    user32.GetClientRect(hw, ctypes.byref(rc))
                    cw, chh = max(1, rc.right), max(1, rc.bottom)
                    hr = gdi32.CreateRoundRectRgn(0, 0, cw + 1, chh + 1, 16, 16)
                    if hr:
                        user32.SetWindowRgn(hw, hr, True)
                elif 'pip' in lc:
                    WB.disable_region_round(hw)
                    WB.modern(hw, dark=True, corner=WB.DWMWCP_ROUND,
                              border='#151518', caption='#0C0C0C', text='#E6E6EA')
        except Exception:
            pass

    def _find_popup(self):
        found = []

        def _cls(h):
            buf = ctypes.create_unicode_buffer(256)
            user32.GetClassNameW(h, buf, 256)
            return buf.value

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def cb_child(hwnd, _):
            found.append((hwnd, _cls(hwnd)))
            return True

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def cb_top(hwnd, _):
            if user32.GetWindow(hwnd, 4) == self.hwnd:
                found.append((hwnd, _cls(hwnd)))
            return True
        try:
            user32.EnumChildWindows(self.hwnd, cb_child, 0)
        except Exception:
            pass
        user32.EnumWindows(cb_top, 0)
        return found

    def _worker(self):
        if not self._init_sdk():
            self._request_close()
            return
        lib = self.lib
        x, y, w, h = self._view
        print('>>> CreateShadowSession view=(%d,%d,%d,%d) display=%dx%d' %
              (x, y, w, h, L.DW, L.DH), flush=True)
        with self._sdk_lock:
            rc = lib.PipSdk_CreateShadowSession(
                self.hwnd, x, y, w, h, L.DW, L.DH, 1,
                self.password.encode() if self.password else None,
                0 if self.password else 1)
        print('    ret =', rc, flush=True)
        t0 = time.time()
        while time.time() - t0 < 90 and not self.login_ok and not self._stop:
            time.sleep(0.3)
        if not self.login_ok:
            print('!! 90s 未登录，退出', flush=True)
            with self._sdk_lock:
                lib.PipSdk_DestroyShadowSession()
                lib.PipSdk_Uninitialize()
            self._request_close()
            return
        time.sleep(1.2)
        t1 = time.time()
        while time.time() - t1 < 30 and not self._stop:
            if any('HelperConnected' in e for e in self.events):
                break
            time.sleep(0.2)
        try:
            with self._sdk_lock:
                lib.PipSdk_SetVirtualCursorPath(L.CURSOR.encode())
        except Exception:
            pass
        # 登录后一次性落地几何 + 显示
        self._run_job(('rect',) + tuple(self._view) + (True,))
        if self.exec_app:
            self.cmds.put(('exec', self.exec_app))
        self.popup_list = self._find_popup()
        self._round_popups()
        self.session_ready.set()
        print('*** 已进入隔离桌面 popup=%s view=%s ***' %
              (self.popup_list, self._view), flush=True)
        self.u.PostMessageW(self.hwnd, WM_APP_STATE, 0, 0)

        # 串行执行：agent 输入 + 几何任务
        while not self._stop:
            did = False
            while True:
                try:
                    cmd = self.cmds.get_nowait()
                except queue.Empty:
                    break
                try:
                    self._exec_cmd(cmd)
                except Exception as e:
                    print('!! cmd %s: %s' % (cmd, e), flush=True)
                did = True
            try:
                job = self._jobs.get(timeout=0.02 if did else 0.05)
            except queue.Empty:
                job = None
            if job:
                try:
                    self._run_job(job)
                except Exception as e:
                    print('!! job %s: %s' % (job, e), flush=True)

        print('>>> DestroyShadowSession', flush=True)
        with self._sdk_lock:
            try:
                lib.PipSdk_DestroyShadowSession()
                lib.PipSdk_Uninitialize()
            except Exception:
                pass
        self.u.PostMessageW(self.hwnd, self.WM_QUIT, 0, 0)

    # ---------------- agent 输入 ----------------
    def _norm_xy(self, x, y):
        return (float(x) / L.DW, float(y) / L.DH)

    def _exec_cmd(self, cmd):
        lib, kind = self.lib, cmd[0]
        if kind == 'move' or kind == 'move_anim':
            _, x, y = cmd
            nx, ny = self._norm_xy(x, y)
            with self._sdk_lock:
                lib.PipSdk_SendMouseMoveEvent(nx, ny)
        elif kind == 'click':
            _, btn, x, y = cmd
            nx, ny = self._norm_xy(x, y)
            with self._sdk_lock:
                lib.PipSdk_SendMouseClickEvent(btn, 0, 2, nx, ny)
        elif kind == 'dblclick':
            _, btn, x, y = cmd
            nx, ny = self._norm_xy(x, y)
            with self._sdk_lock:
                for _ in range(2):
                    lib.PipSdk_SendMouseClickEvent(btn, 0, 2, nx, ny)
                    time.sleep(0.08)
        elif kind == 'key':
            _, vk, down = cmd
            with self._sdk_lock:
                lib.PipSdk_SendKeyboardEvent(vk, 1 if down else 0)
        elif kind == 'text':
            _, s = cmd
            with self._sdk_lock:
                lib.PipSdk_SendText(s.encode('utf-8'))
        elif kind == 'wheel':
            _, x, y, delta = cmd
            nx, ny = self._norm_xy(x, y)
            with self._sdk_lock:
                lib.PipSdk_SendMouseWheelEvent(0, 0, delta, nx, ny)
        elif kind == 'exec':
            _, path = cmd
            pid = ctypes.c_uint(0)
            name = os.path.basename(path)
            with self._sdk_lock:
                rc = lib.PipSdk_CreateProcess(path.encode('utf-8'),
                                              name.encode('utf-8'),
                                              None, 0, 1, ctypes.byref(pid))
            print('*** exec %s rc=%s pid=%s' % (path, rc, pid.value), flush=True)

    # ---------------- 快照 / 剪贴板 ----------------
    def snapshot(self):
        return self._grab()

    def _grab(self):
        with self._sdk_lock:
            buf = ctypes.c_void_p()
            sz = ctypes.c_size_t()
            p = self.lib.PipSdk_TakeSnapshot(ctypes.byref(buf), ctypes.byref(sz), 0)
            ptr = buf.value or p
            if not ptr or not sz.value:
                return None
            data = ctypes.string_at(ptr, sz.value)
            self.lib.PipSdk_FreeMemory(buf if buf.value else p)
            return data

    def clipboard_set(self, text):
        # ABI 实测（_clip_abi_test3）：SetClipboardText 是 char* UTF-8，不是 wchar。
        # 传 wchar 会存成乱码（原实现）。GetClipboardText 同样返回 UTF-8 char 缓冲。
        with self._sdk_lock:
            return self.lib.PipSdk_SetClipboardText(text.encode('utf-8'))

    def clipboard_get(self):
        out = ctypes.c_void_p()
        with self._sdk_lock:
            self.lib.PipSdk_GetClipboardText(ctypes.byref(out))
        if not out.value:
            return None
        try:
            return ctypes.string_at(out.value).decode('utf-8', 'replace')
        finally:
            self.lib.PipSdk_FreeMemory(out.value)

    # ---------------- agent 演示 ----------------
    def _agent_demo(self):
        time.sleep(2.5)
        print('*** agent demo：移动→点击→Win 键→打字→Esc ***', flush=True)
        self.cmds.put(('move_anim', 960.0, 500.0))
        time.sleep(1.2)
        self.cmds.put(('move_anim', 300.0, 300.0))
        time.sleep(1.2)
        self.cmds.put(('click', 0, 300.0, 300.0))
        time.sleep(1.6)
        self.cmds.put(('key', 0x5B, True))
        time.sleep(0.08)
        self.cmds.put(('key', 0x5B, False))
        time.sleep(1.5)
        self.cmds.put(('text', '你好，这是复刻件'))
        time.sleep(2.5)
        self.cmds.put(('key', 0x1B, True))
        time.sleep(0.08)
        self.cmds.put(('key', 0x1B, False))
        time.sleep(1.0)
        print('*** demo 完成 ***', flush=True)
        if not self.hold:
            self._request_close()

    # ---------------- 消息泵 ----------------
    def run(self):
        # 窗口在本线程（泵线程）创建：保证创建线程 = 消息泵线程
        if not getattr(self, 'hwnd', None):
            self._defer_window = False
            self._make_window_real()
        self._thread = threading.Thread(target=self._worker, daemon=True, name='VD-SDK')
        self._thread.start()
        if self.agent_demo:
            threading.Thread(target=self._agent_demo, daemon=True).start()
        if self.snap_path:
            def _autosnap():
                if self.session_ready.wait(120):
                    time.sleep(2.0)
                    try:
                        data = None
                        for _ in range(15):          # RDP 画面首帧可能晚到
                            data = self._grab()
                            if data:
                                break
                            time.sleep(1.0)
                        if data:
                            with open(self.snap_path, 'wb') as f:
                                f.write(data)
                            print('*** 快照 ->', self.snap_path, len(data), flush=True)
                        else:
                            print('!! 快照失败：TakeSnapshot 无数据', flush=True)
                    except Exception as e:
                        print('!! autosnap: %s' % e, flush=True)
                    self._request_close()
            threading.Thread(target=_autosnap, daemon=True).start()

        u = self.u
        u.GetMessageW.restype = ctypes.c_int
        u.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND,
                                  wintypes.UINT, wintypes.UINT]
        u.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
        u.DispatchMessageW.restype = ctypes.c_ssize_t
        u.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
        msg = wintypes.MSG()
        while u.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            u.TranslateMessage(ctypes.byref(msg))
            u.DispatchMessageW(ctypes.byref(msg))
        # 收口：停 SDK 工作线程 → 清按钮
        self._stop = True
        self.cmds.put(('__quit__',))
        self._thread.join(timeout=25)
        try:
            self._destroy_buttons()
            if self.painter:
                self.painter.destroy()
        except Exception:
            pass
        print('>>> 退出完成', flush=True)
        return 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--size', nargs=2, type=int, metavar=('W', 'H'))
    ap.add_argument('--chrome', choices=('aspect', 'fixed', 'desktop'), default='aspect')
    ap.add_argument('--password', default=None)
    ap.add_argument('--snap', default=None)
    ap.add_argument('--agent-demo', action='store_true')
    ap.add_argument('--hold', action='store_true')
    ap.add_argument('--exec', dest='exec_app', default=None,
                    help='登录后在隔离桌面启动的程序（完整路径）')
    a = ap.parse_args()
    pwd = L.read_password(a.password, False)
    sh = VdReplica(size=tuple(a.size) if a.size else None,
                   snap_path=a.snap, agent_demo=a.agent_demo,
                   password=pwd, chrome=a.chrome, hold=a.hold,
                   exec_app=a.exec_app)
    return sh.run()


if __name__ == '__main__':
    sys.exit(main())
