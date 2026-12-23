#Requires -Version 5.1
<#
.SYNOPSIS
    启动本地源码版 WeChatDataAnalysis（后端 API + 网页界面），供 WeChat Notice Desk 使用。

.DESCRIPTION
    这是一个便利脚本，不包含 WeChatDataAnalysis 的源代码，也不是腾讯或
    WeChatDataAnalysis 作者提供的官方启动器。

    脚本以“兼容模式”启动 WeChatDataAnalysis：
      - 后端：python -m uvicorn wechat_decrypt_tool.api:app --lifespan off
      - 前端：npm run dev
    不启用 WCDA 的原生实时组件；WeChat Notice Desk 只需要 WCDA 的本地 API 和
    /api/keys + /api/decrypt 刷新快照能力。

.PARAMETER WcdaPath
    WeChatDataAnalysis 源码目录。省略时依次尝试 WCDA_HOME 环境变量、
    本仓库同级目录中匹配 WeChatDataAnalysis* 的文件夹。

.PARAMETER NoBrowser
    启动完成后不要自动打开 http://127.0.0.1:3000。

.PARAMETER Stop
    停止上一次由本脚本启动、且仍在运行的 WCDA 进程。WeChat Notice Desk 自身不会被停止。

.PARAMETER InstallDeps
    当 WCDA 的 .venv 或前端 node_modules 缺失时，尝试用 uv sync / npm install 安装。

.EXAMPLE
    .\scripts\start_wcda.ps1
    .\scripts\start_wcda.ps1 -NoBrowser
    .\scripts\start_wcda.ps1 -WcdaPath "D:\tools\WeChatDataAnalysis" -InstallDeps
    .\scripts\start_wcda.ps1 -Stop
#>
[CmdletBinding()]
param(
    [string]$WcdaPath = "",
    [switch]$NoBrowser,
    [switch]$Stop,
    [switch]$InstallDeps
)

$ErrorActionPreference = "Stop"

if ($env:OS -ne "Windows_NT") {
    Write-Host "此启动脚本目前只支持 Windows。macOS / Linux 请直接按 WeChatDataAnalysis 的说明启动。" -ForegroundColor Red
    exit 1
}

$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$repoRoot = Split-Path -Parent $scriptDir
$dataDir = Join-Path (Join-Path $repoRoot "data") "wcda"
$stateFile = Join-Path $dataDir "launcher-state.json"
$backendBase = "http://127.0.0.1:10392"
$frontendUrl = "http://127.0.0.1:3000"

function Write-Info([string]$Message) {
    Write-Host $Message -ForegroundColor DarkGray
}

function Write-Step([string]$Message) {
    Write-Host "  $Message" -ForegroundColor Cyan
}

function Write-Ok([string]$Message) {
    Write-Host "  $Message" -ForegroundColor Green
}

function Write-Warn2([string]$Message) {
    Write-Host "  $Message" -ForegroundColor Yellow
}

function Test-WcdaDirectory([string]$Path) {
    if (-not $Path) { return $false }
    if (-not (Test-Path -LiteralPath $Path -PathType Container)) { return $false }
    $hasMain = Test-Path -LiteralPath (Join-Path $Path "main.py") -PathType Leaf
    $hasFrontend = Test-Path -LiteralPath (Join-Path $Path "frontend\package.json") -PathType Leaf
    $hasSource = Test-Path -LiteralPath (Join-Path $Path "src\wechat_decrypt_tool") -PathType Container
    return ($hasMain -and $hasFrontend -and $hasSource)
}

