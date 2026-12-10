# -*- coding: utf-8 -*-
"""宿主应用 GCU (General Computer Use) 电脑操作引擎 - 独立运行封装（无需宿主本体）

逆向结论（2026-12-09，二进制反编译 + @aha-kit 官方 TS 契约交叉验证）：
  aha_cua.dll 是引擎宿主，`aha_cua_call_tool(obj, method, params_json)` 是唯一高层入口，
  内部路由到 gcu_runtime.dll（Node 插件封装 @aha-kit/aha-gcu-api + aha-gcu-worker）。
  宿主本体 AI 操作电脑即走此链（不是 pip_sdk 的 SendMouse*，那是 pip 复用画面的低层注入）。

真实 ABI（Ghidra 反编译，非猜测）：
  aha_cua_create_tool_call_obj(void) -> void*          # 无参
  aha_cua_call_tool(obj, char* method, char* params) -> char*  # 3 参，结果需 free_string
  aha_cua_free_string(char*)
  aha_cua_destroy_tool_call_obj(void*)

关键坑：
  - call(method, **params)，不是 call(method, dict)（否则报 "2 positional but 3 given"）
  - gcu.execute 在 Windows 上报 "unknown method"：Python 执行被禁（macOS only）
  - app.* 结构化操作需先 gcu.get_app(target, window_id) 拿 app_handle
"""
import ctypes
import json
import uuid

DEFAULT_DLL = os.environ.get('AHA_CUA_DLL',
    os.path.join(os.environ.get('VD_APP', r'F:\宿主应用\the host application\app'),
                 'sdks', 'aha_cua', 'aha_cua.dll'))


