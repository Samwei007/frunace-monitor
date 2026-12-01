# 卸载烧结炉监控的 Windows 服务
# 需要：以管理员身份运行

#Requires -RunAsAdministrator

$ErrorActionPreference = 'Continue'
$Nssm = 'D:\topaz\nssm-2.24\win64\nssm.exe'

Write-Host "`n=== 停止并删除服务 ==="
foreach ($n in @('FurnaceTunnel', 'FurnaceDDNS', 'FurnaceCaddy', 'FurnaceAPI')) {
    Write-Host "  $n"
    & $Nssm stop $n 2>$null | Out-Null
    Start-Sleep -Milliseconds 500
    & $Nssm remove $n confirm 2>$null | Out-Null
}

Write-Host "`n=== 删除健康检查任务 ==="
schtasks /Delete /TN "FurnaceHealthCheck" /F 2>$null | Out-Null
Write-Host "  完成"

Write-Host "`n=== 恢复启动快捷方式（可选，回到手工启动方式） ==="
$startup = [Environment]::GetFolderPath('Startup')
$ws = New-Object -ComObject WScript.Shell
$tunnel = $ws.CreateShortcut((Join-Path $startup 'FurnaceTunnel.lnk'))
$tunnel.TargetPath = 'D:\hukaijia\code\furnace\deploy\cloudflared\cloudflared.exe'
$tunnel.Arguments = 'tunnel --config "D:\hukaijia\code\furnace\deploy\cloudflared\config.yml" run furnace'
$tunnel.WorkingDirectory = 'D:\hukaijia\code\furnace\deploy\cloudflared'
$tunnel.WindowStyle = 7
$tunnel.Save()

$ddns = $ws.CreateShortcut((Join-Path $startup 'FurnaceDDNSWatcher.lnk'))
$ddns.TargetPath = 'C:\ProgramData\miniconda3\pythonw.exe'
$ddns.Arguments = '"D:\hukaijia\code\furnace\python\ddns_watch.py" --interval 60'
$ddns.WorkingDirectory = 'D:\hukaijia\code\furnace\python'
$ddns.WindowStyle = 7
$ddns.Save()
Write-Host "  已恢复 FurnaceTunnel.lnk / FurnaceDDNSWatcher.lnk"

Write-Host "`n剩余服务：" 
Get-Service Furnace* -ErrorAction SilentlyContinue | Format-Table Name, Status -AutoSize
Write-Host "注意：后端和 Caddy 现在需要手动启动（或用启动快捷方式）" -ForegroundColor Yellow
