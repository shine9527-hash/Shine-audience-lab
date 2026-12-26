$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$OutputEncoding = [System.Text.UTF8Encoding]::new($false)

$root = if ($env:SHINE_ROOT) { $env:SHINE_ROOT.TrimEnd('\', '/') } else { (Split-Path -Parent $PSScriptRoot) }
$pidFile = Join-Path $root 'shine-room.pid'

function Pause-IfNeeded {
    if ($env:SHINE_NO_PAUSE -ne '1') {
        Write-Host ""
        Read-Host "按回车键关闭窗口" | Out-Null
    }
}

if (-not (Test-Path -LiteralPath $pidFile)) {
    Write-Host "未检测到运行中的后台 Shine 服务（shine-room.pid 不存在）。"
    Write-Host "如果你是通过小黑框运行的，直接关闭那个黑色窗口即可停止。"
    Pause-IfNeeded
    exit 0
}

$exitCode = 0
try {
    $raw = Get-Content -LiteralPath $pidFile -Raw -Encoding UTF8
    $meta = $raw | ConvertFrom-Json
    $pidVal = [int]$meta.pid
    if ($pidVal -le 0) {
        Remove-Item -LiteralPath $pidFile -Force -ErrorAction SilentlyContinue
        Write-Host "已清理无效的后台服务记录。"
    } else {
        $proc = Get-CimInstance Win32_Process -Filter ("ProcessId=" + $pidVal) -ErrorAction SilentlyContinue
        if ($proc -and ($proc.Name -match 'python') -and ($proc.CommandLine -match 'room\.py')) {
            & taskkill /PID $pidVal /T /F *> $null
            if ($LASTEXITCODE -eq 0) {
                Write-Host ("已停止后台 Shine 服务 (PID=" + $pidVal + ")")
                Remove-Item -LiteralPath $pidFile -Force -ErrorAction SilentlyContinue
            } else {
                Write-Host ("停止服务失败 (PID=" + $pidVal + ")，请手动在任务管理器结束对应 python 进程。")
                $exitCode = 1
            }
        } else {
            Remove-Item -LiteralPath $pidFile -Force -ErrorAction SilentlyContinue
            Write-Host ("后台 Shine 服务未在运行（PID=" + $pidVal + " 已退出或已被其他程序复用，已清理过期记录，未影响其他软件）。")
        }
    }
} catch {
    Write-Host ("读取或停止后台服务时发生异常：" + $_.Exception.Message)
    $exitCode = 1
}

Pause-IfNeeded
exit $exitCode
