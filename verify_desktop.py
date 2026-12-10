# -*- coding: utf-8 -*-
"""v4 desktop 档验证：807x614 全窗版面 + pane(489,228,318,118) + 动态分辨率。

1. 起复刻件 --chrome desktop --hold
2. 等窗口 + 等登录（DisplaySettings 落地）
3. PrintWindow 截图 -> _v4_print_desktop.png
4. 与真实截图 full_ChromeWidg_807x614.png 逐像素比对（pane 区应不同=活 RDP，
   其余区应相同=版面 1:1）
"""
import ctypes
import os
import subprocess
import sys
import time
from ctypes import wintypes

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    ctypes.windll.user32.SetProcessDPIAware()
import pip_capture as C  # noqa: E402
from PIL import Image, ImageGrab  # noqa: E402
import numpy as np  # noqa: E402

u = ctypes.windll.user32

REAL = os.path.join(HERE, 'ref', 'full_ChromeWidg_807x614.png')
PANE = (489, 228, 318, 118)


def find_hwnd(cls):
    out = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(h, _):
        b = ctypes.create_unicode_buffer(256)
        u.GetClassNameW(h, b, 256)
        if b.value == cls:
            out.append(h)
        return True
    u.EnumWindows(cb, 0)
    return out[0] if out else None


def main():
    p = subprocess.Popen([sys.executable, '-I', os.path.join(HERE, 'pip_vd_replica.py'),
                          '--chrome', 'desktop', '--hold',
                          '--exec', r'C:\Windows\System32\notepad.exe'],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        t0 = time.time()
        hwnd = None
        while time.time() - t0 < 60 and not hwnd:
            hwnd = find_hwnd('the host applicationPipReplica')
            if not hwnd:
                time.sleep(0.5)
        print('hwnd', hwnd)
        # 轮询：等 pane 出现活画面（与静态截图产生差异）
        real = Image.open(REAL).convert('RGB')
        x, y, w, h = PANE
        live = 0.0
        shot = None
        deadline = time.time() + 100
        while time.time() < deadline:
            time.sleep(4)
            try:
                u.SetForegroundWindow(hwnd)
                time.sleep(0.4)
                r = wintypes.RECT()
                u.GetWindowRect(hwnd, ctypes.byref(r))
                shot = ImageGrab.grab(bbox=(r.left, r.top, r.right, r.bottom),
                                      all_screens=True).resize((r.right - r.left,
                                                                r.bottom - r.top))
                a = np.asarray(shot.convert('RGB')).astype(int)
                b = np.asarray(real).astype(int)
                d = np.abs(a - b).sum(axis=2)[y:y + h, x:x + w].mean() / 765 * 100
                live = d
                print('  pane 差异 %.2f%%' % d, flush=True)
                if d > 1.5:
                    break
            except Exception as e:
                print('  poll:', e)
        ok, rgb = C.print_window(hwnd, 2)
        if not ok or rgb is None:
            print('!! PrintWindow 失败')
            return 1
        im = Image.fromarray(rgb)
        out = os.path.join(HERE, '_v4_print_desktop.png')
        im.save(out)
        print('print ok', im.size, '->', out)
        out2 = os.path.join(HERE, '_v4_screen_desktop.png')
        if shot is not None:
            shot.save(out2)
            print('screen ok', shot.size, '->', out2)
        # 1:1 比对（非 pane 区应≈0 = 版面 1:1；pane 区应显著>0 = 活 RDP）
        for tag, img in (('print', im), ('screen', shot)):
            if img is None or img.size != real.size:
                print('!! %s 尺寸不符' % tag)
                continue
            a = np.asarray(img.convert('RGB')).astype(int)
            b = np.asarray(real).astype(int)
            diff = np.abs(a - b).sum(axis=2)
            mask = np.zeros(diff.shape, bool)
            mask[y:y + h, x:x + w] = True
            print('%s: 非 pane 区 mean|diff| = %.2f%%  pane 区 = %.2f%%'
                  % (tag, diff[~mask].mean() / 765 * 100,
                     diff[mask].mean() / 765 * 100))
        return 0
    finally:
        p.terminate()
        try:
            p.wait(timeout=8)
        except Exception:
            p.kill()


if __name__ == '__main__':
    sys.exit(main())
