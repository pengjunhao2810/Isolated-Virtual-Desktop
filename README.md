# Isolated Virtual Desktop — 隔离虚拟桌面 1:1 复刻 + GCU 电脑操作引擎

> 逆向 the host application vendor「宿主应用」桌面版 AI 操控电脑（Computer Use）时得到的
> **真隔离 Windows 子会话虚拟桌面**，用 Python + Win32 完整复刻：
> 真隔离、真会话、真 RDP 回流，外加一个可以脱离宿主本体独立运行的
> **GCU 电脑操作引擎封装**。

> ⚠️ **法律与用途声明**：本项目仅用于**安全研究 / 学习 / 逆向工程教学**。
> 仓库**不包含任何宿主应用二进制文件、代码或素材**——所有 DLL、图片、
> 协议资源均来自你自己机器上安装的宿主客户端。使用本项目请遵守宿主应用的用户协议
> 与相关法律法规，不要用于任何未授权用途。作者与本项目不对使用后果负责。

---

## 1. 这是什么

宿主桌面客户端的「AI 操作电脑」在 Windows 上是这样实现的（逆向结论）：

```
宿主应用主进程 (Electron)
  └─ pip_main.exe（会话宿主，多进程）
       ├─ pip_sdk.dll ── IPC 命名管道 ──► pip_main
       │     └─ Child Session：LogonUser/CreateProcessAsUser 建
       │        Windows 隔离子会话（同用户、密码登录）
       │            └─ 回环 RDP（mstscax / AtlAxWin140 ActiveX）
       │                 └─ RDP 帧回流渲染进宿主 HWND
       ├─ aha_cua.dll ── GCU 电脑操作引擎（agent 用它操控电脑）
       └─ 命名管道（agent 跨进程）
```

本项目把这个机制 **Python 化复刻**成三层：

| 层 | 能力 | 文件 |
|---|---|---|
| 虚拟桌面壳 | 3 种 PiP 外壳 + 真隔离桌面 + 虚拟光标 + agent 输入注入 | `pip_vd_replica.py` |
| SDK 驱动 | `pip_sdk.dll` 全套 C ABI（建会话/输入/剪贴板/建进程/截图） | `pip_sdk_live.py` |
| 输入 ABI | 鼠标/键盘/文本/滚轮/双击/组合键（SDK 日志实锤的参数原型） | `pip_vd_replica.py` |
| 样式复刻 | 光标（蓝白、easeOutQuad、1230ms 点击波纹） | `pip_style_clone.py` |
| 桌面控制台外壳 | 主桌面控制模式版面复刻 | `pip_desktop_clone.py` |
| GCU 引擎 | 脱离宿主本体独立驱动的电脑操作（list_apps/click_app/type_text…） | `gcu.py` |
| 验证 | 三档回归 + desktop 1:1 验证 | `verify_geom.py` / `verify_desktop.py` |

## 2. 环境

- **Windows 10 1809+ / Windows 11**（需要 Child Session 与回环 RDP 能力）
- **已安装宿主桌面客户端**（安装目录默认 `F:\宿主应用\the host application`，可用环境变量改）
- **Python 3.10+**，装依赖：
  ```bat
  pip install -r requirements.txt
  ```
  依赖只有 `pillow`、`numpy`。
- **本机登录密码**：建隔离子会话要用当前 Windows 账号密码登录，二选一
  - 环境变量 `PIP_PWD`
  - 运行目录下 `credential.txt`（只放密码，记得别提交进 git）

> ⚠️ 涉及锁屏的场景（如让宿主应用在锁屏下继续操作）本项目不覆盖，也不建议在
> 未授权的机器上尝试。

## 3. 快速开始

