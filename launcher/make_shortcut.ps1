# 在桌面创建「隔离虚拟桌面」快捷方式（带图标）
# 用法: powershell -NoProfile -ExecutionPolicy Bypass -File make_shortcut.ps1
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$py  = (Get-Command pythonw -ErrorAction SilentlyContinue).Source
if (-not $py) { $py = (Get-Command python -ErrorAction Stop).Source }

$ico = Join-Path $root 'pip_replica.ico'
if (-not (Test-Path $ico)) {
    & $py (Join-Path $root 'make_icon.py') | Out-Null
}

$desktop = [Environment]::GetFolderPath('Desktop')
$ws = New-Object -ComObject WScript.Shell

$links = @(
    @{ Name = '隔离虚拟桌面';         Args = '--chrome aspect' },
    @{ Name = '隔离虚拟桌面-控制台';  Args = '--chrome desktop' }
)
foreach ($l in $links) {
    $sc = $ws.CreateShortcut((Join-Path $desktop ($l.Name + '.lnk')))
    $sc.TargetPath = $py
    $sc.Arguments = ('"{0}" {1}' -f (Join-Path $root 'pip_vd_replica.py'), $l.Args)
    $sc.IconLocation = "$ico,0"
    $sc.WorkingDirectory = $root
    $sc.Description = '隔离虚拟桌面 1:1 复刻（隔离子会话 + RDP 回流）'
    $sc.Save()
    Write-Host ('已创建: ' + (Join-Path $desktop ($l.Name + '.lnk')))
}
