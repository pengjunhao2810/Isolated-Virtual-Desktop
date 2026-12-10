# -*- coding: utf-8 -*-
"""win_beauty.py — 窗口美化层（Windows 11 DWM 合成 + pywinstyles 双保险）

为什么需要这个模块：
  pip_vd_replica 原先用 SetWindowRgn(CreateRoundRectRgn) 画圆角——那是
  Win7 时代的手法：硬边锯齿、杀死 DWM 系统阴影、region 裁剪参与每次
  重绘（拖动缩放时的黑块/闪烁来源之一）。

  Windows 11（26300）的正确做法是 DWM 合成层属性：
    DWMWA_USE_IMMERSIVE_DARK_MODE (20)  暗色模式（标题栏/边框自动变暗）
    DWMWA_WINDOW_CORNER_PREFERENCE (33) 原生抗锯齿圆角 + 保留系统阴影
    DWMWA_BORDER_COLOR (34)             微妙边框色
    DWMWA_CAPTION_COLOR (35) / TEXT (36) 标题栏颜色/文字色
    DWMWA_SYSTEMBACKDROP_TYPE (38)      Mica/Acrylic 材质（26100+）

  开源美化包 pywinstyles（github.com/Akascape/py-window-styles, MIT）
  提供同一批 DWM 调用的封装；本模块优先走它（用户要求用开源美化包），
  失败时回落到本地 ctypes 直调，互为备份。

2026-12-09 建立。全部函数幂等、可重复调用、异常自吞（美化失败不致崩）。
"""
import ctypes
import sys

try:
    import pywinstyles                      # 开源美化包（pip install pywinstyles）
except Exception:                            # 未安装时回落纯 ctypes
    pywinstyles = None

_DWM = None


def _dwm():
    global _DWM
    if _DWM is None:
        _DWM = ctypes.WinDLL('dwmapi')
    return _DWM


# DWM 窗口属性 ID（dwmapi.h DWMWINDOWATTRIBUTE）
DWMWA_USE_IMMERSIVE_DARK_MODE = 20
DWMWA_WINDOW_CORNER_PREFERENCE = 33
DWMWA_BORDER_COLOR = 34
DWMWA_CAPTION_COLOR = 35
DWMWA_TEXT_COLOR = 36
DWMWA_SYSTEMBACKDROP_TYPE = 38

DWMWCP_DEFAULT, DWMWCP_DONOTROUND, DWMWCP_ROUND, DWMWCP_ROUNDSMALL = 0, 1, 2, 3

# COLORREF（0xBBGGRR）；DWMWCP_COLOR_NONE = 0xFFFFFFFE 表示"无边框"
def _cref(hexstr):
    """'#RRGGBB' -> COLORREF 0x00BBGGRR"""
    h = hexstr.lstrip('#')
    r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    return (b << 16) | (g << 8) | r


def dwm_set(hwnd, attr, value):
    """DwmSetWindowAttribute(int, 4字节) 的安全封装；成功返回 True。"""
    try:
        v = ctypes.c_int(value)
        hr = _dwm().DwmSetWindowAttribute(ctypes.wintypes.HWND(hwnd), ctypes.c_uint(attr),
                                          ctypes.byref(v), ctypes.sizeof(v))
        return hr == 0
    except Exception:
        return False


def dwm_set_color(hwnd, attr, hexstr_or_none):
    """颜色属性；None/'none' -> 0xFFFFFFFE（无边框/默认）。"""
    if hexstr_or_none in (None, 'none', 'default'):
        v = 0xFFFFFFFE if attr == DWMWA_BORDER_COLOR else 0xFFFFFFFF
        try:
            vv = ctypes.c_uint(v)
            hr = _dwm().DwmSetWindowAttribute(ctypes.wintypes.HWND(hwnd), ctypes.c_uint(attr),
                                              ctypes.byref(vv), ctypes.sizeof(vv))
            return hr == 0
        except Exception:
            return False
    try:
        vv = ctypes.c_uint(_cref(hexstr_or_none))
        hr = _dwm().DwmSetWindowAttribute(ctypes.wintypes.HWND(hwnd), ctypes.c_uint(attr),
                                          ctypes.byref(vv), ctypes.sizeof(vv))
        return hr == 0
    except Exception:
        return False


def modern(hwnd, dark=True, corner=DWMWCP_ROUND, border='#33343A',
           caption='#1D1D21', text='#D6D6DA', backdrop=None, via_pkg=True):
    """一键现代化：暗色 + 原生圆角(带系统阴影) + 边框色 + 标题栏色。

    corner=DWMWCP_DONOTROUND 可关圆角（走 region 的窗口别叠加 DWM 圆角）。
    backdrop: None | 'mica' | 'acrylic'（Acrylic 有 GPU 开销，RDP 画面窗不建议）。
    via_pkg: 优先经 pywinstyles（开源美化包路径），异常回落本地 ctypes。
    """
    ok = {}
    # 1) 暗色模式
    if via_pkg and pywinstyles is not None:
        try:
            pywinstyles.apply_style(hwnd, 'dark' if dark else 'light')
            ok['dark'] = True
        except Exception:
            ok['dark'] = dwm_set(hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE, 1 if dark else 0)
    else:
        ok['dark'] = dwm_set(hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE, 1 if dark else 0)
    # 2) 原生圆角（抗锯齿 + 保留 DWM 阴影）
    ok['corner'] = dwm_set(hwnd, DWMWA_WINDOW_CORNER_PREFERENCE, corner)
    # 3) 边框/标题栏/文字色（Win11 才有，失败不影响）
    ok['border'] = dwm_set_color(hwnd, DWMWA_BORDER_COLOR, border)
    ok['caption'] = dwm_set_color(hwnd, DWMWA_CAPTION_COLOR, caption)
    ok['text'] = dwm_set_color(hwnd, DWMWA_TEXT_COLOR, text)
    # 4) 材质（可选）
    if backdrop in ('mica', 'acrylic'):
        if via_pkg and pywinstyles is not None:
            try:
                pywinstyles.apply_style(hwnd, backdrop)
                ok['backdrop'] = True
            except Exception:
                pass
        if 'backdrop' not in ok:
            ok['backdrop'] = dwm_set(hwnd, DWMWA_SYSTEMBACKDROP_TYPE,
                                     2 if backdrop == 'mica' else 3)
    return ok


def disable_region_round(hwnd):
    """撤销 SetWindowRgn：回到完整矩形客户区（配合 DWM 圆角用）。
    DWM 圆角窗口若再叠 SetWindowRgn，region 优先且杀死阴影。
    先查 GetWindowRgn：无 region 时不动，避免无谓全窗重绘。"""
    try:
        u = ctypes.windll.user32
        rc = ctypes.wintypes.RECT()
        has = u.GetWindowRgn(ctypes.wintypes.HWND(hwnd), ctypes.byref(rc))
        if has == 0:                 # ERROR：无 region，什么都不用做
            return False
        u.SetWindowRgn(ctypes.wintypes.HWND(hwnd), None, True)
        return True
    except Exception:
        return False


def selftest():
    """无窗口环境冒烟：只验证 dwmapi 可调 + pywinstyles 存在。"""
    r = {'pywinstyles': pywinstyles is not None, 'dwmapi': False}
    try:
        _dwm().DwmIsCompositionEnabled
        r['dwmapi'] = True
    except Exception:
        pass
    return r


if __name__ == '__main__':
    print(selftest())
    print('attrs:', DWMWA_WINDOW_CORNER_PREFERENCE, DWMWA_BORDER_COLOR,
          DWMWA_SYSTEMBACKDROP_TYPE)
