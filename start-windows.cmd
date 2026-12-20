@echo off
chcp 65001 >nul
setlocal
pushd "%~dp0"

echo ==============================================
echo   Shine-audience-lab · AI 观众放映厅 (v0.8.9)
echo ==============================================

set "EXTRA="
if /I "%~1"=="setup" set "EXTRA=--setup"
set "PYCMD="
py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>nul
if not errorlevel 1 (
    set "PYCMD=py -3"
    goto check_ffmpeg
)

python -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>nul
if not errorlevel 1 (
    set "PYCMD=python"
    goto check_ffmpeg
)

where py >nul 2>nul
if not errorlevel 1 goto old_python
where python >nul 2>nul
if not errorlevel 1 goto old_python
goto missing_python

:check_ffmpeg
where ffmpeg >nul 2>nul
if errorlevel 1 goto missing_ffmpeg

where ffprobe >nul 2>nul
if errorlevel 1 goto missing_ffmpeg

echo 正在启动本机服务（默认不联网、无需 API Key）...
echo 浏览器打开后即可拖入你的视频；用完按 Ctrl+C 或关闭本窗口退出。
%PYCMD% -X utf8 -B room.py --open %EXTRA%
if errorlevel 1 pause
popd
exit /b

:missing_python
echo.
echo [第 1 步 · 缺少 Python 3.11+] 这台电脑还没安装 Python 3.11 或以上版本。
echo 也可先双击 room.html 免安装粗估自己的短片。
echo 请任选一种方式安装：
echo   方式 A（推荐）：右键开始菜单打开「终端 / PowerShell」，复制运行：
echo      winget install Python.Python.3.12
echo   方式 B：前往 https://www.python.org/downloads/ 下载安装，
echo           安装首页务必勾选最下方的 "Add python.exe to PATH"。
echo 安装完成后，重新双击本脚本即可。
echo.
pause
popd
exit /b 1

:old_python
echo.
echo [Python 版本过低或命中了系统应用商店占位符] 需要 Python 3.11 或以上版本。
echo 请打开「终端 / PowerShell」运行：
echo   winget install Python.Python.3.12
echo 或前往 https://www.python.org/downloads/ 安装（勾选 Add python.exe to PATH）。
echo 安装完成后关闭并重新双击本脚本即可。
echo.
pause
popd
exit /b 1

:missing_ffmpeg
echo.
echo [第 2 步 · 缺少 FFmpeg / ffprobe] 用来截取你视频的前 2 秒画面和原声。
echo 也可先双击 room.html 免安装粗估自己的短片。
echo 请右键开始菜单打开「终端 / PowerShell」，复制运行这一条命令：
echo   winget install Gyan.FFmpeg
echo 安装完成后，关闭终端并重新双击本脚本即可运行。
echo.
pause
popd
exit /b 1