function Resolve-WcdaPath([string]$Requested) {
    if ($Requested) {
        $resolved = $null
        if (Test-Path -LiteralPath $Requested -PathType Container) {
            $resolved = (Resolve-Path -LiteralPath $Requested).Path
        }
        if (-not $resolved -or -not (Test-WcdaDirectory $resolved)) {
            throw "指定的 WeChatDataAnalysis 目录无效：$Requested`n它应该包含 main.py、frontend\package.json 和 src\wechat_decrypt_tool。"
        }
        return $resolved
    }

    $candidates = New-Object System.Collections.Generic.List[string]
    if ($env:WCDA_HOME) {
        $homePath = $env:WCDA_HOME.Trim().Trim('"')
        if ($homePath) {
            if (-not (Test-WcdaDirectory $homePath)) {
                throw "环境变量 WCDA_HOME 指向的目录不是有效的 WeChatDataAnalysis 源码目录：$homePath"
            }
            return (Resolve-Path -LiteralPath $homePath).Path
        }
    }

    $candidates.Add((Join-Path $repoRoot "WeChatDataAnalysis"))
    $candidates.Add((Join-Path (Join-Path $repoRoot "vendor") "WeChatDataAnalysis"))
    $candidates.Add((Join-Path (Join-Path $repoRoot "tools") "WeChatDataAnalysis"))
    $parent = Split-Path -Parent $repoRoot
    if (Test-Path -LiteralPath $parent -PathType Container) {
        $candidates.Add((Join-Path $parent "WeChatDataAnalysis"))
        $direct = @(Get-ChildItem -LiteralPath $parent -Directory -ErrorAction SilentlyContinue |
            Where-Object { $_.Name -like "WeChatDataAnalysis*" })
        foreach ($folder in $direct) {
            $candidates.Add($folder.FullName)
            $nested = @(Get-ChildItem -LiteralPath $folder.FullName -Directory -ErrorAction SilentlyContinue |
                Where-Object { $_.Name -like "WeChatDataAnalysis*" })
            foreach ($inner in $nested) {
                $candidates.Add($inner.FullName)
            }
        }
    }

    foreach ($candidate in $candidates) {
        if (Test-WcdaDirectory $candidate) {
            return (Resolve-Path -LiteralPath $candidate).Path
        }
    }

    throw @"
没有找到 WeChatDataAnalysis 源码目录。

请先下载 WeChatDataAnalysis，然后任选一种方式：
  1. 把 WCDA 目录放在本仓库同级（名称以 WeChatDataAnalysis 开头）；或
  2. 运行： .\scripts\start_wcda.ps1 -WcdaPath "D:\你的路径\WeChatDataAnalysis"；或
  3. 设置环境变量 WCDA_HOME 指向 WCDA 源码目录。
"@
}

function Test-PortOpen([int]$Port) {
    $client = New-Object System.Net.Sockets.TcpClient
    try {
        $async = $client.BeginConnect("127.0.0.1", $Port, $null, $null)
        if (-not $async.AsyncWaitHandle.WaitOne(500)) { return $false }
        $client.EndConnect($async)
        return $true
    } catch {
        return $false
    } finally {
        $client.Close()
    }
}

function Test-BackendReady {
    try {
        $health = Invoke-RestMethod -Uri "$backendBase/api/health" -TimeoutSec 2 -ErrorAction Stop
        return ($health.status -eq "healthy")
    } catch {
        return $false
    }
}

function Test-FrontendReady {
    try {
        $response = Invoke-WebRequest -Uri $frontendUrl -UseBasicParsing -TimeoutSec 2 -ErrorAction Stop
        if ($response.StatusCode -ne 200) { return $false }
        return ($response.Content -match "微信|WeChatDataAnalysis")
    } catch {
        return $false
    }
}

function Wait-Until([scriptblock]$Condition, [int]$TimeoutSeconds) {
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    while ((Get-Date) -lt $deadline) {
        if (& $Condition) { return $true }
        Start-Sleep -Milliseconds 700
    }
    return $false
}

function Get-NpmCommand {
    $npm = Get-Command npm.cmd -ErrorAction SilentlyContinue
    if (-not $npm) { $npm = Get-Command npm -ErrorAction SilentlyContinue }
    if (-not $npm) {
        throw "找不到 npm。请先安装 Node.js（推荐 LTS）并重新打开终端。"
    }
    return $npm.Source
}

