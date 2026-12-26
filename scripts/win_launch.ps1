$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$OutputEncoding = [System.Text.UTF8Encoding]::new($false)

$root = if ($env:SHINE_ROOT) { $env:SHINE_ROOT.TrimEnd('\', '/') } else { (Split-Path -Parent $PSScriptRoot) }
Set-Location -LiteralPath $root

function Pause-IfNeeded {
    if ($env:SHINE_NO_PAUSE -ne '1') {
        Write-Host ""
        Read-Host "按回车键关闭窗口" | Out-Null
    }
}

Write-Host "============================================================"
Write-Host "  Shine-audience-lab · 本机 AI 观众实验室"
Write-Host "  网页地址：http://127.0.0.1:8800/"
Write-Host "============================================================"

# 1. If Shine is already running on 127.0.0.1:8800, open browser directly (bypassing system proxies!)
if ($env:SHINE_DRY_RUN -ne '1') {
    try {
        $req = [System.Net.HttpWebRequest]::Create('http://127.0.0.1:8800/')
        $req.Proxy = $null
        $req.Timeout = 2000
        $req.ReadWriteTimeout = 2000
        $resp = $req.GetResponse()
        try {
            $sr = New-Object System.IO.StreamReader($resp.GetResponseStream(), [System.Text.Encoding]::UTF8)
            try {
                $head = $sr.ReadToEnd()
            } finally {
                $sr.Dispose()
            }
            if ([int]$resp.StatusCode -eq 200 -and $head -match 'Shine') {
                Write-Host "检测到本机 Shine 服务已在后台运行，正在直接打开页面..."
                Start-Process "http://127.0.0.1:8800/"
                exit 0
            }
        } finally {
            $resp.Dispose()
        }
    } catch {}
}

# 2. Load saved non-global FFmpeg dir or scan local/parent portable ffmpeg* directories
function Add-FfDirIfValid([string]$dirPath) {
    if ([string]::IsNullOrWhiteSpace($dirPath)) { return }
    $d = $dirPath.Trim()
    if ((Test-Path -LiteralPath (Join-Path $d 'ffmpeg.exe')) -and (Test-Path -LiteralPath (Join-Path $d 'ffprobe.exe'))) {
        if ($env:PATH -notlike "$d;*") {
            $env:PATH = "$d;$env:PATH"
        }
    }
}

$ffHint = Join-Path $root '.shine-ffmpeg-dir.txt'
if (Test-Path -LiteralPath $ffHint) {
    try {
        $savedFf = ([string](Get-Content -LiteralPath $ffHint -Raw -Encoding UTF8)).Trim()
        Add-FfDirIfValid $savedFf
    } catch {}
}

$parentDir = Split-Path -Parent $root
foreach ($scanBase in @($root, $parentDir)) {
    if ($scanBase -and (Test-Path -LiteralPath $scanBase)) {
        Get-ChildItem -LiteralPath $scanBase -Directory -Filter 'ffmpeg*' -ErrorAction SilentlyContinue | ForEach-Object {
            Add-FfDirIfValid (Join-Path $_.FullName 'bin')
            Add-FfDirIfValid $_.FullName
        }
    }
}

# 3. Probe verified Python >= 3.11 in priority order (supports Doubao embedded Python & filters Windows Store stub)
function Test-PyExe([string]$exe, [string[]]$prefixArgs = @()) {
    if ([string]::IsNullOrWhiteSpace($exe)) { return $false }
    try {
        $allArgs = @()
        if ($prefixArgs) { $allArgs += $prefixArgs }
        $allArgs += @('-c', 'import sys; sys.exit(0 if sys.version_info >= (3,11) else 1)')
        & $exe @allArgs *> $null
        return ($LASTEXITCODE -eq 0)
    } catch {
        return $false
    }
}

$pyExe = $null
$pyPrefix = @()

$pyHint = Join-Path $root '.shine-python-path.txt'
if (Test-Path -LiteralPath $pyHint) {
    try {
        $cand = ([string](Get-Content -LiteralPath $pyHint -Raw -Encoding UTF8)).Trim()
        if ($cand -and (Test-Path -LiteralPath $cand) -and (Test-PyExe $cand)) {
            $pyExe = $cand
        }
    } catch {}
}

if (-not $pyExe) {
    foreach ($scanBase in @($root, $parentDir)) {
        if ($pyExe) { break }
        if ($scanBase -and (Test-Path -LiteralPath $scanBase)) {
            $dirs = Get-ChildItem -LiteralPath $scanBase -Directory -Filter 'python*' -ErrorAction SilentlyContinue
            foreach ($d in $dirs) {
                $cand = Join-Path $d.FullName 'python.exe'
                if ((Test-Path -LiteralPath $cand) -and (Test-PyExe $cand)) {
                    $pyExe = $cand
                    break
                }
            }
        }
    }
}

if (-not $pyExe) {
    foreach ($rel in @('.venv\Scripts\python.exe', 'venv\Scripts\python.exe')) {
        $cand = Join-Path $root $rel
        if ((Test-Path -LiteralPath $cand) -and (Test-PyExe $cand)) {
            $pyExe = $cand
            break
        }
    }
}

if (-not $pyExe) {
    if (Test-PyExe 'py' @('-3')) {
        $pyExe = 'py'
        $pyPrefix = @('-3')
    } elseif (Test-PyExe 'python') {
        $pyExe = 'python'
    }
}

if (-not $pyExe) {
    Write-Host ""
    Write-Host "[缺少 Python 3.11+] 未找到可用的 Python 3.11 或以上版本（已自动过滤微软商店占位符）。"
    Write-Host "请在开始菜单右键打开「终端 / PowerShell」复制运行："
    Write-Host "  winget install Python.Python.3.12"
    Write-Host "或前往 https://www.python.org/downloads/ 安装（务必勾选 Add python.exe to PATH）。"
    Write-Host "安装完成后重新双击本文件即可！"
    Pause-IfNeeded
    exit 1
}

# 4. Verify BOTH ffmpeg and ffprobe are available
$missingFf = @()
if (-not (Get-Command 'ffmpeg' -ErrorAction SilentlyContinue)) { $missingFf += 'ffmpeg' }
if (-not (Get-Command 'ffprobe' -ErrorAction SilentlyContinue)) { $missingFf += 'ffprobe' }
if ($missingFf.Count -gt 0) {
    Write-Host ""
    Write-Host ("[缺少 FFmpeg / FFprobe] 用来在本机截取视频前 2 秒/前 5 秒片段（未找到：" + ($missingFf -join '、') + "）。")
    Write-Host "请在「终端 / PowerShell」复制运行："
    Write-Host "  winget install Gyan.FFmpeg"
    Write-Host "安装完成后重新双击本文件即可！"
    Pause-IfNeeded
    exit 1
}

if ($env:SHINE_DRY_RUN -eq '1') {
    Write-Host ("SHINE_DRY_RUN_PY=" + $pyExe)
    exit 0
}

Write-Host "正在启动本机服务（请保持本黑色窗口不要关闭，最小化即可）..."
$roomPy = Join-Path $root 'room.py'
$dbPath = Join-Path $root 'shine-local.sqlite'
$launchArgs = @()
if ($pyPrefix) { $launchArgs += $pyPrefix }
$launchArgs += @('-B', '-X', 'utf8', $roomPy, '--port', '8800', '--open', '--db', $dbPath)
& $pyExe @launchArgs
$code = $LASTEXITCODE
if ($code -ne 0) {
    Pause-IfNeeded
    exit $code
}
exit 0
