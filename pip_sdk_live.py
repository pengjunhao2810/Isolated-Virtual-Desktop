"""pip_sdk_live.py — 用官方 pip_sdk.dll 驱动的**真·隔离虚拟桌面**（稳定版）

## 已实测成立的链路（2026-12-08）

    PipSdk_InitializeSystemEnvironment()                     -> 4（已初始化）
    PipSdk_Initialize(app_dir, log, dump, vm_cache, 1)       -> 0  success=true
        ↳ 必须传 **含 pip_main.exe 的那一层目录**（app），传父目录则
          StartupPipMainProcess failed
        ↳ [IPC] Client connected -> pip_main.exe 起来并挂上命名管道
    PipSdk_CreateShadowSession(hwnd, x, y, w, h, dw, dh,
                               visible=1, password, prompt)  -> 0  success=true
        ↳ 关键 1：parent_window_handle 必须是**已 RegisterClass 且 IsWindow** 的真 HWND
                  否则 rdp_host.cc:298 "Create ActiveX host window failed, error=1406"
        ↳ 关键 2：宿主线程**必须跑消息泵**，否则 RdpClient Initialize 后阻塞，
                  TakeSnapshot 永远 "RDP client is nullptr"
    PipSdk_TakeSnapshot(&buf, &size, 0)                      -> 真 PNG，1104x621 RGBA
    PipSdk_SetShadowSessionVisible(1) / SetShadowSessionRect -> 显示/定位
    PipSdk_DestroyShadowSession() / PipSdk_Uninitialize()    -> 清理

无密码时事件流：MainConnected -> ShadowSessionConnecting -> ShadowSessionPasswordRequest
（与宿主本体完全一致的 Windows 凭据关口）

## 用法

    python pip_sdk_live.py                    # 起窗 + 建会话（到密码关口）
    python pip_sdk_live.py <Windows密码>       # 带密码直接登录进隔离桌面
    python pip_sdk_live.py --frames 30        # 只抓 30 帧后自动退出（无人值守验证）

退出：关窗 / Esc / --frames 到数；都会 DestroyShadowSession + Uninitialize。
"""
import argparse
import ctypes
import os
import sys
import tempfile
import threading
import time
from ctypes import wintypes

APP = os.environ.get('VD_APP', r'F:\宿主应用\the host application\app')   # 宿主应用安装目录
SDK = os.path.join(APP, 'pip_sdk.dll')
# 运行产物目录（可用 VD_BASE 覆盖；默认放系统临时目录）
BASE = os.environ.get('VD_BASE') or os.path.join(tempfile.gettempdir(),
                                                         'host-app-pip')
OUT_FRAMES = os.path.join(BASE, 'frames')
CURSOR = os.path.join(APP, 'pip', 'cursor-blue-white.png')

# UI 尺寸（与宿主应用 aspect_fit 档一致）
W, H = 736, 414

# 虚拟桌面分辨率（display_w/display_h）。**绝对不能用窗口尺寸**。
# 宿主自身的 pip_sdk 日志（sdk_storage/log/agent_infra/pip_sdk/pip_sdk_*.log）实测：
#   width=1067, height=600, display_width=1920, display_height=1080
# 1067/1920 = 600/1080 = 0.5557 —— 它是把 1920x1080 的桌面整幅等比缩到窗口里。
# 若把 display 也传成 736x414，Windows 会在 736 宽的桌面上仍按 48px 画图标，
# 结果就是「图标跟主屏一样大」。DW/DH 必须独立。
DW, DH = 1920, 1080


def add_dll_dirs():
    """pip_sdk 依赖同目录的 pip_remote / cloud-desktop 等；不加搜索路径会 1114"""
    for sub in ('', 'cloud-desktop', 'pip'):
        d = os.path.join(APP, sub) if sub else APP
        if os.path.isdir(d):
            try:
                os.add_dll_directory(d)
            except Exception:
                pass


def enable_dpi():
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


