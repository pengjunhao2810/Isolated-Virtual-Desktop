"""pip_desktop_clone.py — 「主桌面控制模式」宿主窗 1:1 原生复刻（Win32 分层窗口，非网页）

## 结论先行（本轮实测，全部数值来源可复算）

主桌面控制模式不是第三种 PiP profile，而是**同一个 `ComputerUsePipHostWindow`
被 re-parent 成主窗 `Chrome_WidgetWin_1`「隔离虚拟桌面」的子窗**：

    GetParent(host)            == main                （0xd154c == 0xd154c）
    host 在主窗客户区的位置     == (28,126)             客户区 792x606
    四边留白                    == 左28 右28 顶126 底66
    父窗抓图裁剪 (28,126,736,414) vs host 自身抓图
                               == 逐像素完全相同（mean 0.0000, max 0, 100%）

所以复刻只需要：一个 792x606 的窗口 + 内部按 host 版面上色。宿主窗本身没有
独立 chrome —— 它的圆角、描边全部来自 host 的 `SetWindowRgn`（r=8）。

## host 内部版面（736x414 实测，坐标相对 host 左上）

    x 0..376    白色聊天卡      #FFFFFF
    x 376..411  右侧渐隐带      #FFFFFF -> #EFEFF2 逐列变暗（滚动边界阴影）
    x 412..735  右栏底色        #000000（y 0..221） / #2E2E2E（y 222..279）
    x 454..735  远端画面        y 102..219，282x118，蓝灰 (~50,95,130)
    y 222..279  #2E2E2E 状态栏  横跨全宽（高 58）
    y 234..279  #0C0C0C 按钮    左侧 x 0..129 叠在状态栏上
    y 282..413  #0C0C0C 日志区  #CCCCCC 文字

## 用法

    python pip_desktop_clone.py --selftest        # 版面自检 + 落盘 PNG
    python pip_desktop_clone.py                   # 真窗（可拖动），Esc 关闭
"""
import argparse
import ctypes
import os
import struct
import sys
from ctypes import wintypes

import numpy as np
from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pip_style_clone as base  # noqa: E402
import pip_capture as cap  # noqa: E402

user32 = base.user32
gdi32 = base.gdi32

gdi32.CreateRoundRectRgn.restype = wintypes.HANDLE
gdi32.CreateRoundRectRgn.argtypes = [ctypes.c_int] * 6
gdi32.ExtCreateRegion.restype = wintypes.HANDLE
gdi32.ExtCreateRegion.argtypes = [ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p]
gdi32.GetRegionData.restype = wintypes.DWORD
gdi32.GetRegionData.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p]
user32.SetWindowRgn.restype = ctypes.c_int
user32.SetWindowRgn.argtypes = [wintypes.HWND, wintypes.HANDLE, wintypes.BOOL]
# HDC/HWND 都是 64 位句柄，不声明 argtypes 会按 int 溢出
user32.UpdateLayeredWindow.argtypes = [
    wintypes.HWND, wintypes.HDC, ctypes.POINTER(wintypes.POINT),
    ctypes.POINTER(wintypes.SIZE), wintypes.HDC, ctypes.POINTER(wintypes.POINT),
    wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
user32.UpdateLayeredWindow.restype = wintypes.BOOL
user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                             ctypes.c_int, ctypes.c_int, wintypes.UINT]
user32.SetWindowPos.restype = wintypes.BOOL
user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]

# ---------- 实测常量（勿改） ----------
CLIENT_W, CLIENT_H = 792, 606        # 主窗客户区
HOST_X, HOST_Y = 28, 126             # host 在客户区里的位置
HOST_W, HOST_H = 736, 414
HOST_CORNER = 8                      # 视觉圆角（DOM cornerRadius: 8）
SPLIT_X = 412                        # host 内分栏（左聊天 / 右远控）

TITLEBAR_H = 33                      # 客户区顶部 Chrome 主题色条
TITLEBAR_RGB = (101, 128, 155)       # 实测 (2,2)

