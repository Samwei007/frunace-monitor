# 健康检查：接口无响应就重启 FurnaceAPI
# 由计划任务 FurnaceHealthCheck 每 5 分钟调用

$ErrorActionPreference = 'SilentlyContinue'

$Root   = 'D:\hukaijia\code\furnace'
$Nssm   = 'D:\topaz\nssm-2.24\win64\nssm.exe'
$Log    = Join-Path $Root 'data\health-check.log'

function Write-Log($msg) {
    $line = "{0}  {1}" -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $msg
    Add-Content -Path $Log -Value $line -Encoding UTF8
}

# 日志过大就截断
if ((Test-Path $Log) -and (Get-Item $Log).Length -gt 5MB) {
    Remove-Item $Log -Force
}

$ok = $false
for ($i = 1; $i -le 3; $i++) {
    try {
        $r = Invoke-WebRequest -Uri 'http://127.0.0.1:8010/api/health' `
            -UseBasicParsing -TimeoutSec 8
        if ($r.StatusCode -eq 200 -and $r.Content -match '"ok":\s*true') {
            $ok = $true
            break
        }
    } catch {
        Start-Sleep -Seconds 3
    }
}

if ($ok) { exit 0 }

Write-Log "接口连续 3 次无响应，重启 FurnaceAPI"

$svc = Get-Service -Name 'FurnaceAPI' -ErrorAction SilentlyContinue
if ($svc) {
    if ($svc.Status -ne 'Running') {
        Start-Service -Name 'FurnaceAPI' -ErrorAction SilentlyContinue
        Write-Log "服务处于 $($svc.Status)，已尝试启动"
    } else {
        & $Nssm restart 'FurnaceAPI'
        Write-Log "已执行 nssm restart FurnaceAPI"
    }
} else {
    Write-Log "服务 FurnaceAPI 未注册，跳过"
}

Start-Sleep -Seconds 8
try {
    $r = Invoke-WebRequest -Uri 'http://127.0.0.1:8010/api/health' -UseBasicParsing -TimeoutSec 10
    Write-Log "重启后健康检查：$($r.StatusCode)"
} catch {
    Write-Log "重启后仍无响应：$_"
}
