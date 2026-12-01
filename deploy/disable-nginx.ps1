# 彻底禁用 nginx 服务（topaz）
#
# 用法：右键本文件 →「使用 PowerShell 运行」，会弹出 UAC 授权框，同意即可。
#   或管理员 PowerShell：
#   powershell -ExecutionPolicy Bypass -File .\disable-nginx.ps1

$ErrorActionPreference = 'Stop'

# ---- 自动申请管理员权限 ----
$isAdmin = ([Security.Principal.WindowsPrincipal]`
    [Security.Principal.WindowsIdentity]::GetCurrent()
).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)

if (-not $isAdmin) {
    Write-Host "需要管理员权限，正在申请提权（请在弹窗中点击「是」）..." -ForegroundColor Yellow
    try {
        Start-Process -FilePath "powershell.exe" `
            -ArgumentList @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$PSCommandPath`"") `
            -Verb RunAs -Wait
    } catch {
        Write-Host "提权被拒绝，未做任何修改。" -ForegroundColor Red
    }
    exit
}

Write-Host ""
Write-Host "=== 禁用 nginx 服务 ===" -ForegroundColor Cyan

$svc = Get-Service -Name nginx -ErrorAction SilentlyContinue
if (-not $svc) {
    Write-Host "没有找到 nginx 服务，可能已被删除。" -ForegroundColor Yellow
    exit 0
}

Write-Host ("当前状态: {0} / 启动类型: {1}" -f $svc.Status, $svc.StartType)

# 1) 停止
if ($svc.Status -ne 'Stopped') {
    Write-Host "正在停止 ..."
    Stop-Service -Name nginx -Force
    (Get-Service nginx).WaitForStatus('Stopped', '00:00:30')
    Write-Host "  已停止" -ForegroundColor Green
}

# 2) 设为禁用
Write-Host "设置启动类型为 Disabled ..."
Set-Service -Name nginx -StartupType Disabled
Write-Host "  已设置" -ForegroundColor Green

# 3) 验证
Start-Sleep -Seconds 1
$after = Get-Service -Name nginx
Write-Host ""
Write-Host "=== 结果 ===" -ForegroundColor Cyan
Write-Host ("服务状态: {0}" -f $after.Status)
Write-Host ("启动类型: {0}" -f $after.StartType)

$port = Get-NetTCPConnection -LocalPort 80 -State Listen -ErrorAction SilentlyContinue
if ($port) {
    Write-Host "80 端口仍被占用: PID $($port.OwningProcess -join ',')" -ForegroundColor Yellow
} else {
    Write-Host "80 端口已释放" -ForegroundColor Green
}

Write-Host ""
Write-Host "如需恢复：" -ForegroundColor DarkGray
Write-Host "  Set-Service nginx -StartupType Automatic" -ForegroundColor DarkGray
Write-Host "  Start-Service nginx" -ForegroundColor DarkGray
Write-Host ""
Read-Host "按回车关闭"
