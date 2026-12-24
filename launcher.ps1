param(
    [ValidateSet("start", "stop", "status")]
    [string]$Action = "start",
    [switch]$NoBrowser,
    [int]$BackendPort = 8000,
    [int]$FrontendPort = 5173
)

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$RootDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$BackendDir = Join-Path $RootDir "backend"
$FrontendDir = Join-Path $RootDir "frontend"
$EnvFile = Join-Path $RootDir ".env"
$EnvExample = Join-Path $RootDir ".env.example"
$RunDir = Join-Path $RootDir ".launcher"
$PidFile = Join-Path $RunDir "pids.json"
$BackendLog = Join-Path $RunDir "backend.log"
$BackendErrLog = Join-Path $RunDir "backend.err.log"
$FrontendLog = Join-Path $RunDir "frontend.log"
$FrontendErrLog = Join-Path $RunDir "frontend.err.log"

$BackendUrl = "http://127.0.0.1:$BackendPort"
$FrontendUrl = "http://127.0.0.1:$FrontendPort"

New-Item -ItemType Directory -Force -Path $RunDir | Out-Null

function Write-Info([string]$msg) { Write-Host "[INFO] $msg" -ForegroundColor Cyan }
function Write-Ok([string]$msg)   { Write-Host "[ OK ] $msg" -ForegroundColor Green }
function Write-Warn([string]$msg) { Write-Host "[WARN] $msg" -ForegroundColor Yellow }
function Write-Err([string]$msg)  { Write-Host "[ERR ] $msg" -ForegroundColor Red }

function Open-Frontend {
    try {
        Start-Process -FilePath $FrontendUrl -ErrorAction Stop | Out-Null
        Write-Ok "已打开网页: $FrontendUrl"
    } catch {
        try {
            Start-Process -FilePath (Join-Path $env:WINDIR "explorer.exe") -ArgumentList $FrontendUrl -ErrorAction Stop | Out-Null
            Write-Ok "已通过系统浏览器打开网页: $FrontendUrl"
        } catch {
            Write-Err "自动打开网页失败，请手动访问 $FrontendUrl ($_)"
        }
    }
}

function Find-NodeDir {
    $cmd = Get-Command node -ErrorAction SilentlyContinue
    if ($cmd) { return Split-Path -Parent $cmd.Source }
    $candidates = @(
        "D:\程序\nodejs",
        "C:\Program Files\nodejs",
        "C:\Program Files (x86)\nodejs",
        "$env:LOCALAPPDATA\Programs\nodejs"
    )
    foreach ($c in $candidates) {
        if (Test-Path (Join-Path $c "node.exe")) { return $c }
    }
    return $null
}

function Test-PortOpen([int]$port) {
    foreach ($addr in @("127.0.0.1", "::1")) {
        try {
            $family = if ($addr -eq "::1") { [System.Net.Sockets.AddressFamily]::InterNetworkV6 } else { [System.Net.Sockets.AddressFamily]::InterNetwork }
            $tcp = New-Object System.Net.Sockets.TcpClient($family)
            $iar = $tcp.BeginConnect($addr, $port, $null, $null)
            $wait = $iar.AsyncWaitHandle.WaitOne(200, $false)
            if ($wait -and $tcp.Connected) {
                $tcp.EndConnect($iar)
                $tcp.Close()
                return $true
            }
            $tcp.Close()
        } catch {
        }
    }
    return $false
}

function Stop-ProcessTree([int]$procId) {
    if ($procId -le 0) { return }
    $p = Get-Process -Id $procId -ErrorAction SilentlyContinue
    if ($p) {
        & taskkill /T /F /PID $procId >$null 2>&1
    }
}

function Stop-SavedServices {
    if (-not (Test-Path $PidFile)) {
        Write-Info "未找到运行中的托管进程记录。"
        return
    }
    try {
        $info = Get-Content $PidFile -Raw | ConvertFrom-Json
        if ($info.frontend_pid) {
            Stop-ProcessTree ([int]$info.frontend_pid)
            Write-Ok "已停止前端进程 (PID $($info.frontend_pid))"
        }
        if ($info.backend_pid) {
            Stop-ProcessTree ([int]$info.backend_pid)
            Write-Ok "已停止后端进程 (PID $($info.backend_pid))"
        }
    } catch {
        Write-Warn "读取 PID 文件失败: $_"
    } finally {
        Remove-Item $PidFile -Force -ErrorAction SilentlyContinue
    }
}