class LiveShell(object):
    """宿主窗口 + SDK 会话。线程模型：主线程跑消息泵，工作线程发 SDK 命令。"""

    WM_QUIT = 0x0012
    WM_APP_SNAP = 0x0400 + 200

    def __init__(self, password='', max_frames=0, verbose=True):
        self.password = password or ''
        self.max_frames = max_frames
        self.verbose = verbose
        self.events = []
        self.frames = 0
        self.last_png = None
        self.login_ok = False
        self._stop = False
        self._ready = threading.Event()

        enable_dpi()
        add_dll_dirs()
        for k in ('log', 'dump', 'vmcache', 'frames'):
            os.makedirs(os.path.join(BASE, k), exist_ok=True)
        os.makedirs(OUT_FRAMES, exist_ok=True)

        self._make_window()
        self._bind_sdk()

    # ---------- 窗口 ----------
    def _make_window(self):
        u = self.u = ctypes.windll.user32
        k32 = self.k32 = ctypes.windll.kernel32

        WC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT,
                                ctypes.c_size_t, ctypes.c_ssize_t)

        def _wp(h, m, w, l):
            try:
                if m == 0x0084:                      # WM_NCHITTEST -> 可拖动
                    return 2
                return u.DefWindowProcW(h, m, ctypes.c_size_t(w), ctypes.c_ssize_t(l))
            except Exception:
                return 0

        self._wp = WC(_wp)

        class WNDCLASS(ctypes.Structure):
            _fields_ = [('style', wintypes.UINT), ('lpfnWndProc', ctypes.c_void_p),
                        ('cbClsExtra', ctypes.c_int), ('cbWndExtra', ctypes.c_int),
                        ('hInstance', wintypes.HINSTANCE), ('hIcon', wintypes.HANDLE),
                        ('hCursor', wintypes.HANDLE), ('hbrBackground', wintypes.HANDLE),
                        ('lpszMenuName', wintypes.LPCWSTR), ('lpszClassName', wintypes.LPCWSTR)]

        hinst = k32.GetModuleHandleW(None)
        cls = 'PipSdkLiveHost'
        wc = WNDCLASS(0, ctypes.cast(self._wp, ctypes.c_void_p), 0, 0, hinst,
                      None, None, u.GetSysColorBrush(15), None, cls)
        u.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASS)]
        u.RegisterClassW.restype = wintypes.ATOM
        u.RegisterClassW(ctypes.byref(wc))

        u.CreateWindowExW.restype = wintypes.HWND
        u.CreateWindowExW.argtypes = [
            wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, ctypes.c_void_p]
        self.hwnd = u.CreateWindowExW(0, cls, '隔离虚拟桌面 · pip_sdk 实例', 0x00CF0000,
                                      100, 100, W, H, None, None, hinst, None)
        if not self.hwnd:
            raise ctypes.WinError(ctypes.get_last_error())
        u.ShowWindow(self.hwnd, 5)
        u.UpdateWindow(self.hwnd)

    # ---------- SDK ----------
    def _bind_sdk(self):
        self.lib = lib = ctypes.WinDLL(SDK)
        lib.PipSdk_GetVersion.restype = ctypes.c_char_p
        lib.PipSdk_GetVersion.argtypes = []
        lib.PipSdk_InitializeSystemEnvironment.restype = ctypes.c_ubyte
        lib.PipSdk_InitializeSystemEnvironment.argtypes = [ctypes.POINTER(ctypes.c_uint)]
        lib.PipSdk_Initialize.restype = ctypes.c_ubyte
        lib.PipSdk_Initialize.argtypes = [ctypes.c_char_p] * 4 + [ctypes.c_ubyte]
        lib.PipSdk_CreateShadowSession.restype = ctypes.c_ubyte
        lib.PipSdk_CreateShadowSession.argtypes = (
            [wintypes.HWND] + [ctypes.c_uint] * 6 +
            [ctypes.c_ubyte, ctypes.c_char_p, ctypes.c_ubyte])
        lib.PipSdk_SetShadowSessionVisible.restype = ctypes.c_ubyte
        lib.PipSdk_SetShadowSessionVisible.argtypes = [ctypes.c_ubyte]
        lib.PipSdk_SetShadowSessionRect.restype = ctypes.c_ubyte
        lib.PipSdk_SetShadowSessionRect.argtypes = [ctypes.c_int] * 4
        lib.PipSdk_SetShadowSessionDisplaySettings.restype = ctypes.c_ubyte
        # ABI 实锤（2026-12-10 反汇编 + SDK 日志）：6 个 int —
        #   (x, y, width, height, display_width, display_height)
        lib.PipSdk_SetShadowSessionDisplaySettings.argtypes = [ctypes.c_int] * 6
        lib.PipSdk_SetVirtualCursorPath.restype = ctypes.c_ubyte
        lib.PipSdk_SetVirtualCursorPath.argtypes = [ctypes.c_char_p]
        lib.PipSdk_TakeSnapshot.restype = ctypes.c_void_p
        lib.PipSdk_TakeSnapshot.argtypes = [ctypes.POINTER(ctypes.c_void_p),
                                            ctypes.POINTER(ctypes.c_size_t), ctypes.c_uint]
        lib.PipSdk_FreeMemory.restype = None
        lib.PipSdk_FreeMemory.argtypes = [ctypes.c_void_p]
        lib.PipSdk_DestroyShadowSession.restype = ctypes.c_ubyte
        lib.PipSdk_DestroyShadowSession.argtypes = []
        lib.PipSdk_Uninitialize.restype = ctypes.c_ubyte
        lib.PipSdk_Uninitialize.argtypes = []
        lib.PipSdk_SetLogCallback.restype = None
        lib.PipSdk_SetLogCallback.argtypes = [ctypes.c_void_p]
        lib.PipSdk_SetEventCallback.restype = None
        lib.PipSdk_SetEventCallback.argtypes = [ctypes.c_void_p]
        # 真 ABI（2026-12-08 由 pip_sdk 自己的日志实锤，见
        #   live/run/log/pip_sdk/pip_sdk_*.log "enter with args {...}"）：
        #   SendKeyboardEvent(ubyte virtual_key, ubyte modifier)
        #   SendKeyStroke(char* buf, u64 size)          —— 键序列描述串
        #   SendText(char* text)
        #   SendMouseMoveEvent(double x, double y)      —— 坐标是 double！
        #   SendMouseClickEvent(uint button, uint modifier, uint action,
        #                       double x, double y)
        # 返回值是指向 result 结构的指针（低字节=category，0=success），
        # 这里统一读 u64；成败看日志 "success=true/false"。
        lib.PipSdk_SendKeyboardEvent.restype = ctypes.c_uint64
        lib.PipSdk_SendKeyboardEvent.argtypes = [ctypes.c_ubyte, ctypes.c_ubyte]
        lib.PipSdk_SendKeyStroke.restype = ctypes.c_uint64
        lib.PipSdk_SendKeyStroke.argtypes = [ctypes.c_char_p, ctypes.c_uint64]
        lib.PipSdk_SendText.restype = ctypes.c_uint64
        lib.PipSdk_SendText.argtypes = [ctypes.c_char_p]
        lib.PipSdk_SendMouseMoveEvent.restype = ctypes.c_uint64
        lib.PipSdk_SendMouseMoveEvent.argtypes = [ctypes.c_double, ctypes.c_double]
        lib.PipSdk_SendMouseClickEvent.restype = ctypes.c_uint64
        lib.PipSdk_SendMouseClickEvent.argtypes = [ctypes.c_uint, ctypes.c_uint,
                                                   ctypes.c_uint,
                                                   ctypes.c_double, ctypes.c_double]
        lib.PipSdk_SendMouseSingleEvent.restype = ctypes.c_uint64
        lib.PipSdk_SendMouseSingleEvent.argtypes = [ctypes.c_uint, ctypes.c_uint,
                                                     ctypes.c_uint,
                                                     ctypes.c_double, ctypes.c_double]
        lib.PipSdk_SendMouseWheelEvent.restype = ctypes.c_uint64
        lib.PipSdk_SendMouseWheelEvent.argtypes = [ctypes.c_int, ctypes.c_int,
                                                    ctypes.c_int,
                                                    ctypes.c_double, ctypes.c_double]
        lib.PipSdk_VerifyCurrentUserPassword.restype = ctypes.c_char_p
        lib.PipSdk_VerifyCurrentUserPassword.argtypes = [ctypes.c_char_p,
                                                        ctypes.POINTER(ctypes.c_ubyte)]

        self._LOGCB = ctypes.WINFUNCTYPE(None, ctypes.c_char_p)
        self._EVCB = ctypes.WINFUNCTYPE(None, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_void_p)

        log_cb = self._LOGCB(lambda line: self._on_log(line))
        ev_cb = self._EVCB(lambda n, d, x: self._on_event(n, d, x))
        self._keep = (log_cb, ev_cb)
        lib.PipSdk_SetLogCallback(ctypes.cast(log_cb, ctypes.c_void_p))
        lib.PipSdk_SetEventCallback(ctypes.cast(ev_cb, ctypes.c_void_p))

    def _on_log(self, line):
        s = (line or b'').decode('utf-8', 'replace')
        if self.verbose and any(k in s for k in ('error', 'failed', 'Shadow', 'RDP')):
            print('  [log]', s[:200], flush=True)

    def _on_event(self, name, data, extra):
        n = (name or b'').decode('utf-8', 'replace')
        self.events.append(n)
        print('  [EVENT]', n, flush=True)
        if 'LoginCompleted' in n:
            self.login_ok = True
        if 'PasswordRequest' in n:
            self._ready.set()

    # ---------- 工作线程 ----------
    def _init_sdk(self):
        lib = self.lib
        err = ctypes.c_uint(0)
        lib.PipSdk_InitializeSystemEnvironment(ctypes.byref(err))
        r = lib.PipSdk_Initialize(APP.encode(),
                                  os.path.join(BASE, 'log').encode(),
                                  os.path.join(BASE, 'dump').encode(),
                                  os.path.join(BASE, 'vmcache').encode(), 1)
        if r != 0:
            print('!! PipSdk_Initialize 失败 r=%d（检查 pip_module_dir 是否指向 app 目录）' % r)
            return False
        time.sleep(1.5)
        if os.path.exists(CURSOR):
            lib.PipSdk_SetVirtualCursorPath(CURSOR.encode())
        return True

    def _snap(self, tag):
        lib = self.lib
        buf = ctypes.c_void_p()
        sz = ctypes.c_size_t()
        p = lib.PipSdk_TakeSnapshot(ctypes.byref(buf), ctypes.byref(sz), 0)
        ptr = buf.value or p
        if not ptr or not sz.value:
            return 0
        data = ctypes.string_at(ptr, sz.value)
        lib.PipSdk_FreeMemory(buf if buf.value else p)
        kind = ('png' if data[:8] == b'\x89PNG\r\n\x1a\n'
                else ('jpeg' if data[:2] == b'\xff\xd8' else 'raw'))
        ext = 'png' if kind == 'png' else 'bin'
        path = os.path.join(OUT_FRAMES, '%s_%03d_%d.%s' % (tag, self.frames, sz.value, ext))
        with open(path, 'wb') as f:
            f.write(data)
        self.last_png = path
        self.frames += 1
        return sz.value

    def _worker(self):
        if not self._init_sdk():
            self.u.PostMessageW(self.hwnd, self.WM_QUIT, 0, 0)
            return

        lib = self.lib
        print('>>> CreateShadowSession pw=%s' % ('yes' if self.password else 'no'), flush=True)
        rc = lib.PipSdk_CreateShadowSession(
            self.hwnd, 0, 0, W, H, DW, DH,
            1,
            self.password.encode() if self.password else None,
            0 if self.password else 1)
        print('    ret =', rc, flush=True)

        deadline = time.time() + 600
        while time.time() < deadline and not self._stop:
            time.sleep(1.0)
            n = self._snap('t')
            if n and self.verbose:
                print('    帧 %d  %d B' % (self.frames, n), flush=True)
            if self.login_ok:
                lib.PipSdk_SetShadowSessionVisible(1)
                lib.PipSdk_SetShadowSessionRect(0, 0, W, H)
                print('*** 已进入隔离桌面 ***', flush=True)
            if self.max_frames and self.frames >= self.max_frames:
                break
            if 'PasswordRequest' in self.events and not self.password:
                # 到密码关口：继续抓帧（占位图）但不无限等
                if time.time() > deadline - 580:
                    print('*** 停在密码关口（与宿主应用一致）***', flush=True)
                    if self.max_frames:
                        break

        print('>>> DestroyShadowSession', flush=True)
        lib.PipSdk_DestroyShadowSession()
        lib.PipSdk_Uninitialize()
        self.u.PostMessageW(self.hwnd, self.WM_QUIT, 0, 0)

    # ---------- 公开 ----------
    def run(self):
        t = threading.Thread(target=self._worker, daemon=True)
        t.start()
        u = self.u
        u.GetMessageW.restype = ctypes.c_int
        u.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND,
                                  wintypes.UINT, wintypes.UINT]
        u.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
        u.DispatchMessageW.restype = ctypes.c_ssize_t
        u.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
        u.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT,
                                   ctypes.c_size_t, ctypes.c_ssize_t]
        msg = wintypes.MSG()
        while u.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == 0x0100 and msg.wParam == 0x1B:      # Esc
                self._stop = True
                break
            u.TranslateMessage(ctypes.byref(msg))
            u.DispatchMessageW(ctypes.byref(msg))
        t.join(timeout=15)
        return dict(frames=self.frames, login=self.login_ok, events=self.events,
                    last=self.last_png)