class Gcu:
    def __init__(self, dll_path=DEFAULT_DLL):
        self.lib = ctypes.WinDLL(dll_path)
        # 真实签名（反编译：void aha_cua_create_tool_call_obj(void)）
        self.lib.aha_cua_create_tool_call_obj.restype = ctypes.c_void_p
        self.lib.aha_cua_create_tool_call_obj.argtypes = []
        # 真实签名：void* aha_cua_call_tool(obj, char* method, char* params)
        self.lib.aha_cua_call_tool.restype = ctypes.c_void_p
        self.lib.aha_cua_call_tool.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p]
        self.lib.aha_cua_free_string.argtypes = [ctypes.c_void_p]
        self.lib.aha_cua_destroy_tool_call_obj.argtypes = [ctypes.c_void_p]
        self._obj = self.lib.aha_cua_create_tool_call_obj()

    # ---------- 低层 ----------
    def call(self, method, **params):
        """高层调用：call('gcu.list_apps') / call('app.type_text', **p)"""
        params.setdefault('trace_id', str(uuid.uuid4()))
        res = self.lib.aha_cua_call_tool(
            self._obj, method.encode('utf-8'), json.dumps(params).encode('utf-8'))
        if not res:
            return {'ok': False, 'error': {'message': 'NULL result'}}
        s = ctypes.string_at(res).decode('utf-8', 'ignore')
        self.lib.aha_cua_free_string(res)
        try:
            return json.loads(s)
        except Exception:
            return {'raw': s}

    def close(self):
        if getattr(self, '_obj', None):
            self.lib.aha_cua_destroy_tool_call_obj(self._obj)
            self._obj = None

    # ---------- 顶层 facade（对齐 GcuApi 契约） ----------
    def list_apps(self):
        """gcu.list_apps → [{id, displayName, isRunning, paths}]（官方 AppInfo 形态）"""
        return self.call('gcu.list_apps')

    def list_app(self):
        """app.list_app → {apps:[{app_id, name, pid}]}（进程级，含 pid）"""
        return self.call('app.list_app')

    def list_windows(self, app):
        """gcu.list_windows(app) → [{id, app, pid, title, is_focused, is_minimized}]"""
        return self.call('gcu.list_windows', app=app)

    def get_app(self, target, window_id=None):
        """gcu.get_app(target, window_id) → app_handle（后续 gcu.app.* 用）"""
        p = {'target': target}
        if window_id is not None:
            p['window_id'] = window_id
        return self.call('gcu.get_app', **p)

    def launch_app(self, app):
        """gcu.launch_app / app.launch → 启动应用"""
        return self.call('app.launch', app_id=app)

    def switch_desktop(self, mode='pip'):
        """DesktopMode: 'pip' | 'main'（PiP / 主桌面切换）"""
        return self.call('gcu.switch_desktop', mode=mode)

    # ---------- 主桌面控制（层1 app.*，pid 字符串数字，实测可用） ----------
    def main_get_state(self, pid, screenshot=False, **kw):
        """app.get_app_state(pid) → UIA 元素树 + focused_element_index
        pid 为字符串数字（'35632'），先调用会缓存快照供 click_app 使用。"""
        p = {'pid': str(pid), 'screenshot': screenshot}
        p.update(kw)
        return self.call('app.get_app_state', **p)

    def main_click(self, pid, element_index=None, x=None, y=None, **kw):
        """app.click_app：元素索引点击（需先 main_get_state 缓存快照）"""
        p = {'pid': str(pid)}
        if element_index is not None:
            p['element_index'] = element_index
        elif x is not None:
            p['x'], p['y'] = x, y
        p.update(kw)
        return self.call('app.click_app', **p)

    def main_type(self, pid, text, **kw):
        return self.call('app.type_text', pid=str(pid), text=text, **kw)

    def main_press_key(self, pid, key, **kw):
        return self.call('app.press_key', pid=str(pid), key=key, **kw)

    def main_scroll(self, pid, direction='down', distance=1, element_index=None, **kw):
        p = {'pid': str(pid), 'direction': direction, 'distance': distance}
        if element_index is not None:
            p['element_index'] = element_index
        p.update(kw)
        return self.call('app.scroll', **p)

    def main_set_value(self, pid, element_index, value, **kw):
        return self.call('app.set_value', pid=str(pid), element_index=element_index, value=value, **kw)

    def main_select_text(self, pid, element_index, text, selection_type='text', **kw):
        return self.call('app.select_text', pid=str(pid), element_index=element_index,
                         text=text, selection_type=selection_type, **kw)

    def main_drag(self, pid, from_pt, to_pt, **kw):
        return self.call('app.drag_on_app', pid=str(pid), from_=from_pt, to=to_pt, **kw)

    def main_terminate(self, pid):
        """app.terminate：pid 是 number（不是字符串）"""
        return self.call('app.terminate', pid=int(pid))

    def main_is_running(self, pid):
        return self.call('app.is_running', pid=int(pid))

    # ---------- 结构化 gcu.app.*（需先 get_app 拿 handle） ----------
    def app_get_state(self, app_handle, screenshot=False, **kw):
        p = {'app_handle': app_handle, 'screenshot': screenshot}
        p.update(kw)
        return self.call('gcu.app.get_state', **p)

    def app_click(self, app_handle, target, mouse_button='left', click_count=1, **kw):
        """target = ElementIndex(int) | Point[x,y]（0-1000 归一化）"""
        p = {'app_handle': app_handle, 'target': target,
             'mouse_button': mouse_button, 'click_count': click_count}
        p.update(kw)
        return self.call('gcu.app.click', **p)

    def app_type_text(self, app_handle, text, **kw):
        return self.call('gcu.app.type_text', app_handle=app_handle, text=text, **kw)

    def app_press_key(self, app_handle, key, **kw):
        return self.call('gcu.app.press_key', app_handle=app_handle, key=key, **kw)

    def app_scroll(self, app_handle, target, direction='down', distance=1, **kw):
        p = {'app_handle': app_handle, 'target': target,
             'direction': direction, 'distance': distance}
        p.update(kw)
        return self.call('gcu.app.scroll', **p)

    def app_drag(self, app_handle, from_pt, to_pt, **kw):
        return self.call('gcu.app.drag', app_handle=app_handle, from_=from_pt, to=to_pt, **kw)

    def app_set_value(self, app_handle, element_index, value, **kw):
        return self.call('gcu.app.set_value', app_handle=app_handle,
                         element_index=element_index, value=value, **kw)

    def app_select_text(self, app_handle, element_index, selection_type='text', **kw):
        return self.call('gcu.app.select_text', app_handle=app_handle,
                         element_index=element_index, selection_type=selection_type, **kw)

    # ---------- 低层输入（直接方法名，无 app_handle 前置） ----------
    def press_key(self, app_id, key, **kw):
        return self.call('app.press_key', app_id=app_id, key=key, **kw)

    def mouse_move(self, x, y):
        return self.call('mouse.move', x=x, y=y)

    def keyboard_type(self, text):
        return self.call('keyboard.type', text=text)

    def screenshot_screen(self):
        """screenshot.screen → {origin_width, origin_height} + base64 PNG"""
        return self.call('screenshot.screen')

    def window_list(self):
        return self.call('window.list')

    def window_active(self):
        return self.call('window.active')


if __name__ == '__main__':
    g = Gcu()
    print('version-obj:', hex(g._obj or 0))
    r = g.list_app()
    print(json.dumps(r, ensure_ascii=False)[:1200])
    g.close()
