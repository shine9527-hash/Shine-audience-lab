@echo off
chcp 65001 >nul
setlocal
pushd "%~dp0"

echo ==============================================
echo   Shine-audience-lab · 个人赛道校准台 AI 版 (v0.8.9)
echo ==============================================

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

echo 正在启动个人赛道校准台（即将提示隐藏输入临时 Gemini Key，仅存本次进程内存；直接回车可跳过并仅用离线模式）...
echo 提示：也可以直接用 start-windows.cmd，在主界面右上角临时填入 Gemini Key，个人赛道校准台会自动共享。
echo 网页上每条新片联网合评（F1y / HX-F1）仍需你主动勾选同意；用完按 Ctrl+C 退出。
%PYCMD% -X utf8 -B room.py --personal-key --personal --open
if errorlevel 1 pause
popd
exit /b

:missing_python
echo.
echo [第 1 步 · 缺少 Python 3.11+] 请运行 winget install Python.Python.3.12 后重试。
pause
popd
exit /b 1

:old_python
echo.
echo [Python 版本过低] 需要 Python 3.11 或以上版本。
pause
popd
exit /b 1

:missing_ffmpeg
echo.
echo [第 2 步 · 缺少 FFmpeg / ffprobe] 请运行 winget install Gyan.FFmpeg 后重试。
pause
popd
exit /b 1
