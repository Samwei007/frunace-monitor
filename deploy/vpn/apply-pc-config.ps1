# 在工控机上安装 WireGuard 隧道（需要管理员权限）
#
# 用法：
#   以管理员身份打开 PowerShell，执行：
#   powershell -ExecutionPolicy Bypass -File .\apply-pc-config.ps1 -Config .\out\pc-furnace.conf

param(
    [string]$Config = ".\out\pc-furnace.conf",
    [string]$TunnelName = "furnace"
)

$ErrorActionPreference = "Stop"

function Test-Admin {
    $p = New-Object Security.Principal.WindowsPrincipal(
        [Security.Principal.WindowsIdentity]::GetCurrent())
    return $p.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Get-ServiceName([string]$name) {
    return 'WireGuardTunnel$' + $name
}

if (-not (Test-Admin)) {
    Write-Host "[错误] 需要管理员权限。请右键 PowerShell，选择以管理员身份运行。" -ForegroundColor Red
    exit 1
}

$wg = Join-Path $env:ProgramFiles "WireGuard\wireguard.exe"
if (-not (Test-Path $wg)) {
    Write-Host "[错误] 没找到 WireGuard：$wg" -ForegroundColor Red
    Write-Host "请先安装： winget install --id WireGuard.WireGuard -e" -ForegroundColor Yellow
    Write-Host "或从 https://www.wireguard.com/install/ 下载" -ForegroundColor Yellow
    exit 1
}

$confPath = Resolve-Path $Config -ErrorAction SilentlyContinue
if (-not $confPath) {
    Write-Host "[错误] 找不到配置文件：$Config" -ForegroundColor Red
    exit 1
}

$svcName = Get-ServiceName $TunnelName
Write-Host "配置文件：$confPath"
Write-Host "隧道名称：$TunnelName"

$existing = Get-Service -Name $svcName -ErrorAction SilentlyContinue
if ($existing) {
    Write-Host "已存在同名隧道，先卸载 ..."
    Start-Process -FilePath $wg -ArgumentList '/uninstalltunnelservice', $TunnelName -Wait
    Start-Sleep -Seconds 2
}

Write-Host "安装隧道 ..."
Start-Process -FilePath $wg -ArgumentList '/installtunnelservice', $confPath -Wait
Start-Sleep -Seconds 3

$svc = Get-Service -Name $svcName -ErrorAction SilentlyContinue
if ($svc -and $svc.Status -eq 'Running') {
    Write-Host "[成功] 隧道已启动：$svcName" -ForegroundColor Green
} else {
    Write-Host "[警告] 服务状态：$($svc.Status)" -ForegroundColor Yellow
}

Write-Host ""
Write-Host "本机 VPN 地址："
Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
    Where-Object { $_.IPAddress -like '10.8.0.*' } |
    Select-Object IPAddress, InterfaceAlias | Format-Table -AutoSize

Write-Host "验证方式（在连了 VPN 的机器上）："
Write-Host "  ping 10.8.0.2"
Write-Host "  http://10.8.0.2:5173"
Write-Host ""
Write-Host "卸载隧道："
Write-Host ('  ' + $wg + ' /uninstalltunnelservice ' + $TunnelName)
