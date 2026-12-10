@echo off
rem 启动 desktop 档（主桌面控制整窗 807x614，1:1 真实版面）
setlocal
set HERE=%~dp0..
where pythonw >nul 2>nul
if %errorlevel%==0 (
  start "" pythonw "%HERE%\pip_vd_replica.py" --chrome desktop
) else (
  start "" python "%HERE%\pip_vd_replica.py" --chrome desktop
)
endlocal
