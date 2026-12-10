# -*- coding: utf-8 -*-
"""分步探针：定位 desktop 档 TakeSnapshot 失败根因。

步骤（每步后抓快照并报告成败/尺寸）：
  1. baseline（CreateShadowSession 后）
  2. DisplaySettings(489,228,318,118,636,236) 单次
  3. 再调一次相同参数（模拟 replica 的重复 rect）
  4. 回退 DisplaySettings(0,0,736,414,1920,1080)
"""
import ctypes
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pip_sdk_live as L  # noqa: E402

OUT = os.path.join(L.BASE, 'display_probe')
os.makedirs(OUT, exist_ok=True)


class P2(L.LiveShell):
    def __init__(self, password=''):
        self.logs = []
        super().__init__(password=password, verbose=False)

    def _on_log(self, line):
        s = (line or b'').decode('utf-8', 'replace')
        self.logs.append(s)

    def snap(self, tag):
        buf = ctypes.c_void_p()
        sz = ctypes.c_size_t()
        p = self.lib.PipSdk_TakeSnapshot(ctypes.byref(buf), ctypes.byref(sz), 0)
        ptr = buf.value or p
        if not ptr or not sz.value:
            return None
        data = ctypes.string_at(ptr, sz.value)
        self.lib.PipSdk_FreeMemory(buf if buf.value else p)
        path = os.path.join(OUT, 'p2_%s.png' % tag)
        with open(path, 'wb') as f:
            f.write(data)
        try:
            from PIL import Image
            dim = Image.open(path).size
        except Exception:
            dim = '?'
        return (sz.value, dim)

    def _worker(self):
        lib = self.lib
        if not self._init_sdk():
            self.u.PostMessageW(self.hwnd, self.WM_QUIT, 0, 0)
            return
        lib.PipSdk_SetShadowSessionDisplaySettings.restype = ctypes.c_ubyte
        lib.PipSdk_SetShadowSessionDisplaySettings.argtypes = [ctypes.c_int] * 6
        rc = lib.PipSdk_CreateShadowSession(
            self.hwnd, 489, 228, 318, 118, L.DW, L.DH, 1,
            self.password.encode() if self.password else None,
            0 if self.password else 1)
        print('create ret', rc, flush=True)
        t0 = time.time()
        while time.time() - t0 < 90 and not self.login_ok and not self._stop:
            time.sleep(0.3)
        if not self.login_ok:
            print('!! login fail'); self.u.PostMessageW(self.hwnd, self.WM_QUIT, 0, 0); return
        time.sleep(2.0)

        def step(name, args=None, wait=2.0):
            if args is not None:
                r = lib.PipSdk_SetShadowSessionDisplaySettings(*args)
                print('DS%s ret=%s' % (str(args), r), flush=True)
                time.sleep(wait)
            s = self.snap(name)
            print('SNAP %-14s %s' % (name, s), flush=True)

        step('01_baseline')
        step('02_ds_once', (489, 228, 318, 118, 636, 236), 3.0)
        step('03_ds_dup', (489, 228, 318, 118, 636, 236), 3.0)
        step('04_ds_dup2', (489, 228, 318, 118, 636, 236), 3.0)
        step('05_back', (0, 0, 736, 414, 1920, 1080), 3.0)
        lib.PipSdk_DestroyShadowSession()
        lib.PipSdk_Uninitialize()
        self.u.PostMessageW(self.hwnd, self.WM_QUIT, 0, 0)


def main():
    path = os.path.join(L.BASE, 'credential.txt')
    pw = ''
    if os.path.isfile(path):
        pw = open(path, 'rb').read().decode('utf-8', 'replace').strip()
    p = P2(password=pw)
    p.run()


if __name__ == '__main__':
    main()
