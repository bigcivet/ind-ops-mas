<#
.SYNOPSIS
    One-click Windows PowerShell launcher for ind-ops-mas (zero-key offline demo ready).

.DESCRIPTION
    1. Resolves the local Python virtual environment (.venv or python on PATH).
    2. Initializes SQLite schema and seeds reproducible MQTT fault-injection demo data.
    3. Builds or verifies the React/Vite Web console (frontend/dist) unless -SkipFrontendBuild.
    4. Starts FastAPI + Uvicorn on 127.0.0.1:8000 and prints access/health URLs.
#>
[CmdletBinding()]
param(
    [string]$HostAddress = "127.0.0.1",
    [int]$Port = 8000,
    [switch]$ResetDb,
    [switch]$SkipFrontendBuild
)

$ErrorActionPreference = "Stop"

$RepoRoot = Split-Path -Parent $PSScriptRoot
Push-Location $RepoRoot

try {
    Write-Host "============================================================" -ForegroundColor Cyan
    Write-Host "  ind-ops-mas | 工业设备运维多智能体协同系统 本地一键启动" -ForegroundColor Cyan
    Write-Host "============================================================" -ForegroundColor Cyan

    # 1. Locate Python executable
    $VenvPython = Join-Path $RepoRoot ".venv\Scripts\python.exe"
    if (Test-Path $VenvPython) {
        $PythonExe = $VenvPython
    } else {
        $PythonCmd = Get-Command python -ErrorAction SilentlyContinue
        if ($null -eq $PythonCmd) {
            throw "Python 3.10+ not found. Please create .venv and run: pip install -e '.[dev]'"
        }
        $PythonExe = $PythonCmd.Source
    }
    Write-Host "[1/4] Python: $PythonExe" -ForegroundColor Green

    # 1.5 Load project root .env if present (supports IND_OPS_* and unprefixed LLM_* aliases; never logs secrets)
    $DotEnvPath = Join-Path $RepoRoot ".env"
    if (Test-Path $DotEnvPath) {
        $DotEnvMap = @{}
        Get-Content $DotEnvPath -Encoding UTF8 | ForEach-Object {
            $Trimmed = $_.Trim()
            if ($Trimmed -and -not $Trimmed.StartsWith("#") -and $Trimmed.Contains("=")) {
                $Parts = $Trimmed.Split("=", 2)
                $K = $Parts[0].Trim()
                $V = $Parts[1].Trim()
                if (($V.StartsWith('"') -and $V.EndsWith('"')) -or ($V.StartsWith("'") -and $V.EndsWith("'"))) {
                    if ($V.Length -ge 2) { $V = $V.Substring(1, $V.Length - 2) }
                }
                if ($K) { $DotEnvMap[$K] = $V }
            }
        }
        foreach ($Key in $DotEnvMap.Keys) {
            if ($Key.StartsWith("IND_OPS_") -and -not (Get-Item "Env:$Key" -ErrorAction SilentlyContinue)) {
                Set-Item "Env:$Key" $DotEnvMap[$Key]
            }
        }
        $AliasMap = [ordered]@{
            "LLM_API_KEY"         = "IND_OPS_LLM_API_KEY"
            "LLM_BASE_URL"        = "IND_OPS_LLM_API_BASE"
            "LLM_API_BASE"        = "IND_OPS_LLM_API_BASE"
            "LLM_MODEL"           = "IND_OPS_LLM_MODEL"
            "LLM_TIMEOUT_SECONDS" = "IND_OPS_LLM_TIMEOUT_SECONDS"
            "OFFLINE_FALLBACK"    = "IND_OPS_OFFLINE_FALLBACK"
            "APP_DB_URL"          = "IND_OPS_DATABASE_URL"
        }
        foreach ($Alias in $AliasMap.Keys) {
            $TargetVar = $AliasMap[$Alias]
            if ($DotEnvMap.ContainsKey($Alias) -and $DotEnvMap[$Alias] -and -not (Get-Item "Env:$TargetVar" -ErrorAction SilentlyContinue)) {
                Set-Item "Env:$TargetVar" $DotEnvMap[$Alias]
            }
        }
    }

    # Ensure zero-key offline fallback is enabled unless explicitly configured
    if (-not $env:IND_OPS_OFFLINE_FALLBACK) {
        $env:IND_OPS_OFFLINE_FALLBACK = "true"
    }

    # Enable continuous live telemetry stream, embedded MQTT broker, and session auth by default for local demos
    if (-not $env:IND_OPS_LIVE_TELEMETRY) {
        $env:IND_OPS_LIVE_TELEMETRY = "true"
    }
    if (-not $env:IND_OPS_EMBEDDED_MQTT_BROKER) {
        $env:IND_OPS_EMBEDDED_MQTT_BROKER = "true"
    }
    if (-not $env:IND_OPS_AUTH_REQUIRED) {
        $env:IND_OPS_AUTH_REQUIRED = "true"
    }

    # Stop any stale ind-ops-mas uvicorn process still holding the target port
    try {
        $ExistingConns = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
        if ($ExistingConns) {
            $ListenerPids = $ExistingConns | Select-Object -ExpandProperty OwningProcess -Unique
            foreach ($ProcId in $ListenerPids) {
                $ProcInfo = Get-CimInstance Win32_Process -Filter "ProcessId = $ProcId" -ErrorAction SilentlyContinue
                if ($ProcInfo -and $ProcInfo.CommandLine -and $ProcInfo.CommandLine -match "ind_ops_mas\.api\.app") {
                    Write-Host "[0/4] Stopping stale ind-ops-mas server on port $Port (PID $ProcId)..." -ForegroundColor Yellow
                    Stop-Process -Id $ProcId -Force -ErrorAction SilentlyContinue
                    Start-Sleep -Milliseconds 400
                }
            }
        }
    } catch {
        # Ignore permission/cmdlet errors on restricted environments
    }

    # 2. Seed reproducible MQTT fault-injection demo data
    Write-Host "[2/4] Initializing SQLite demo database with MQTT fault simulator..." -ForegroundColor Green
    $SeedArgs = @("scripts\seed_demo_data.py")
    if ($ResetDb) {
        $SeedArgs += "--reset"
    }
    & $PythonExe @SeedArgs
    if ($LASTEXITCODE -ne 0) {
        throw "Failed to seed demo database (exit code $LASTEXITCODE)."
    }

    # 3. Check / build frontend static bundle (auto-rebuilds if frontend/src is newer than dist)
    $FrontendDir = Join-Path $RepoRoot "frontend"
    $FrontendDist = Join-Path $FrontendDir "dist\index.html"
    if (-not $SkipFrontendBuild) {
        $NeedsBuild = -not (Test-Path $FrontendDist)
        if (-not $NeedsBuild) {
            $DistTime = (Get-Item $FrontendDist).LastWriteTimeUtc
            $SrcDir = Join-Path $FrontendDir "src"
            if (Test-Path $SrcDir) {
                $LatestSrc = Get-ChildItem -Path $SrcDir -Recurse -File -ErrorAction SilentlyContinue |
                    Sort-Object LastWriteTimeUtc -Descending |
                    Select-Object -First 1
                if ($LatestSrc -and $LatestSrc.LastWriteTimeUtc -gt $DistTime) {
                    $NeedsBuild = $true
                }
            }
        }
        if ($NeedsBuild) {
            $NpmCmd = Get-Command npm -ErrorAction SilentlyContinue
            if ($null -ne $NpmCmd -and (Test-Path (Join-Path $FrontendDir "package.json"))) {
                Write-Host "[3/4] Building React Web UI (frontend/dist)..." -ForegroundColor Green
                Push-Location $FrontendDir
                try {
                    if (-not (Test-Path (Join-Path $FrontendDir "node_modules"))) {
                        npm install
                        if ($LASTEXITCODE -ne 0) { throw "npm install failed." }
                    }
                    npm run build
                    if ($LASTEXITCODE -ne 0) { throw "npm run build failed." }
                } finally {
                    Pop-Location
                }
            } else {
                Write-Host "[3/4] npm not found; skipping frontend build (API-only mode)." -ForegroundColor Yellow
            }
        } else {
            Write-Host "[3/4] Frontend bundle up to date: frontend/dist/index.html" -ForegroundColor Green
        }
    } else {
        Write-Host "[3/4] Skipped frontend build (-SkipFrontendBuild)." -ForegroundColor Yellow
    }

    # 4. Launch Uvicorn on localhost
    $BaseUrl = "http://${HostAddress}:${Port}"
    Write-Host ""
    Write-Host "[4/4] Starting FastAPI backend on $BaseUrl ..." -ForegroundColor Green
    Write-Host "  Web Console : $BaseUrl/" -ForegroundColor Cyan
    Write-Host "  Health Check: $BaseUrl/api/health" -ForegroundColor Cyan
    Write-Host "  OpenAPI Docs: $BaseUrl/docs" -ForegroundColor Cyan
    $LiveInterval = if ($env:IND_OPS_LIVE_TELEMETRY_INTERVAL_SECONDS) { $env:IND_OPS_LIVE_TELEMETRY_INTERVAL_SECONDS } else { "2.5" }
    $LiveCap = if ($env:IND_OPS_LIVE_TELEMETRY_MAX_RECORDS_PER_DEVICE) { $env:IND_OPS_LIVE_TELEMETRY_MAX_RECORDS_PER_DEVICE } else { "240" }
    $MqttHost = if ($env:IND_OPS_MQTT_HOST) { $env:IND_OPS_MQTT_HOST } else { "127.0.0.1" }
    $MqttPort = if ($env:IND_OPS_MQTT_PORT) { $env:IND_OPS_MQTT_PORT } else { "1883" }
    if ($env:IND_OPS_LIVE_TELEMETRY -match "^(1|true|yes|on)$") {
        Write-Host "  Live Stream : ENABLED (${LiveInterval}s cadence, rolling cap ${LiveCap}/device, unified MQTT+HTTP)" -ForegroundColor Green
    } else {
        Write-Host "  Live Stream : DISABLED (IND_OPS_LIVE_TELEMETRY=$($env:IND_OPS_LIVE_TELEMETRY))" -ForegroundColor DarkGray
    }
    if ($env:IND_OPS_EMBEDDED_MQTT_BROKER -match "^(1|true|yes|on)$") {
        Write-Host "  MQTT Broker : AUTO-EMBEDDED (${MqttHost}:${MqttPort}, reuses external Mosquitto/EMQX if port busy)" -ForegroundColor Green
    } else {
        Write-Host "  MQTT Broker : EXTERNAL/DISABLED (IND_OPS_EMBEDDED_MQTT_BROKER=$($env:IND_OPS_EMBEDDED_MQTT_BROKER))" -ForegroundColor DarkGray
    }
    if ($env:IND_OPS_AUTH_REQUIRED -match "^(1|true|yes|on)$") {
        $HasCustomSeedPwd = [bool](
            $env:IND_OPS_SEED_ADMIN_PASSWORD -or
            $env:IND_OPS_SEED_OPERATOR_PASSWORD -or
            $env:IND_OPS_SEED_VIEWER_PASSWORD
        )
        if ($HasCustomSeedPwd) {
            Write-Host "  Auth & RBAC : ENABLED (custom seed credentials configured via environment)" -ForegroundColor Green
        } else {
            Write-Host "  Auth & RBAC : ENABLED (local demo accounts seeded on first run: admin/admin123, operator/operator123, viewer/viewer123)" -ForegroundColor Green
        }
    } else {
        Write-Host "  Auth & RBAC : OPTIONAL (IND_OPS_AUTH_REQUIRED=$($env:IND_OPS_AUTH_REQUIRED))" -ForegroundColor DarkGray
    }
    if ($env:IND_OPS_LLM_API_KEY) {
        $LlmHost = "configured"
        if ($env:IND_OPS_LLM_API_BASE) {
            try { $LlmHost = ([System.Uri]$env:IND_OPS_LLM_API_BASE).Host } catch { $LlmHost = "configured" }
        }
        $LlmModelLabel = if ($env:IND_OPS_LLM_MODEL) { $env:IND_OPS_LLM_MODEL } else { "default" }
        Write-Host "  LLM Mode    : ONLINE ($LlmModelLabel @ $LlmHost, fallback=$($env:IND_OPS_OFFLINE_FALLBACK))" -ForegroundColor Green
    } else {
        Write-Host "  LLM Mode    : OFFLINE zero-key deterministic fallback (IND_OPS_OFFLINE_FALLBACK=$($env:IND_OPS_OFFLINE_FALLBACK))" -ForegroundColor DarkGray
    }
    Write-Host "  Press Ctrl+C to stop the server." -ForegroundColor DarkGray
    Write-Host ""

    & $PythonExe -m uvicorn ind_ops_mas.api.app:app --host $HostAddress --port $Port
} finally {
    Pop-Location
}
