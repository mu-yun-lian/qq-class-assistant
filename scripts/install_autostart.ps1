# 注册登录自启：登录后自动启动 QQ 班级事务管家（pythonw -m app.main）
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$pythonw = (Get-Command pythonw.exe -ErrorAction SilentlyContinue).Source
if (-not $pythonw) { $pythonw = (Get-Command python.exe -ErrorAction Stop).Source }
[Environment]::SetEnvironmentVariable('NAPCAT_WORKDIR', "$root\data\napcat", 'User')
[Environment]::SetEnvironmentVariable('LITELOADERQQNT_PROFILE', "$root\data\liteloader", 'User')
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew -StartWhenAvailable
$t = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
try { $t.Delay = 'PT30S' } catch {}
$a = New-ScheduledTaskAction -Execute $pythonw -Argument '-m app.main' -WorkingDirectory $root
Register-ScheduledTask -TaskName 'QQClassAssistant' -Action $a -Trigger $t -Settings $settings -Principal $principal -Description 'QQ 班级事务管家：只读采集班级群通知、抽取事项、提醒与归档' -Force | Out-Null
Write-Output "已注册计划任务 QQClassAssistant -> $pythonw -m app.main (工作目录 $root)"