function Wait-ForHttp([string]$url, [int]$timeoutSec = 25) {
    $deadline = (Get-Date).AddSeconds($timeoutSec)
    while ((Get-Date) -lt $deadline) {
        try {
            $resp = Invoke-WebRequest -Uri $url -UseBasicParsing -TimeoutSec 2 -ErrorAction Stop
            if ($resp.StatusCode -ge 200 -and $resp.StatusCode -lt 500) {
                return $true
            }
        } catch {
            Start-Sleep -Milliseconds 400
        }
    }
    return $false
}

function Get-ProviderSummary {
    try {
        $st = Invoke-RestMethod -Uri "$BackendUrl/api/market-data/status" -TimeoutSec 3 -ErrorAction Stop
        $feed = if ($st.alpaca_feed) { "/$($st.alpaca_feed.ToUpper())" } else { "" }
        return "$($st.provider.ToUpper())$feed | 时段: $($st.session) | 交易日: $($st.trade_date_et)"
    } catch {
        return "状态获取中"
    }
}

if ($Action -eq "stop") {
    Stop-SavedServices
    exit 0
}

if ($Action -eq "status") {
    $b = Test-PortOpen $BackendPort
    $f = Test-PortOpen $FrontendPort
    Write-Host "Backend  ($BackendUrl) : $(if ($b) {'RUNNING'} else {'STOPPED'})"
    Write-Host "Frontend ($FrontendUrl) : $(if ($f) {'RUNNING'} else {'STOPPED'})"
    if ($b) { Write-Host "Market   : $(Get-ProviderSummary)" }
    exit 0
}

Clear-Host
Write-Host "==========================================================" -ForegroundColor DarkCyan
Write-Host "       Marron 美股实时行情监控与模拟交易终端 启动器" -ForegroundColor White
Write-Host "==========================================================" -ForegroundColor DarkCyan
Write-Host ""

# 1. Ensure .env exists
if (-not (Test-Path $EnvFile) -and (Test-Path $EnvExample)) {
    Copy-Item $EnvExample $EnvFile
    Write-Ok "首次运行已自动创建 .env（默认 Mock 模式；填入 Alpaca Key 后重启即可联调）"
}

# 2. Verify backend virtual environment
$VenvPython = Join-Path $BackendDir ".venv\Scripts\python.exe"
$VenvUvicorn = Join-Path $BackendDir ".venv\Scripts\uvicorn.exe"
if (-not (Test-Path $VenvUvicorn)) {
    $sysPy = Get-Command python -ErrorAction SilentlyContinue
    if (-not $sysPy) {
        Write-Err "未检测到 Python，请先安装 Python 3.11+。"
        exit 1
    }
    Write-Info "未找到 backend\.venv，正在创建虚拟环境并安装依赖..."
    & python -m venv (Join-Path $BackendDir ".venv")
    & $VenvPython -m pip install -r (Join-Path $BackendDir "requirements.txt")
    if ($LASTEXITCODE -ne 0) {
        Write-Err "后端依赖安装失败。"
        exit 1
    }
    Write-Ok "后端环境准备完成"
}

# 3. Verify Node.js / frontend dependencies
$NodeDir = Find-NodeDir
if (-not $NodeDir) {
    Write-Err "未检测到 Node.js，请先安装 Node.js LTS (winget install OpenJS.NodeJS.LTS)。"
    exit 1
}
$env:Path = "$NodeDir;$env:Path"
$NpmCmd = Join-Path $NodeDir "npm.cmd"
$ViteCmd = Join-Path $FrontendDir "node_modules\.bin\vite.cmd"
if (-not (Test-Path $ViteCmd)) {
    $SafeCache = Join-Path $env:LOCALAPPDATA "npm-cache"
    Write-Info "未找到前端 node_modules，正在安装依赖 (cache: $SafeCache)..."
    Push-Location $FrontendDir
    try {
        & $NpmCmd install --cache $SafeCache
        if ($LASTEXITCODE -ne 0) {
            Write-Err "前端依赖安装失败。"
            exit 1
        }
    } finally {
        Pop-Location
    }
    Write-Ok "前端依赖安装完成"
}

# 4. Handle already-running ports
$StartedBackendPid = 0
$StartedFrontendPid = 0

