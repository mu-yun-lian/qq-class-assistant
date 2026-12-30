# 取消自启并结束管家进程
Unregister-ScheduledTask -TaskName 'QQClassAssistant' -Confirm:$false -ErrorAction SilentlyContinue
[Environment]::SetEnvironmentVariable('NAPCAT_WORKDIR', $null, 'User')
[Environment]::SetEnvironmentVariable('LITELOADERQQNT_PROFILE', $null, 'User')
Get-CimInstance Win32_Process | Where-Object { $_.Name -match '^pythonw?\.exe$' -and $_.CommandLine -match 'app\.main' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Write-Output '已移除计划任务 QQClassAssistant、注入环境变量并结束管家进程。'