def read_password(arg, use_stdin):
    """三种取密码方式，按优先级：
       1) --password-stdin  ：从标准输入读一行（不进 shell 历史/进程列表）
       2) 位置参数           ：直接写在命令行（会进历史，仅图省事）
       3) 环境变量 PIP_PWD   ：父进程传进来，子进程用完即丢
    """
    # 优先级：stdin > 命令行 > 环境变量 > 本地凭据文件
    if use_stdin:
        return sys.stdin.readline().strip()
    if arg:
        return arg
    env = os.environ.get('PIP_PWD', '')
    if env:
        return env
    cred = os.path.join(BASE, 'credential.txt')
    if os.path.exists(cred):
        with open(cred, encoding='utf-8') as f:
            return f.read().strip()
    return ''


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('password', nargs='?', default='')
    ap.add_argument('--password-stdin', action='store_true',
                    help='从 stdin 读密码（推荐，不进历史）')
    ap.add_argument('--frames', type=int, default=0, help='抓够 N 帧后自动退出')
    ap.add_argument('--quiet', action='store_true')
    a = ap.parse_args()

    pwd = read_password(a.password, a.password_stdin)
    if pwd:
        print('（已接收密码，长度 %d，不显示内容）' % len(pwd))

    sh = LiveShell(password=pwd, max_frames=a.frames, verbose=not a.quiet)
    res = sh.run()
    print('\n=== 结果 ===')
    print('  帧数 :', res['frames'])
    print('  登录 :', res['login'])
    print('  事件 :', res['events'])
    if res['last']:
        print('  末帧 :', res['last'])
    return 0 if res['frames'] else 1


if __name__ == '__main__':
    sys.exit(main())