function Ensure-BackendRuntime([string]$Wcda) {
    $python = Join-Path $Wcda ".venv\Scripts\python.exe"
    $needsInstall = -not (Test-Path -LiteralPath $python -PathType Leaf)
    if (-not $needsInstall) {
        & $python -c "import uvicorn, fastapi" 2>$null | Out-Null
        if ($LASTEXITCODE -ne 0) { $needsInstall = $true }
    }
    if ($needsInstall) {
        if (-not $InstallDeps) {
            throw "没有找到 WCDA 的 Python 运行环境（.venv）。请先按 WeChatDataAnalysis 的 README 安装依赖，或加上 -InstallDeps 让脚本尝试运行 uv sync。"
        }
        $uv = Get-Command uv -ErrorAction SilentlyContinue
        if (-not $uv) {
            throw "WCDA 的 .venv 不可用，而且系统里找不到 uv。请安装 uv 后重试。"
        }
        Write-Step "首次准备 WCDA 的 Python 依赖：uv sync"
        Push-Location -LiteralPath $Wcda
        try {
            & $uv.Source sync
            if ($LASTEXITCODE -ne 0) { throw "uv sync 失败（退出码 $LASTEXITCODE）。" }
        } finally {
            Pop-Location
        }
        if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
            throw "uv sync 完成后仍然找不到 $python。"
        }
    }
    return $python
}

function Ensure-FrontendDependencies([string]$Wcda, [string]$Npm) {
    $frontendDir = Join-Path $Wcda "frontend"
    $modules = Join-Path $frontendDir "node_modules"
    if (Test-Path -LiteralPath $modules -PathType Container) { return }
    if (-not $InstallDeps) {
        throw "找不到 WCDA 前端的 node_modules。请先在 frontend 目录运行 npm install，或加上 -InstallDeps。"
    }
    Write-Step "首次准备 WCDA 前端依赖：npm install"
    Push-Location -LiteralPath $frontendDir
    try {
        & $Npm install --no-audit --no-fund
        if ($LASTEXITCODE -ne 0) { throw "npm install 失败（退出码 $LASTEXITCODE）。" }
    } finally {
        Pop-Location
    }
    if (-not (Test-Path -LiteralPath $modules -PathType Container)) {
        throw "npm install 完成后仍然找不到 $modules。"
    }
}

function Start-WcdaBackend([string]$Wcda, [string]$Python) {
    $outFile = Join-Path $dataDir "backend.out.log"
    $errFile = Join-Path $dataDir "backend.err.log"
    Remove-Item -LiteralPath $outFile, $errFile -Force -ErrorAction SilentlyContinue
    $oldPythonPath = $env:PYTHONPATH
    $env:PYTHONPATH = Join-Path $Wcda "src"
    $env:PYTHONUNBUFFERED = "1"
    $env:PYTHONUTF8 = "1"
    try {
        return Start-Process -FilePath $Python `
            -ArgumentList @("-m", "uvicorn", "wechat_decrypt_tool.api:app",
                "--host", "127.0.0.1", "--port", "10392",
                "--lifespan", "off", "--log-level", "info") `
            -WorkingDirectory $Wcda `
            -RedirectStandardOutput $outFile -RedirectStandardError $errFile `
            -WindowStyle Hidden -PassThru
    } finally {
        $env:PYTHONPATH = $oldPythonPath
    }
}