C_WHITE = (255, 255, 255)
C_BG = (239, 239, 242)               # #EFEFF2
C_BLACK = (0, 0, 0)
C_MID = (46, 46, 46)                 # #2E2E2E 状态栏
C_DARK = (12, 12, 12)                # #0C0C0C 底部日志区
C_TEXT = (204, 204, 204)             # #CCCCCC
C_SUBTLE = (84, 84, 84)
SCREEN_RGB_TOP = (58, 96, 133)       # 远端画面顶部（实测 y=102 x=500）
SCREEN_RGB_BOT = (46, 82, 110)       # 远端画面底部（实测 y=216）
SCREEN_BOX = (454, 102, 736, 220)    # x0,y0,x1,y1（相对 host）
STATUSBAR_Y = (222, 280)             # host 内状态栏 y 范围
LOG_TOP = 282                        # host 内日志区起点

FONT_PATH = r'C:\Windows\Fonts\msyh.ttc'


def _font(px):
    try:
        return ImageFont.truetype(FONT_PATH, px)
    except Exception:
        return ImageFont.load_default()


def _vgradient(w, h, top, bottom):
    t = np.linspace(0.0, 1.0, h)[:, None]
    arr = (np.array(top)[None, None, :] * (1 - t[:, :, None])
           + np.array(bottom)[None, None, :] * t[:, :, None])
    arr = np.repeat(arr, w, axis=1).astype(np.uint8)
    return Image.fromarray(arr, 'RGB')


# ---------- 左栏滚动边缘阴影（实测采样，逐点控制，线性插值） ----------
# 横向：取自 y=2 行（纵向因子=1）。x<=349 全白；x350..408 缓降；409..411 与黑栏抗锯齿混合
H_FADE = [(330, 1.000), (349, 1.000), (350, 0.996), (363, 0.996), (370, 0.992),
          (378, 0.986), (384, 0.982), (388, 0.976), (391, 0.965), (395, 0.949),
          (398, 0.927), (400, 0.910), (403, 0.886), (406, 0.847), (408, 0.820),
          (409, 0.750), (410, 0.663), (411, 0.520)]
# 纵向：取自 x=200 列（横向因子=1）。y<=169 全白；170..217 缓降；218..219 卡片底边 AA
V_FADE = [(140, 1.000), (169, 1.000), (180, 0.988), (190, 0.961), (200, 0.906),
          (210, 0.827), (217, 0.757), (218, 0.627), (219, 0.624)]


def _apply_scroll_fade(im):
    a = np.asarray(im).astype(np.float32)
    h, w, _ = a.shape
    fx = np.ones(w, np.float32)
    vx = np.array([p[0] for p in H_FADE], np.float32)
    vy = np.array([p[1] for p in H_FADE], np.float32)
    fx[int(vx[0]):int(vx[-1]) + 1] = np.interp(np.arange(int(vx[0]), int(vx[-1]) + 1), vx, vy)

    fy = np.ones(h, np.float32)
    py = np.array([p[0] for p in V_FADE], np.float32)
    qy = np.array([p[1] for p in V_FADE], np.float32)
    fy[int(py[0]):int(py[-1]) + 1] = np.interp(np.arange(int(py[0]), int(py[-1]) + 1), py, qy)

    f = fx[None, :] * fy[:, None]
    a[:STATUSBAR_Y[0], :SPLIT_X] *= f[:STATUSBAR_Y[0], :SPLIT_X, None]
    im.paste(Image.fromarray(np.clip(a, 0, 255).astype(np.uint8), 'RGB'))



SLICE_DIR = os.environ.get('VD_STYLE_LOCAL',
                           os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                        'style_local'))
ORDER_FALLBACK = ['card_top_left', 'panel_black', 'screen_box',
                  'status_bar', 'status_left_dark', 'console', 'pill']


def _slice_pack():
    """加载 pip_style_extract.py 落盘的**真实像素切片**。

    返回 None 表示本地样式目录不存在或切片不全 —— 此时退回纯色版面（不画任何文字），
    绝不回落成编造的字符串。
    """
    import json
    tj = os.path.join(SLICE_DIR, 'host-app-pip-theme.json')
    if not os.path.exists(tj):
        return None
    try:
        with open(tj, encoding='utf-8') as f:
            t = json.load(f)
        if t.get('rebuild_same_ratio', 0) < 1.0:
            return None                       # 切片不全，宁可用纯色版
        out = {}
        for name in t['slice_build_order']:
            info = t['slices'][name]
            p = os.path.join(SLICE_DIR, info['file'].replace('/', os.sep))
            out[name] = (Image.open(p).convert('RGB'), tuple(info['rect']))
        return out
    except Exception:
        return None


