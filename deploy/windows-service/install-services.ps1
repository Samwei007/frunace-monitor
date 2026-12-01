# 把烧结炉监控注册成 Windows 服务（NSSM）
# 需要：以管理员身份运行
# 用法：powershell -ExecutionPolicy Bypass -File .\install-services.ps1

#Requires -RunAsAdministrator

# 注意：不能设成 Stop。NSSM 找不到服务时会往 stderr 写 "Can't open service!"，
# 在 Stop 模式下 PowerShell 会把它当成异常抛出，脚本直接中断（第一版就是这么失败的）。
$ErrorActionPreference = 'Continue'

$Root = 'D:\hukaijia\code\furnace'
$NssmExe = 'D:\topaz\nssm-2.24\win64\nssm.exe'
$Py = 'C:\ProgramData\miniconda3\python.exe'
$Pyw = 'C:\ProgramData\miniconda3\pythonw.exe'
$Data = Join-Path $Root 'data'
$LogRotateBytes = 10485760     # 10 MB

$SvcNames = @('FurnaceAPI', 'FurnaceCaddy', 'FurnaceTunnel', 'FurnaceDDNS')
$script:failed = @()

function Say($msg) { Write-Host "  $msg" }

# 调用 nssm，吞掉正常输出和 stderr，只返回退出码
function Nssm {
    param([Parameter(ValueFromRemainingArguments = $true)] $NssmArgs)
    $out = & $NssmExe @NssmArgs 2>&1
    return @{ code = $LASTEXITCODE; out = ($out | Out-String).Trim() }
}

function Test-OurProcess($cmdline) {
    if (-not $cmdline) { return $false }
    return ($cmdline -match 'sinter_api\.py') -or
           ($cmdline -match 'caddy\.exe') -or
           ($cmdline -match 'cloudflared\.exe') -or
           ($cmdline -match 'ddns_watch\.py')
}

Write-Host ""
Write-Host "=== 1. 检查环境 ==="
foreach ($p in @($NssmExe, $Py, $Pyw, (Join-Path $Root 'python\sinter_api.py'))) {
    if (-not (Test-Path $p)) { Write-Host "  缺少 $p" -ForegroundColor Red; exit 1 }
    Say "OK  $p"
}
New-Item -ItemType Directory -Force -Path $Data | Out-Null

Write-Host ""
Write-Host "=== 2. 停止手动启动的进程（释放端口） ==="
$targets = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
    Test-OurProcess $_.CommandLine
}
if (-not $targets) { Say "没有需要停止的进程" }
foreach ($t in $targets) {
    Say "停止 PID $($t.ProcessId)"
    Stop-Process -Id $t.ProcessId -Force -ErrorAction SilentlyContinue
}
Start-Sleep -Seconds 3

Write-Host ""
Write-Host "=== 3. 注册服务 ==="

function Install-Svc {
    param(
        [string]$Name,
        [string]$Exe,
        [string]$Params,
        [string]$WorkDir,
        [string]$OutLog,
        [string]$ErrLog,
        [string]$Depend = ''
    )

    Say "--- $Name"

    # 已存在就先停再删
    $existing = Get-Service -Name $Name -ErrorAction SilentlyContinue
    if ($existing) {
        Say "  已存在，先移除"
        Nssm stop $Name | Out-Null
        Start-Sleep -Milliseconds 800
        Nssm remove $Name confirm | Out-Null
        Start-Sleep -Milliseconds 500
    }

    $r = Nssm install $Name $Exe
    if ($r.code -ne 0) {
        Say "  安装失败：$($r.out)"
        $script:failed += $Name
        return
    }

    Nssm set $Name AppParameters $Params | Out-Null
    Nssm set $Name AppDirectory $WorkDir | Out-Null
    Nssm set $Name AppStdout $OutLog | Out-Null
    Nssm set $Name AppStderr $ErrLog | Out-Null
    Nssm set $Name AppRotateFiles 1 | Out-Null
    Nssm set $Name AppRotateOnline 1 | Out-Null
    Nssm set $Name AppRotateBytes $LogRotateBytes | Out-Null
    Nssm set $Name AppRestartDelay 5000 | Out-Null
    Nssm set $Name AppThrottle 1500 | Out-Null
    Nssm set $Name AppExit Default Restart | Out-Null
    Nssm set $Name Start SERVICE_AUTO_START | Out-Null
    Nssm set $Name DisplayName "烧结炉监控 - $Name" | Out-Null
    if ($Depend) { Nssm set $Name DependOnService $Depend | Out-Null }

    $svc = Get-Service -Name $Name -ErrorAction SilentlyContinue
    if ($svc) { Say "  已注册（$($svc.Status)）" }
    else {
        Say "  注册后仍查不到，标记失败"
        $script:failed += $Name
    }
}

Install-Svc -Name 'FurnaceAPI' `
    -Exe $Py `
    -Params '-u sinter_api.py --port 8010' `
    -WorkDir (Join-Path $Root 'python') `
    -OutLog (Join-Path $Data 'api.log') `
    -ErrLog (Join-Path $Data 'api.err.log')

Install-Svc -Name 'FurnaceCaddy' `
    -Exe (Join-Path $Root 'deploy\caddy\caddy.exe') `
    -Params ('run --config "' + (Join-Path $Root 'deploy\caddy\Caddyfile') + '" --adapter caddyfile') `
    -WorkDir (Join-Path $Root 'deploy\caddy') `
    -OutLog (Join-Path $Data 'caddy.log') `
    -ErrLog (Join-Path $Data 'caddy.err.log')