if (Test-PortOpen $BackendPort) {
    Write-Warn "后端端口 $BackendPort 已在运行，直接复用现有后端服务。"
} else {
    Write-Info "正在启动后端 FastAPI 服务 ($BackendUrl)..."
    $bProc = Start-Process `
        -FilePath $VenvUvicorn `
        -ArgumentList @("app.main:app", "--host", "127.0.0.1", "--port", "$BackendPort") `
        -WorkingDirectory $BackendDir `
        -WindowStyle Hidden `
        -RedirectStandardOutput $BackendLog `
        -RedirectStandardError $BackendErrLog `
        -PassThru
    $StartedBackendPid = $bProc.Id
}

if (Test-PortOpen $FrontendPort) {
    Write-Warn "前端端口 $FrontendPort 已在运行，直接复用现有前端服务。"
} else {
    Write-Info "正在启动前端 Vite 服务 ($FrontendUrl)..."
    $fProc = Start-Process `
        -FilePath "cmd.exe" `
        -ArgumentList @("/c", "`"$ViteCmd`" --port $FrontendPort --host 127.0.0.1") `
        -WorkingDirectory $FrontendDir `
        -WindowStyle Hidden `
        -RedirectStandardOutput $FrontendLog `
        -RedirectStandardError $FrontendErrLog `
        -PassThru
    $StartedFrontendPid = $fProc.Id
}

# Persist PIDs for stop.bat
@{
    backend_pid = $StartedBackendPid
    frontend_pid = $StartedFrontendPid
    started_at = (Get-Date).ToString("o")
} | ConvertTo-Json | Set-Content -Path $PidFile -Encoding UTF8

# 5. Open the UI as soon as the frontend responds. The UI reconnects while the
# backend is still starting, so a slow market-data provider cannot delay the tab.
$frontendReady = Wait-ForHttp $FrontendUrl 25
if ($frontendReady) {
    Write-Ok "前端已就绪: $FrontendUrl"
} else {
    Write-Warn "前端还未响应，仍会打开网页并继续等待服务: $FrontendUrl"
}

if (-not $NoBrowser) {
    Write-Info "正在打开浏览器..."
    Open-Frontend
}

$backendReady = Wait-ForHttp "$BackendUrl/api/health" 25
if ($backendReady) {
    Write-Ok "后端已就绪: $BackendUrl  ($(Get-ProviderSummary))"
} else {
    Write-Err "后端启动超时，请查看日志: $BackendErrLog"
}

Write-Host ""
Write-Host "----------------------------------------------------------" -ForegroundColor DarkGray
Write-Host "  前端终端 : $FrontendUrl" -ForegroundColor White
Write-Host "  API 文档 : $BackendUrl/docs" -ForegroundColor White
Write-Host "  日志目录 : $RunDir" -ForegroundColor Gray
Write-Host "----------------------------------------------------------" -ForegroundColor DarkGray
Write-Host "  快捷操作 : [O] 打开前端  [B] 打开 API 文档  [E] 编辑 .env"
Write-Host "             [L] 打开日志  [R] 刷新状态      [Q] 停止并退出"
Write-Host "----------------------------------------------------------" -ForegroundColor DarkGray

try {
    while ($true) {
        if ([Console]::KeyAvailable) {
            $key = [Console]::ReadKey($true).Key
            switch ($key) {
                "O" { Open-Frontend }
                "B" { Start-Process "$BackendUrl/docs" }
                "E" { Start-Process "notepad.exe" -ArgumentList "`"$EnvFile`"" }
                "L" { Start-Process "explorer.exe" -ArgumentList "`"$RunDir`"" }
                "R" {
                    $bUp = Test-PortOpen $BackendPort
                    $fUp = Test-PortOpen $FrontendPort
                    Write-Info ("后端={0} 前端={1} | {2}" -f $(if($bUp){"在线"}else{"离线"}), $(if($fUp){"在线"}else{"离线"}), (Get-ProviderSummary))
                }
                "Q" { break }
            }
            if ($key -eq "Q") { break }
        }
        Start-Sleep -Milliseconds 200
    }
} finally {
    Write-Host ""
    Write-Info "正在停止本次启动的前后端服务..."
    if ($StartedFrontendPid -gt 0) {
        Stop-ProcessTree $StartedFrontendPid
        Write-Ok "已停止前端 (PID $StartedFrontendPid)"
    }
    if ($StartedBackendPid -gt 0) {
        Stop-ProcessTree $StartedBackendPid
        Write-Ok "已停止后端 (PID $StartedBackendPid)"
    }
    Remove-Item $PidFile -Force -ErrorAction SilentlyContinue
}