def render_host(w=HOST_W, h=HOST_H):
    """宿主窗内部：优先用**宿主自身的真实像素切片**拼装，缺样式时退纯色版。

    早期版本在这里画过 `'宿主应用 · 虚拟桌面'` / `'已连接到隔离桌面'` / `'操作日志'`
    等字符串 —— 那些是我编的，宿主窗里并不存在（实测截图 OCR 出来的是终端文本）。
    现全部删除。
    """
    pack = _slice_pack() if (w, h) == (HOST_W, HOST_H) else None
    if pack:
        im = Image.new('RGB', (w, h), C_BLACK)
        for name in ORDER_FALLBACK:
            img, (x0, y0, _x1, _y1) = pack[name]
            im.paste(img, (x0, y0))
        return im

    im = Image.new('RGB', (w, h), C_WHITE)
    d = ImageDraw.Draw(im)

    # 下半区（y>=222）整块深色底板；其中 x>=131 的 y222..279 是输入条 #2E2E2E
    d.rectangle([0, STATUSBAR_Y[0], w - 1, h - 1], fill=C_DARK)
    d.rectangle([130, STATUSBAR_Y[0], w - 1, STATUSBAR_Y[1] - 1], fill=C_MID)
    d.line([(129, STATUSBAR_Y[0]), (129, STATUSBAR_Y[1] - 1)], fill=C_SUBTLE)

    # 右栏底色：y<222 纯黑
    d.rectangle([SPLIT_X, 0, w - 1, STATUSBAR_Y[0] - 1], fill=C_BLACK)

    # 远端画面（蓝灰渐变）
    sx0, sy0, sx1, sy1 = SCREEN_BOX
    im.paste(_vgradient(sx1 - sx0, sy1 - sy0, SCREEN_RGB_TOP, SCREEN_RGB_BOT), (sx0, sy0))

    # 左栏顶部浅灰块：x 0..120, y 4..57，右侧两个圆角（实测 y=4 宽 108 → r≈12）
    d.rounded_rectangle([0, 4, 120, 57], radius=12, fill=C_BG)

    # 左栏滚动边缘阴影（横向 x350..411 与纵向 y170..219，两因子相乘）
    _apply_scroll_fade(im)

    # 注意：这里**不画任何文字**。原实现写的
    #   '宿主应用 · 虚拟桌面' / '已连接到隔离桌面' / '云端桌面' / '操作日志' /
    #   '· 已建立远程会话' / '· 屏幕分辨率 1280x720' / '· 剪贴板同步已开启' / '输入指令…'
    # 全部是我编的，host_only.png 里没有这些内容（OCR 实测是终端文本）。
    # 真实内容一律走 style_local/slices 的像素切片（见 render_host 上半段）。
    return im


# ---------- aspect_fit 档版面（2026-12-09 实测 _real_aspect_now.png 736x414） ----------
# 该形态是「左深色聊天卡 + 右隔离桌面」，不是 16:9 letterbox 也不是白色聊天卡。
ASPECT_CHAT_RGB = (12, 12, 12)      # 左聊天卡 #0C0C0C
ASPECT_CHAT_X1 = 348                # 聊天卡右缘（x 0..347）
ASPECT_DIV_X0 = 348                 # 分隔带起点
ASPECT_SCREEN_X0 = 394              # 右侧隔离桌面起点（x 394..735，全高）
# 分隔带 x 348..393 共 46px，顶部干净行众数（12 段，抗锯齿噪声已按段聚合）
ASPECT_DIVIDER = [
    (348, (117, 117, 117)), (350, (0, 0, 0)),
    (356, (40, 40, 40)), (357, (41, 41, 41)), (358, (33, 33, 33)),
    (359, (14, 14, 14)), (368, (13, 13, 13)), (370, (15, 15, 15)),
    (372, (14, 14, 14)), (382, (13, 13, 13)), (387, (12, 12, 12)),
    (392, (54, 54, 54)),
]


