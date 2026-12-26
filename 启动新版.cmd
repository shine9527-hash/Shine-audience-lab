@echo off
chcp 65001 >nul
setlocal DisableDelayedExpansion
set "SHINE_ROOT=%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\win_launch.ps1"
exit /b %ERRORLEVEL%