```bat
:: 指向你的宿主应用安装目录（默认 F:\宿主应用\the host application）
set VD_APP=F:\宿主应用\the host application

:: 产物目录（截图/日志/帧），默认放系统临时目录
set VD_BASE=%TEMP%\host-app-pip

:: 三种形态
python pip_vd_replica.py                        :: 默认 aspect 档（736x414，16:9）
python pip_vd_replica.py --chrome fixed         :: 固定悬浮小窗 340x191，右下锚定
python pip_vd_replica.py --chrome desktop       :: 主桌面控制整窗 807x614
```

### 运行参数

| 参数 | 说明 |
|---|---|
| `--chrome aspect\|fixed\|desktop` | PiP 外壳形态 |
| `--size 1280 720` | aspect 档自定义尺寸（16:9 letterbox） |
| `--password <密码>` | 命令行直接传密码（进 git 历史，别这么用） |
| `--snap out.png` | 退出前把隔离桌面截图存下来 |
| `--exec notepad.exe` | 登录后在隔离桌面里启动程序（完整路径） |
| `--agent-demo` | 自动演示：光标移动→点击→Win 键→打字→Esc |
| `--hold` | 保持窗口（配合 `--snap`） |

## 4. 三种形态

- **aspect**：16:9 letterbox 圆角 8，跟随 `WM_SIZE` → `SetShadowSessionRect`
  实时联动，边缘 6px 可缩放；双击边框切 fixed。
- **fixed**：340×191 圆角 12，右下锚定（-16,-16），拖动后吸附 top/bottom
  （inset 16 / threshold 24），右上角关闭 / 展开按钮 26×26。
- **desktop**：**主桌面控制整窗 807×614**（真实宿主应用桌面控制台版面）：
  - 33px 标题栏（蓝灰渐变）+ 左缘 logo + 聊天卡 + 分隔带 + 状态栏 + 日志区
  - 隔离桌面视图嵌在 `(489, 228, 318, 118)`，贴到窗口右缘
  - 动态分辨率：`SetShadowSessionDisplaySettings(x, y, w, h, dw, dh)`
    把会话分辨率设成 pane 的 2 倍（636×236），再由宿主把 RDP 容器摆进
    318×118 的 pane，mstscax 等比缩放（无拉伸）

## 5. 逆向出的 ABI 速查

全部经 pip_sdk.dll 自身日志 / 反汇编实锤，非猜测。

### 5.1 会话

```c
PipSdk_InitializeSystemEnvironment() -> 4
PipSdk_Initialize(app_dir, log_dir, dump_dir, vmcache_dir, 1) -> 0
PipSdk_CreateShadowSession(
    hwnd, x, y, width, height,
    display_width, display_height, visible,
    password, prompt) -> 0
PipSdk_SetShadowSessionRect(x, y, w, h)
PipSdk_SetShadowSessionDisplaySettings(x, y, width, height,
                                       display_width, display_height)
PipSdk_SetShadowSessionVisible(1)
PipSdk_SetVirtualCursorPath(png_path)
PipSdk_DestroyShadowSession()
PipSdk_Uninitialize()
```

事件流：`MainConnected → ShadowSessionConnecting → ShadowSessionConnected →
ShadowSessionLoginCompleted → HelperConnected`

### 5.2 输入注入（坐标是归一化 [0,1]，不是像素！）

```c
PipSdk_SendMouseMoveEvent(double x, double y)
PipSdk_SendMouseClickEvent(uint button, uint modifier, uint action, double x, double y)
    // action=2 表示一次完整 click；button 0=左 2=右
PipSdk_SendKeyboardEvent(ubyte virtual_key, ubyte is_down)   // down/up 必须成对
PipSdk_SendText(char* text)
PipSdk_SendKeyStroke(char* buf, u64 size)
PipSdk_SendMouseWheelEvent(uint type, uint modifier, uint wheel, double x, double y)
```

### 5.3 剪贴板 / 截图 / 建进程