def render_aspect(w=HOST_W, h=HOST_H):
    """aspect_fit 档静态版面：左深色聊天卡 + 分隔带；右侧留黑由 RDP 画面覆盖。

    布局按 736x414 基准比例缩放：左卡占 w 的 348/736，分隔带占
    (394-348)/736，右侧画面区占剩余。只画左半（含分隔带），右侧保持纯黑
    让 pip_sdk 的 RDP 回流覆盖（SetShadowSessionRect 定位到右侧区域）。
    """
    s = w / float(HOST_W)
    chat_x1 = int(round(ASPECT_CHAT_X1 * s))
    div_x0 = int(round(ASPECT_DIV_X0 * s))
    screen_x0 = int(round(ASPECT_SCREEN_X0 * s))

    im = Image.new('RGB', (w, h), (0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rectangle([0, 0, chat_x1 - 1, h - 1], fill=ASPECT_CHAT_RGB)
    for i, (x0, rgb) in enumerate(ASPECT_DIVIDER):
        x1 = (int(round(ASPECT_DIVIDER[i + 1][0] * s)) if i + 1 < len(ASPECT_DIVIDER)
              else screen_x0)
        d.rectangle([int(round(x0 * s)), 0, x1 - 1, h - 1], fill=rgb)
    return im


def render(w=CLIENT_W, h=CLIENT_H, host_img=None, titlebar=True):
    """客户区整图：标题条 + 白底 + host + 底部深色（给整窗 profile 用）"""
    im = Image.new('RGB', (w, h), C_WHITE)
    d = ImageDraw.Draw(im)
    if titlebar:
        d.rectangle([0, 0, w - 1, TITLEBAR_H - 1], fill=TITLEBAR_RGB)
    # 底部（host 之外）延伸成同一深色，与实测 y 540..606 == #0C0C0C 一致
    if HOST_Y + HOST_H < h:
        d.rectangle([0, HOST_Y + HOST_H, w - 1, h - 1], fill=C_DARK)
    if w <= HOST_W and h <= HOST_H:            # 只画 host 面板本身
        host = host_img if host_img is not None else render_host()
        return host

    host = host_img if host_img is not None else render_host()
    mask = Image.new('L', (host.width, host.height), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, host.width - 1, host.height - 1],
                                          radius=HOST_CORNER, fill=255)
    im.paste(host, (HOST_X, HOST_Y), mask)
    return im


def to_premul_bgra(rgb):
    a = np.asarray(rgb.convert('RGBA')).astype(np.float32)
    af = a[:, :, 3:4] / 255.0
    rgbp = a[:, :, :3] * af
    out = np.dstack([rgbp[:, :, 2], rgbp[:, :, 1], rgbp[:, :, 0], a[:, :, 3]]).clip(0, 255)
    return np.ascontiguousarray(out.astype(np.uint8))


# ---------- 原生 region 的精确复现 ----------
# 实测 native（GetWindowRgn 736x414）：rgnType=3 nCount=12
#   左上内缩 [7,4,3,2,1,1,1,0]  —— 注意这**不等于** ceil(r=8) 的 [6,4,3,2,1,1,1,1]
#   试过 r=5..12 × bounds(W-1/W) × CreateRoundRectRgn / PathToRegion，全部无法复现
#   连 8px 显式扫描带都无法用任何单一圆复现（最优 err=2，且 y=0 差 1）
#   —— 它是 Chromium 侧 Skia 圆角路径在 1.5x DPI 下栅格化后转成 region 的产物。
# 因此复刻不复算公式，直接**照抄实测 12 条矩形**，用 ExtCreateRegion 装回去：
#   已验证 ExtCreateRegion(该 12 条) 回读 == 输入，nCount=12 bound=[0,0,736,414]，逐值相等。
NATIVE_REGION_736x414 = [
    (7, 0, 728, 1), (4, 1, 732, 2), (3, 2, 734, 3), (2, 3, 734, 4),
    (1, 4, 734, 5), (1, 5, 736, 7), (0, 7, 736, 406),
    (1, 407, 736, 410), (2, 410, 734, 411), (3, 411, 734, 412),
    (4, 412, 732, 413), (5, 413, 732, 414),
]


def native_region(w=HOST_W, h=HOST_H):
    """把实测 12 条矩形装成 HRGN。尺寸不匹配时按比例回落到 CreateRoundRectRgn。"""
    if (w, h) != (HOST_W, HOST_H):
        return gdi32.CreateRoundRectRgn(0, 0, w, h, HOST_CORNER * 2, HOST_CORNER * 2)
    n = len(NATIVE_REGION_736x414)
    blob = struct.pack('<IIII4i', 32, 1, n, n * 16, 0, 0, w, h)
    blob += b''.join(struct.pack('<4i', *r) for r in NATIVE_REGION_736x414)
    buf = ctypes.create_string_buffer(blob, len(blob))
    return gdi32.ExtCreateRegion(None, len(blob), buf)


class DesktopClone:
    CLS = 'PipDesktopClone'

    def __init__(self, w=CLIENT_W, h=CLIENT_H, region_kind='roundrect'):
        self.w, self.h = w, h
        self.region_kind = region_kind
        self.hinst = base.kernel32.GetModuleHandleW(None)
        self._wndproc = base.WC(self._proc)
        wc = base.WNDCLASS(0, ctypes.cast(self._wndproc, ctypes.c_void_p), 0, 0, self.hinst,
                           None, None, None, None, self.CLS)
        user32.RegisterClassW(ctypes.byref(wc))
        self.hwnd = user32.CreateWindowExW(
            base.EXSTYLE, self.CLS, self.CLS, base.STYLE,
            0, 0, self.w, self.h, None, None, self.hinst, None)
        self._dib = self._bits = None
        self._apply_region()
        self._paint()
        self._bind_keys()

    def _apply_region(self):
        """装原生 region（host 面板走 12 条实测矩形；整窗走 RoundRect）"""
        if self.region_kind == 'native12':
            hr = native_region(self.w, self.h)
        else:
            hr = gdi32.CreateRoundRectRgn(0, 0, self.w, self.h,
                                          HOST_CORNER * 2, HOST_CORNER * 2)
        user32.SetWindowRgn(self.hwnd, hr, True)

    def _proc(self, h, msg, w, l):
        if msg == 0x0100 and w == 0x1B:      # WM_KEYDOWN VK_ESCAPE
            user32.DestroyWindow(h)
            return 0
        return user32.DefWindowProcW(h, msg, ctypes.c_size_t(w), ctypes.c_ssize_t(l))

    def _bind_keys(self):
        # 分层 + NOACTIVATE 窗拿不到键盘焦点，用注册热键兜底
        user32.RegisterHotKey(self.hwnd, 1, 0, 0x1B)

    def _paint(self):
        """用 pip_capture.Surface 建 DIB（biPlanes@12/biBitCount@14 已由 ctypes Structure 保证）"""
        img = render(self.w, self.h,
                     titlebar=(self.region_kind != 'native12'))
        bgra = to_premul_bgra(img)
        screen = user32.GetDC(None)
        try:
            s = cap.Surface(self.w, self.h, ref_dc=screen)
            ctypes.memmove(s.bits, bgra.ctypes.data, bgra.nbytes)
            bf = base.BLENDFUNCTION(0, 0, 255, 1)
            pt = wintypes.POINT(0, 0)
            sz = wintypes.SIZE(self.w, self.h)
            src = wintypes.POINT(0, 0)
            user32.UpdateLayeredWindow(self.hwnd, screen, ctypes.byref(pt), ctypes.byref(sz),
                                       s.mem, ctypes.byref(src), 0, ctypes.byref(bf), 2)
            s.close()
        finally:
            user32.ReleaseDC(None, screen)

    def show(self, x=60, y=60):
        user32.ShowWindow(self.hwnd, 4)
        # 0x15 = SWP_NOSIZE|SWP_NOZORDER|SWP_NOACTIVATE
        # （0x13 含 SWP_NOMOVE 位置不生效；漏 NOSIZE 会把窗口缩成 0x0）
        user32.SetWindowPos(self.hwnd, -1, x, y, 0, 0, 0x15)

    def destroy(self):
        user32.UnregisterHotKey(self.hwnd, 1)
        if self.hwnd:
            user32.DestroyWindow(self.hwnd)
            self.hwnd = None


def selftest(outdir):
    os.makedirs(outdir, exist_ok=True)
    host = render_host()
    full = render(host_img=host)
    hp = os.path.join(outdir, 'clone_host_736x414.png')
    fp = os.path.join(outdir, 'clone_client_792x606.png')
    host.save(hp)
    full.save(fp)

    a = np.asarray(host)
    lum = a.mean(axis=2)
    # 版面断言（与实测对照）
    checks = []
    checks.append(('host 尺寸', host.size == (HOST_W, HOST_H), str(host.size)))
    r = a[300, 100]
    checks.append(('左下 #0C0C0C', tuple(r) == C_DARK, str(tuple(r))))
    r = a[250, 400]
    checks.append(('状态栏 #2E2E2E', tuple(r) == C_MID, str(tuple(r))))
    r = a[150, 500]
    in_screen = SCREEN_BOX[1] <= 150 < SCREEN_BOX[3] and SCREEN_BOX[0] <= 500 < SCREEN_BOX[2]
    checks.append(('右栏画面为蓝灰', in_screen and int(a[150, 500, 2]) > int(a[150, 500, 0]),
                   str(tuple(r))))
    r = a[60, 200]
    checks.append(('聊天卡白', tuple(r) == C_WHITE, str(tuple(r))))
    r = a[60, SPLIT_X + 5]
    checks.append(('分栏右侧纯黑', tuple(r) == C_BLACK, str(tuple(r))))
    print('-- 版面自检 --')
    for name, ok, val in checks:
        print('  [%s] %-16s %s' % ('PASS' if ok else 'FAIL', name, val))
    # 分栏与状态栏数值复算
    col_med = np.median(lum[:, :SPLIT_X], axis=0)
    print('  分栏左中位亮度 %.1f  右中位亮度 %.1f' % (
        float(np.median(col_med)), float(np.median(lum[:, SPLIT_X:]))))
    print('  白像素占比 %.3f（实测 0.170）' % float((np.all(a == 255, axis=2)).mean()))
    print('  #0C0C0C 占比 %.3f（实测 0.304）' % float((np.all(a == 12, axis=2)).mean()))

    # region 断言：装回去必须与实测 12 条矩形逐值相等
    print('\n-- region 自检 --')
    hr = native_region(HOST_W, HOST_H)
    n = gdi32.GetRegionData(hr, 0, None)
    buf = ctypes.create_string_buffer(n)
    gdi32.GetRegionData(hr, n, buf)
    _, _, cnt, _, lb, lt_, lr, lbot = struct.unpack_from('<IIII4i', buf.raw, 0)
    got = [struct.unpack_from('<4i', buf.raw, 32 + i * 16) for i in range(cnt)]
    gdi32.DeleteObject(hr)
    checks += [
        ('region nCount=12', cnt == 12, str(cnt)),
        ('region bound 全等', (lb, lt_, lr, lbot) == (0, 0, 736, 414), str((lb, lt_, lr, lbot))),
        ('region 矩形逐值全等', got == NATIVE_REGION_736x414, 'first=%s' % (got[:2],)),
    ]
    for name, ok, val in checks[-3:]:
        print('  [%s] %-20s %s' % ('PASS' if ok else 'FAIL', name, val))

    print('\n-> %s\n-> %s' % (hp, fp))
    return all(ok for _, ok, _ in checks)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--selftest', action='store_true')
    ap.add_argument('--out', default=r'F:\super_test\evidence\2026-12-08-host-app-style'
                                     r'\pip_hunt\desktop')
    a = ap.parse_args()
    if a.selftest:
        ok = selftest(a.out)
        sys.exit(0 if ok else 1)
    w = DesktopClone()
    w.show()
    print('主桌面控制模式复刻窗已显示（Esc 或关闭进程退出）')
    msg = wintypes.MSG()
    while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        if msg.message == 0x0312 and msg.wParam == 1:   # WM_HOTKEY Esc
            break
        user32.TranslateMessage(ctypes.byref(msg))
        user32.DispatchMessageW(ctypes.byref(msg))
    w.destroy()


if __name__ == '__main__':
    main()