Install-Svc -Name 'FurnaceTunnel' `
    -Exe (Join-Path $Root 'deploy\cloudflared\cloudflared.exe') `
    -Params ('tunnel --config "' + (Join-Path $Root 'deploy\cloudflared\config.yml') + '" run furnace') `
    -WorkDir (Join-Path $Root 'deploy\cloudflared') `
    -OutLog (Join-Path $Data 'cloudflared.out.log') `
    -ErrLog (Join-Path $Data 'cloudflared.err.log') `
    -Depend 'FurnaceAPI'

Install-Svc -Name 'FurnaceDDNS' `
    -Exe $Pyw `
    -Params 'ddns_watch.py --interval 60' `
    -WorkDir (Join-Path $Root 'python') `
    -OutLog (Join-Path $Data 'ddns.out.log') `
    -ErrLog (Join-Path $Data 'ddns.err.log')

if ($script:failed.Count -gt 0) {
    Write-Host ""
    Write-Host "以下服务注册失败：$($script:failed -join ', ')" -ForegroundColor Red
    Write-Host "可以只装成功的那些，或修正后重跑本脚本。" -ForegroundColor Yellow
}

Write-Host ""
Write-Host "=== 4. 清理旧的启动快捷方式（避免重复启动） ==="
$startup = [Environment]::GetFolderPath('Startup')
foreach ($lnk in @('FurnaceTunnel.lnk', 'FurnaceDDNSWatcher.lnk')) {
    $f = Join-Path $startup $lnk
    if (Test-Path $f) { Remove-Item $f -Force; Say "删除 $lnk" }
}
Say "完成"

Write-Host ""
Write-Host "=== 5. 启动服务 ==="
foreach ($n in $SvcNames) {
    if (-not (Get-Service -Name $n -ErrorAction SilentlyContinue)) { continue }
    Nssm start $n | Out-Null
    Start-Sleep -Milliseconds 1200
    $s = Get-Service -Name $n -ErrorAction SilentlyContinue
    Say ("{0,-15} {1}" -f $n, $s.Status)
}

Write-Host ""
Write-Host "=== 6. 注册健康检查任务（每 5 分钟） ==="
$hc = Join-Path $Root 'deploy\windows-service\health-check.ps1'
$cmd = "powershell.exe -NoProfile -ExecutionPolicy Bypass -File `"$hc`""
schtasks /Delete /TN "FurnaceHealthCheck" /F 2>$null | Out-Null
$r = schtasks /Create /TN "FurnaceHealthCheck" /SC MINUTE /MO 5 /RU SYSTEM /RL HIGHEST /TR $cmd /F 2>&1
if ($LASTEXITCODE -eq 0) { Say "已注册 FurnaceHealthCheck" }
else { Say "注册健康检查任务失败：$r" }

Write-Host ""
Write-Host "=== 7. 验证 ==="
Start-Sleep -Seconds 8
try {
    $resp = Invoke-WebRequest -Uri 'http://127.0.0.1:8010/api/health' -UseBasicParsing -TimeoutSec 10
    Say "接口健康：$($resp.StatusCode)  $($resp.Content)"
} catch {
    Say "接口未响应：$_"
    Write-Host "  看日志：Get-Content $(Join-Path $Data 'api.err.log') -Tail 20" -ForegroundColor Yellow
}

# 兜底：接口仍不通就临时把手动进程拉起来，别让现场断着
$healthy = $false
try {
    $resp = Invoke-WebRequest -Uri 'http://127.0.0.1:8010/api/health' -UseBasicParsing -TimeoutSec 8
    $healthy = ($resp.StatusCode -eq 200)
} catch { $healthy = $false }

if (-not $healthy) {
    Write-Host ""
    Write-Host "接口仍然不通，临时以普通进程方式启动（保证现场可用）" -ForegroundColor Yellow
    Start-Process -FilePath $Py -ArgumentList @('-u','sinter_api.py','--port','8010') `
        -WorkingDirectory (Join-Path $Root 'python') `
        -RedirectStandardOutput (Join-Path $Data 'api.log') `
        -RedirectStandardError (Join-Path $Data 'api.err.log') -WindowStyle Hidden
    Start-Sleep -Seconds 12
    Start-Process -FilePath (Join-Path $Root 'deploy\caddy\caddy.exe') `
        -ArgumentList @('run','--config',(Join-Path $Root 'deploy\caddy\Caddyfile'),'--adapter','caddyfile') `
        -WorkingDirectory (Join-Path $Root 'deploy\caddy') `
        -RedirectStandardOutput (Join-Path $Data 'caddy.log') `
        -RedirectStandardError (Join-Path $Data 'caddy.err.log') -WindowStyle Hidden
    Start-Process -FilePath (Join-Path $Root 'deploy\cloudflared\cloudflared.exe') `
        -ArgumentList @('tunnel','--config',(Join-Path $Root 'deploy\cloudflared\config.yml'),'run','furnace') `
        -WorkingDirectory (Join-Path $Root 'deploy\cloudflared') `
        -RedirectStandardOutput (Join-Path $Data 'cf-out.log') `
        -RedirectStandardError (Join-Path $Data 'cf-err.log') -WindowStyle Hidden
    Start-Process -FilePath $Pyw -ArgumentList @('ddns_watch.py','--interval','60') `
        -WorkingDirectory (Join-Path $Root 'python') -WindowStyle Hidden
    Write-Host "  已临时启动，服务修好后记得停掉这些进程再启动服务" -ForegroundColor Yellow
}

Write-Host ""
Get-Service Furnace* -ErrorAction SilentlyContinue | Format-Table Name, Status, StartType -AutoSize

Write-Host "服务装完后建议重启一次电脑，确认四个服务无需登录即可自动启动。" -ForegroundColor Green
