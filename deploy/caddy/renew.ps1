# 证书自动续期 + 重启 Caddy
#
# 由计划任务每周执行一次。lego 在证书剩余 < 30 天时才会真正续期。
# 续期成功后重启 Caddy 让新证书生效。

$ErrorActionPreference = 'Stop'

$dir = "D:\hukaijia\code\furnace\deploy\caddy"
$lego = Join-Path $dir "lego.exe"
$caddy = Join-Path $dir "caddy.exe"
$caddyfile = Join-Path $dir "Caddyfile"
$dataPath = Join-Path $dir "lego-data"
$logFile = "D:\hukaijia\code\furnace\data\cert-renew.log"

function Write-Log($msg) {
    $line = "[{0}] {1}" -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $msg
    Write-Host $line
    Add-Content -Path $logFile -Value $line -Encoding UTF8
}

# 从 ddns.json 读取 DNSPod 凭证，避免明文落盘
$ddnsConf = "D:\hukaijia\code\furnace\python\ddns.json"
$token = $null
try {
    $cfg = Get-Content $ddnsConf -Raw -Encoding UTF8 | ConvertFrom-Json
    $token = $cfg.cloudflare.token
} catch {
    Write-Log "读取 ddns.json 失败: $_"
    exit 1
}
if (-not $token) {
    Write-Log "ddns.json 里没有 cloudflare.token"
    exit 1
}
$env:CF_DNS_API_TOKEN = $token

# 证书到期检查
$crt = Join-Path $dataPath "certificates\matpilot.top.crt"
if (Test-Path $crt) {
    $cert = New-Object System.Security.Cryptography.X509Certificates.X509Certificate2($crt)
    $daysLeft = [math]::Round(($cert.NotAfter - (Get-Date)).TotalDays, 1)
    Write-Log "当前证书到期: $($cert.NotAfter)（剩余 $daysLeft 天）"
}

Write-Log "执行 lego renew ..."
# lego 把日志写到 stderr，用 cmd 包一层避免 PowerShell 误判为错误
$cmdLine = '"' + $lego + '" --accept-tos --email admin@matpilot.top --dns cloudflare' +
    ' --domains matpilot.top --domains www.matpilot.top --domains v6.matpilot.top' +
    ' --path "' + $dataPath + '" renew --days 30 2>&1'
$output = cmd /c $cmdLine
$code = $LASTEXITCODE
foreach ($line in $output) { Write-Log "  $line" }

if ($code -ne 0) {
    Write-Log "续期失败（退出码 $code）"
    exit $code
}

# 判断是否有新证书：比较文件修改时间
$newCrt = Get-Item $crt -ErrorAction SilentlyContinue
$ageMinutes = if ($newCrt) { ((Get-Date) - $newCrt.LastWriteTime).TotalMinutes } else { 9999 }

if ($ageMinutes -lt 10) {
    Write-Log "证书已更新，重启 Caddy ..."
    Get-NetTCPConnection -LocalPort 443 -State Listen -ErrorAction SilentlyContinue |
        ForEach-Object { Stop-Process -Id $_.OwningProcess -Force -ErrorAction SilentlyContinue }
    Start-Sleep -Seconds 2
    Start-Process -FilePath $caddy `
        -ArgumentList @("run", "--config", $caddyfile, "--adapter", "caddyfile") `
        -WorkingDirectory $dir -WindowStyle Hidden
    Start-Sleep -Seconds 3
    Write-Log "Caddy 已重启"
} else {
    Write-Log "证书未到续期时间，无需重启"
}