function Start-WcdaFrontend([string]$Wcda, [string]$Npm) {
    $frontendDir = Join-Path $Wcda "frontend"
    $outFile = Join-Path $dataDir "frontend.out.log"
    $errFile = Join-Path $dataDir "frontend.err.log"
    Remove-Item -LiteralPath $outFile, $errFile -Force -ErrorAction SilentlyContinue
    $oldHost = $env:NUXT_HOST
    $oldPort = $env:NUXT_PORT
    $oldToolPort = $env:WECHAT_TOOL_PORT
    $env:NUXT_HOST = "127.0.0.1"
    $env:NUXT_PORT = "3000"
    $env:WECHAT_TOOL_PORT = "10392"
    try {
        return Start-Process -FilePath $Npm -ArgumentList @("run", "dev") `
            -WorkingDirectory $frontendDir `
            -RedirectStandardOutput $outFile -RedirectStandardError $errFile `
            -WindowStyle Hidden -PassThru
    } finally {
        $env:NUXT_HOST = $oldHost
        $env:NUXT_PORT = $oldPort
        $env:WECHAT_TOOL_PORT = $oldToolPort
    }
}

function Stop-ProcessTree([int]$ProcessId) {
    if ($ProcessId -le 0) { return }
    $existing = Get-Process -Id $ProcessId -ErrorAction SilentlyContinue
    if ($existing) {
        # Use Start-Process so taskkill's "process already exited" stderr never
        # becomes a terminating PowerShell error under $ErrorActionPreference=Stop.
        $killer = Start-Process -FilePath "taskkill.exe" `
            -ArgumentList @("/PID", "$ProcessId", "/T", "/F") `
            -WindowStyle Hidden -Wait -PassThru
        Write-Verbose "taskkill PID $ProcessId exited with code $($killer.ExitCode)"
    }
}

function Show-StartupFailureLogs {
    foreach ($name in @("backend.err.log", "backend.out.log", "frontend.err.log", "frontend.out.log")) {
        $file = Join-Path $dataDir $name
        if (Test-Path -LiteralPath $file) {
            $tail = @(Get-Content -LiteralPath $file -Tail 12 -Encoding UTF8 -ErrorAction SilentlyContinue)
            if ($tail.Count -gt 0) {
                Write-Host ""
                Write-Host "--- $name（最后 $($tail.Count) 行）---" -ForegroundColor DarkYellow
                $tail | ForEach-Object { Write-Host "  $_" -ForegroundColor DarkGray }
            }
        }
    }
}

function Stop-PreviousLaunch {
    if (-not (Test-Path -LiteralPath $stateFile -PathType Leaf)) {
        Write-Info "没有找到由 start_wcda 启动的 WCDA 记录，未执行停止操作。"
        Write-Info "如果 WCDA 是你在别的终端手动启动的，请回到那个终端按 Ctrl+C。"
        return
    }
    $state = Get-Content -LiteralPath $stateFile -Raw -Encoding UTF8 | ConvertFrom-Json
    $wcdaFromState = ""
    if ($state.PSObject.Properties.Name -contains "wcda_path") { $wcdaFromState = [string]$state.wcda_path }
    # Remove the state marker first: the foreground launcher (if still open)
    # will then recognize this as a requested shutdown rather than a crash.
    Remove-Item -LiteralPath $stateFile -Force -ErrorAction SilentlyContinue
    foreach ($entry in @(
            @{ name = "frontend"; pid = $state.frontend_pid },
            @{ name = "backend"; pid = $state.backend_pid }
        )) {
        if (-not $entry.pid) { continue }
        $procId = [int]$entry.pid
        $info = Get-CimInstance Win32_Process -Filter "ProcessId = $procId" -ErrorAction SilentlyContinue
        if (-not $info) { continue }
        $cmd = [string]$info.CommandLine
        $looksLikeOurs = (
            ($wcdaFromState -and $cmd -and $cmd.IndexOf($wcdaFromState, [System.StringComparison]::OrdinalIgnoreCase) -ge 0) -or
            ($cmd -match "wechat_decrypt_tool\.api:app") -or
            ($cmd -match "nuxt|nuxi|npm-cli\.js|npm\.cmd")
        )
        if (-not $looksLikeOurs) {
            Write-Warn2 "PID $procId（$($entry.name)）看起来已被其他程序复用，跳过。"
            continue
        }
        Stop-ProcessTree $procId
        Write-Step "已停止 WCDA $($entry.name)（PID $procId）"
    }
    Write-Ok "上一次由脚本启动的 WCDA 服务已停止。"
}

if ($Stop) {
    Stop-PreviousLaunch
    exit 0
}

$wcda = ""
$backendProcess = $null
$frontendProcess = $null
$stateWritten = $false

try {
    $wcda = Resolve-WcdaPath $WcdaPath
    Write-Host ""
    Write-Host "WeChatDataAnalysis 启动助手" -ForegroundColor White
    Write-Info "WCDA 目录：$wcda"
    Write-Info "日志目录：$dataDir"
    Write-Host ""

    $backendReady = Test-BackendReady
    $frontendReady = Test-FrontendReady
    if ($backendReady -and $frontendReady) {
        Write-Ok "WCDA 已经在运行，无需重复启动。"
        Write-Info "网页：$frontendUrl"
        Write-Info "API ：$backendBase"
        if (-not $NoBrowser) { Start-Process $frontendUrl }
        exit 0
    }

    if (-not $backendReady -and (Test-PortOpen 10392)) {
        throw "端口 10392 已被占用，但不是可用的 WeChatDataAnalysis 后端。请先关闭占用该端口的程序。"
    }
    if (-not $frontendReady -and (Test-PortOpen 3000)) {
        throw "端口 3000 已被占用，但不是 WeChatDataAnalysis 前端。请先关闭占用该端口的程序。"
    }

    if (-not (Test-Path -LiteralPath $dataDir -PathType Container)) {
        New-Item -ItemType Directory -Path $dataDir -Force | Out-Null
    }

    if (-not $backendReady) {
        $python = Ensure-BackendRuntime $wcda
        Write-Step "启动 WCDA 后端（快照/解密 API）..."
        $backendProcess = Start-WcdaBackend $wcda $python
    } else {
        Write-Info "WCDA 后端已经在运行。"
    }

    if (-not $frontendReady) {
        $npm = Get-NpmCommand
        Ensure-FrontendDependencies $wcda $npm
        Write-Step "启动 WCDA 前端界面..."
        $frontendProcess = Start-WcdaFrontend $wcda $npm
    } else {
        Write-Info "WCDA 前端已经在运行。"
    }

    if (-not (Test-BackendReady)) {
        if (-not (Wait-Until { Test-BackendReady } 90)) {
            throw "等待 WCDA 后端就绪超时（http://127.0.0.1:10392）。"
        }
    }
    Write-Ok "后端就绪：$backendBase"

    if (-not (Test-FrontendReady)) {
        if (-not (Wait-Until { Test-FrontendReady } 120)) {
            throw "等待 WCDA 前端就绪超时（http://127.0.0.1:3000）。"
        }
    }
    Write-Ok "前端就绪：$frontendUrl"

    $state = @{
        wcda_path = $wcda
        backend_pid = if ($backendProcess) { $backendProcess.Id } else { $null }
        frontend_pid = if ($frontendProcess) { $frontendProcess.Id } else { $null }
        started_at = (Get-Date).ToString("o")
    }
    $state | ConvertTo-Json | Set-Content -LiteralPath $stateFile -Encoding UTF8
    $stateWritten = $true

    Write-Host ""
    Write-Ok "WeChatDataAnalysis 已启动。现在可以启动 WeChat Notice Desk： uv run wechat-notice-desk"
    Write-Info "WCDA 网页：$frontendUrl    (仍可手动开始检测/重新解密)"
    Write-Info "WCDA API ：$backendBase"
    Write-Info "提示：本脚本不启用 WCDA 实时组件；WeChat Notice Desk 每次同步会自动调用其解密接口刷新快照。"
    Write-Info "按 Ctrl+C 会停止由本脚本启动的后端和前端。如果终端被直接关闭，可运行 .\scripts\start_wcda.ps1 -Stop 清理。"
    Write-Host ""

    if (-not $NoBrowser) {
        Start-Process $frontendUrl
    }

    while ($true) {
        Start-Sleep -Seconds 1
        $backendGone = $backendProcess -and $backendProcess.HasExited
        $frontendGone = $frontendProcess -and $frontendProcess.HasExited
        if (($backendGone -or $frontendGone) -and -not (Test-Path -LiteralPath $stateFile)) {
            Write-Ok "WCDA 已停止。"
            break
        }
        if ($backendGone) {
            $code = $backendProcess.ExitCode
            if ($null -eq $code) { $code = "未知" }
            throw "WCDA 后端进程已退出（退出码 $code）。"
        }
        if ($frontendGone) {
            $code = $frontendProcess.ExitCode
            if ($null -eq $code) { $code = "未知" }
            throw "WCDA 前端进程已退出（退出码 $code）。"
        }
    }
} catch {
    Write-Host ""
    Write-Host "[启动失败] $($_.Exception.Message)" -ForegroundColor Red
    if ($wcda) { Show-StartupFailureLogs }
    $script:startupFailed = $true
} finally {
    if ($stateWritten -and (Test-Path -LiteralPath $stateFile)) {
        Remove-Item -LiteralPath $stateFile -Force -ErrorAction SilentlyContinue
    }
    if ($frontendProcess -and -not $frontendProcess.HasExited) {
        Stop-ProcessTree $frontendProcess.Id
    }
    if ($backendProcess -and -not $backendProcess.HasExited) {
        Stop-ProcessTree $backendProcess.Id
    }
}

if ($script:startupFailed) { exit 1 }
