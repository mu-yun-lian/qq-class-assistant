# 看门狗：每 5 分钟检查 OneBot(3001) 与管家面板(8765) 是否在听；不在就重新拉起对应计划任务
$ErrorActionPreference = 'SilentlyContinue'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$logDir = Join-Path $root 'data\logs'
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$log = Join-Path $logDir 'watchdog.log'

function Test-LocalPort([int]$Port) {
  $client = New-Object System.Net.Sockets.TcpClient
  try {
    $task = $client.ConnectAsync('127.0.0.1', $Port)
    if ($task.Wait(1500) -and $client.Connected) { return $true }
  } catch {} finally { $client.Close() }
  return $false
}

$now = Get-Date -Format 'yyyy-MM-dd HH:mm:ss'
if (-not (Test-LocalPort 3001)) {
  Add-Content -Path $log -Value "$now WARN 3001 未监听，重启 NapCatHeadless" -Encoding UTF8
  Start-ScheduledTask -TaskName 'NapCatHeadless'
}
if (-not (Test-LocalPort 8765)) {
  Add-Content -Path $log -Value "$now WARN 8765 未监听，重启 QQClassAssistant" -Encoding UTF8
  Start-ScheduledTask -TaskName 'QQClassAssistant'
}
