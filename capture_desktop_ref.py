# -*- coding: utf-8 -*-
"""capture_desktop_ref.py — 抓真实宿主应用「桌面控制」窗口，生成 desktop 档 1:1 参考图。

用法：先让宿主应用 AI 操作电脑出现虚拟桌面窗口，再运行本脚本：
    python capture_desktop_ref.py [输出路径]

默认输出 ref/full_ChromeWidg_807x614.png（verify_desktop.py 依赖该文件）。
"""
import ctypes
import os
import sys
from ctypes import wintypes

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import pip_capture as C  # noqa: E402
from PIL import Image  # noqa: E402

u = ctypes.windll.user32


def find_target():
    """优先 807x614 主窗（隔离虚拟桌面），退而求 736x414 host（ComputerUsePip）"""
    cands = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(h, _):
        if not u.IsWindowVisible(h):
            return True
        buf = ctypes.create_unicode_buffer(256)
        u.GetWindowTextW(h, buf, 256)
        title = buf.value
        cls = ctypes.create_unicode_buffer(256)
        u.GetClassNameW(h, cls, 256)
        rc = wintypes.RECT()
        u.GetWindowRect(h, ctypes.byref(rc))
        w, hh = rc.right - rc.left, rc.bottom - rc.top
        if title == '隔离虚拟桌面' and w > 700:
            cands.append(('main', h, w, hh))
        elif 'pip' in cls.value.lower() and (w, hh) == (736, 414):
            cands.append(('host', h, w, hh))
        return True
    u.EnumWindows(cb, 0)
    for kind in ('main', 'host'):
        for c in cands:
            if c[0] == kind:
                return c
    return (None, None, 0, 0)


def main():
    out = sys.argv[1] if len(sys.argv) > 1 else os.path.join(
        HERE, 'ref', 'full_ChromeWidg_807x614.png')
    kind, hwnd, w, h = find_target()
    if not hwnd:
        print('!! 未找到「隔离虚拟桌面」窗口——先让宿主应用 AI 操作电脑打开虚拟桌面')
        return 1
    print('target %s hwnd=%s %dx%d' % (kind, hwnd, w, h))
    ok, rgb = C.print_window(hwnd, 2)
    if not ok or rgb is None:
        print('!! PrintWindow 失败')
        return 1
    os.makedirs(os.path.dirname(out) or '.', exist_ok=True)
    Image.fromarray(rgb).save(out)
    print('saved ->', out)
    if (w, h) == (807, 614):
        print('完美：807x614 主窗参考图，desktop 档 1:1 验证可用')
    else:
        print('注意：抓到的是 %dx%d（host 面板），desktop 档需要 807x614 主窗参考图' % (w, h))
    return 0


if __name__ == '__main__':
    sys.exit(main())
