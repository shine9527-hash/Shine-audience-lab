@echo off
chcp 65001 >nul
setlocal
pushd "%~dp0"

echo ==============================================
echo   可选扩展依赖安装向导 (Shine-audience-lab v0.8.9)
echo ==============================================
echo.
echo 本工具核心版默认仅用 Python 标准库 + FFmpeg，无需安装任何第三方包。
echo 仅当你希望在「个人赛道校准台」启用口播离线声学近邻 (noQ) 或完整四项 (F1y) 时，
echo 才需要安装以下可选 Python 包（戏曲/歌唱实验模式 HX-F1 仅需 google-genai，无需 YAMNet）：
echo   - numpy + onnxruntime（用于本地离线运行 YAMNet 声学向量，0 云端请求）
echo   - google-genai（仅 F1y / HX-F1 需要；若只用离线模式可不装）
echo.
echo 本脚本绝不会静默下载任何模型权重文件。
echo 如需启用 noQ / F1y，安装完依赖后，请另行核对来源与 Apache-2.0 许可并手动下载：
echo   https://huggingface.co/audiomagic/yamnet-onnx
echo   将 yamnet.onnx 放到本目录的 personal-data\yamnet.onnx
echo   程序仅接受 SHA-256 严格等于以下值的权重文件：
echo   d3835ffbbd4a1bb3e777f0ca217b5007907f5171dd5d17c4236b95b2af8f908e
echo.
set /p "ANS=确认要通过 pip 安装 numpy 与 onnxruntime 吗？[y/N] "
if /I not "%ANS%"=="y" (
    echo 已取消安装，未作任何改动。
    pause
    popd
    exit /b 0
)

set "PYCMD="
py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>nul
if not errorlevel 1 set "PYCMD=py -3"
if "%PYCMD%"=="" (
    python -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>nul
    if not errorlevel 1 set "PYCMD=python"
)
if "%PYCMD%"=="" (
    echo 未找到 Python 3.11+，请先安装 Python 后重试。
    pause
    popd
    exit /b 1
)

echo.
echo 正在运行：%PYCMD% -m pip install --upgrade numpy onnxruntime
%PYCMD% -m pip install --upgrade numpy onnxruntime
if errorlevel 1 (
    echo 安装失败，请检查网络或 Python 环境。
    pause
    popd
    exit /b 1
)

echo.
set /p "ANS2=是否同时安装 google-genai>=3.7.0（仅 Gemini 联网 / F1y 需要）？[y/N] "
if /I "%ANS2%"=="y" (
    %PYCMD% -m pip install --upgrade "google-genai>=3.7.0"
)

echo.
echo 正在检查 personal-data\yamnet.onnx ...
if not exist "personal-data" mkdir "personal-data"
%PYCMD% -B -X utf8 -c "import hashlib, pathlib; p=pathlib.Path('personal-data/yamnet.onnx'); exp='d3835ffbbd4a1bb3e777f0ca217b5007907f5171dd5d17c4236b95b2af8f908e'; print('已就绪且 SHA-256 校验通过！' if (p.is_file() and hashlib.sha256(p.read_bytes()).hexdigest()==exp) else '尚未检测到匹配 SHA-256 的 personal-data/yamnet.onnx（请手动下载并放入）。')"
echo.
pause
popd
exit /b 0
