@echo off
rem 启动 aspect 档（默认 736x414，16:9 隔离桌面）
setlocal
set HERE=%~dp0..
where pythonw >nul 2>nul
if %errorlevel%==0 (
  start "" pythonw "%HERE%\pip_vd_replica.py" --chrome aspect
) else (
  start "" python "%HERE%\pip_vd_replica.py" --chrome aspect
)
endlocal
