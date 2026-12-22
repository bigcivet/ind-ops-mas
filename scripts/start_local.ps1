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

    # Ensure zero-key offline fallback is enabled unless user configured an API key
    if (-not $env:IND_OPS_OFFLINE_FALLBACK) {
        $env:IND_OPS_OFFLINE_FALLBACK = "true"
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

    # 3. Check / build frontend static bundle
    $FrontendDir = Join-Path $RepoRoot "frontend"
    $FrontendDist = Join-Path $FrontendDir "dist\index.html"
    if (-not $SkipFrontendBuild) {
        if (-not (Test-Path $FrontendDist)) {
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
            Write-Host "[3/4] Frontend bundle found: frontend/dist/index.html" -ForegroundColor Green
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
    Write-Host "  Offline Mode: zero-key deterministic fallback enabled (IND_OPS_OFFLINE_FALLBACK=$($env:IND_OPS_OFFLINE_FALLBACK))" -ForegroundColor DarkGray
    Write-Host "  Press Ctrl+C to stop the server." -ForegroundColor DarkGray
    Write-Host ""

    & $PythonExe -m uvicorn ind_ops_mas.api.app:app --host $HostAddress --port $Port
} finally {
    Pop-Location
}
