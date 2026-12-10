"""pip_vd_verify.py — 隔离虚拟桌面复刻的确定性验证 + 截图取证

流程（自包含、无人值守）：
  1. 起复刻宿主窗口（900x506，保持 16:9 最大化画面）
  2. 等 session_ready（真隔离子会话登录完成）
  3. 分步触发 agent 输入：初始画面 → 光标移动 → 点击 → Win 键(开始菜单) → 打字
     每步之间抓宿主窗截图（screen BitBlt，含 pip_main 的 RDP 弹窗与虚拟光标叠层）
  4. 截图落盘 evidence/.../live/vd_replica/verify_*.png

用法：
  python pip_vd_verify.py            # 全套验证
  python pip_vd_verify.py --size 1280 720
"""
import argparse
import ctypes
import os
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import pip_capture as C                                      # noqa: E402
import pip_vd_replica as R                                  # noqa: E402

# pip_capture 的 import 会把 CreateDIBSection.argtypes 重新绑到它自己的
# BITMAPINFO（污染 pip_style_clone）；复刻件里已放宽过，这里再放一次保序。
for _fn in ('CreateDIBSection',):
    getattr(ctypes.windll.gdi32, _fn).argtypes = [ctypes.c_void_p] * 6
    getattr(ctypes.windll.gdi32, _fn).restype = ctypes.c_void_p

OUT = os.path.join(R.L.BASE, 'vd_replica')
os.makedirs(OUT, exist_ok=True)


def shoot(sh, name):
    path = os.path.join(OUT, 'verify_%s.png' % name)
    try:
        from PIL import Image
        ok, rgb = C.grab_window(sh.hwnd)
        if not ok or rgb is None:
            print('!! 截图 %s grab_window ok=%s' % (name, ok), flush=True)
            return
        img = Image.fromarray(rgb)
        img.save(path)
        print('*** 截图 %s -> %s (%dx%d)' % (name, os.path.basename(path),
                                             img.width, img.height), flush=True)
    except Exception as e:
        print('!! 截图 %s 失败: %s' % (name, e), flush=True)


def capture_flow(sh):
    # 等会话登录 + 画面就位
    if not sh.session_ready.wait(120):
        print('!! 120s 未登录，验证中止', flush=True)
        sh._stop = True
        return
    time.sleep(1.0)
    shoot(sh, '0_initial_view')
    print('view rect =', sh.view, ' popup =', sh.popup_list, flush=True)

    # 1) 光标移动（虚拟光标叠层应出现并跟随）
    sh.cmds.put(('move_anim', 200.0, 200.0))
    time.sleep(1.4)
    sh.cmds.put(('move_anim', 1500.0, 900.0))
    time.sleep(1.4)
    shoot(sh, '1_cursor_moved')

    # 2) 点击（虚拟光标点击波纹）
    sh.cmds.put(('move_anim', 960.0, 540.0))
    time.sleep(1.2)
    sh.cmds.put(('click', 0, 960.0, 540.0))
    time.sleep(0.35)
    shoot(sh, '2_click_ripple')
    time.sleep(1.2)

    # 3) Win 键 down+up → 开始菜单（键鼠注入到隔离桌面的铁证）
    sh.cmds.put(('key', 0x5B, True))
    time.sleep(0.08)
    sh.cmds.put(('key', 0x5B, False))
    time.sleep(1.8)
    shoot(sh, '3_win_startmenu')

    # 4) 打字（开始菜单搜索框）
    sh.cmds.put(('text', 'hello'))
    time.sleep(0.3)
    shoot(sh, '4_typed')
    time.sleep(1.5)

    # 5) Esc 关开始菜单
    sh.cmds.put(('key', 0x1B, True))
    time.sleep(0.08)
    sh.cmds.put(('key', 0x1B, False))
    time.sleep(1.0)
    shoot(sh, '5_esc_closed')

    # 6) 缩放联动：改窗口大小验证 letterbox（desktop 版面固定尺寸，跳过）
    if sh.chrome_mode != 'desktop':
        for w, h, tag in ((1280, 720, '6_resize_wide'), (736, 414, '7_resize_default')):
            sh.u.SetWindowPos(sh.hwnd, 0, 120, 100, w, h, 0x0004)   # SWP_NOZORDER
            time.sleep(1.0)
            shoot(sh, tag)
            time.sleep(0.6)

    sh._stop = True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--size', nargs=2, type=int, default=(900, 506))
    ap.add_argument('--chrome', choices=('aspect', 'fixed', 'desktop'), default='aspect')
    a = ap.parse_args()
    if a.chrome == 'fixed' and tuple(a.size) == (900, 506):
        a.size = (340, 191)
    if a.chrome == 'desktop':
        a.size = (736, 414)
    pwd = R.L.read_password('', False)
    sh = R.VdReplica(size=tuple(a.size), agent_demo=False, password=pwd,
                     chrome=a.chrome)
    threading.Thread(target=capture_flow, args=(sh,), daemon=True).start()
    res = sh.run()
    print('\n=== 验证结束 ===')
    print('  view  :', res['view'])
    print('  popup :', res['popup'])
    print('  events:', res['events'])
    print('  截图目录:', OUT)
    return 0


if __name__ == '__main__':
    sys.exit(main())