```c
PipSdk_SetClipboardText(char* text)      // UTF-8，不是 wchar
PipSdk_GetClipboardText(char** out)      // 已知怪癖：本环境只回首字符
PipSdk_TakeSnapshot(&buf, &size, 0)      // PNG
PipSdk_CreateProcess(char* app_utf8, char* cmdline_utf8, env,
                     run_as_admin, create_in_vm, &out_pid)
// create_in_vm=1 → 在隔离子会话内启动（走 vm_sdk 通道），返回真实 pid
// app_name 用完整路径（不是 basename），必须先等 HelperConnected
```

### 5.4 GCU 电脑操作引擎

`aha_cua.dll` 是引擎宿主，`aha_cua_call_tool(obj, method, params_json)` 是唯一
高层入口，内部路由到 `gcu_runtime.dll`。宿主本体 AI 操控电脑走的就是这条链
（不是 `pip_sdk` 的低层注入）。

```python
from gcu import Gcu
g = Gcu()                       # 默认 %VD_APP%\sdks\aha_cua\aha_cua.dll
g.list_apps()                   # 列前台窗口
g.list_windows(target)          # 列某 app 的窗口
g.get_app(target)               # 拿 app_handle
g.click_app(target, window_id, x, y, ...)
g.type_text(...)
```

关键坑：`call(method, **params)` 是多参，不是 `call(method, dict)`；
Windows 上 `gcu.execute`（Python 执行）被禁（macOS only）。

## 6. 验证

```bat
python verify_geom.py                       :: aspect/fixed 几何+稳定性数值验证
python verify_desktop.py                    :: desktop 档 1:1 验证（非 pane 区差 0.30%）
python pip_vd_verify.py --chrome fixed      :: 无人值守验证 + 8 张截图
python probe_display_abi.py                 :: DisplaySettings 语义探针
```

`verify_desktop.py` 依赖 `ref/full_ChromeWidg_807x614.png`（真实宿主应用桌面控制窗
截图，**不随仓库分发**）。用 `capture_desktop_ref.py` 自己抓：

```bat
:: 先打开宿主应用 AI 操作电脑，出现虚拟桌面后运行
python capture_desktop_ref.py
```

## 7. 已知怪癖 / 限制

- `GetClipboardText` 在本环境只回首个字符（SDK 本身怪癖）
- `SetShadowSessionDisplaySettings` 之后，`TakeSnapshot` 会 IPC 失败
  （**屏幕显示不受影响**，只是 SDK 抽帧接口抽不到）
- `pipdemo` 的 NULL 密码自动登录现 `FATAL: no login` → 必须用密码
- 锁屏期间的行为不在本项目覆盖范围

## 8. 目录

```
.
├── pip_vd_replica.py      # 虚拟桌面主程序（三档外壳 + 输入 + 光标 + 按钮）
├── pip_sdk_live.py        # pip_sdk.dll 驱动（稳定版会话）
├── pip_style_clone.py     # 蓝白光标 + 点击波纹
├── pip_capture.py         # PrintWindow 抓窗
├── pip_desktop_clone.py   # desktop 档合成版面（备用）
├── win_beauty.py          # DWM 圆角/暗色边框
├── pip_vd_verify.py       # 三档无人值守验证
├── gcu.py                 # GCU 电脑操作引擎（独立运行）
├── make_icon.py           # 生成启动图标
├── verify_geom.py         # 几何/稳定性验证
├── verify_desktop.py      # desktop 1:1 验证
├── probe_display_abi.py   # DisplaySettings 语义探针
├── dis_display_export.py  # 导出反汇编辅助
├── capture_desktop_ref.py # 抓参考截图
├── launcher/              # 桌面快捷方式脚本
└── ref/                   # 参考截图（.gitignore，不入库）
```

## 9. License

本项目代码 MIT（见 `LICENSE`）。宿主客户端的 DLL、素材、协议均为 the host application vendor
所有；仓库不含任何宿主应用二进制或素材，使用请自带宿主应用安装并遵守其用户协议。
