@echo off
rem 用法: start_napcat_headless.bat 你的QQ号
if "%~1"=="" (
  echo 用法: start_napcat_headless.bat 你的QQ号
  exit /b 1
)
setlocal
set "ROOT=%~dp0.."
set "NAPCAT_WORKDIR=%ROOT%\data\napcat"
set "PYTHONIOENCODING=utf-8"
cd /d "%ROOT%\vendor\NapCatNode"
"%ROOT%\vendor\NapCatNode\node.exe" "%ROOT%\vendor\NapCatNode\index.js" -q %~1 >> "%ROOT%\data\napcat-node.log" 2>&1
exit /b %ERRORLEVEL%
