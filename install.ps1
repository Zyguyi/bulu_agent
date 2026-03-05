<#
.SYNOPSIS
    BuLu Agent Service - One-liner installer
.DESCRIPTION
    Downloads the repo, installs Python dependencies, and runs the setup wizard.
    Usage:  irm https://raw.githubusercontent.com/<repo>/main/install.ps1 | iex
    Or:     .\install.ps1
#>

$ErrorActionPreference = "Stop"
$REPO_URL = "https://github.com/yong-agent/bulu-agent.git"
$INSTALL_DIR = Join-Path $HOME "bulu-agent"

Write-Host ""
Write-Host "  =============================" -ForegroundColor Cyan
Write-Host "   BuLu Agent - Installer" -ForegroundColor Cyan
Write-Host "  =============================" -ForegroundColor Cyan
Write-Host ""

# --- Check prerequisites ---------------------------------------------------

Write-Host "[1/4] Checking prerequisites..." -ForegroundColor Yellow

$python = Get-Command python -ErrorAction SilentlyContinue
if (-not $python) {
    Write-Host "  ERROR: python not found. Install Python 3.10+ first." -ForegroundColor Red
    Write-Host "  https://www.python.org/downloads/" -ForegroundColor DarkGray
    exit 1
}
$pyVer = & python --version 2>&1
Write-Host "  Python: $pyVer" -ForegroundColor Green

$git = Get-Command git -ErrorAction SilentlyContinue
if (-not $git) {
    Write-Host "  WARNING: git not found. Will skip clone step." -ForegroundColor Yellow
    Write-Host "  Install git: https://git-scm.com/downloads" -ForegroundColor DarkGray
}
else {
    $gitVer = & git --version 2>&1
    Write-Host "  Git: $gitVer" -ForegroundColor Green
}

# --- Clone or locate repo --------------------------------------------------

Write-Host ""
Write-Host "[2/4] Setting up project..." -ForegroundColor Yellow

$projectDir = $null

# If running from inside the repo already
if (Test-Path (Join-Path $PWD "pyproject.toml")) {
    Write-Host "  Already in project directory: $PWD" -ForegroundColor Green
    $projectDir = $PWD.Path
}
elseif (Test-Path (Join-Path $PWD "requirements.txt")) {
    Write-Host "  Already in project directory: $PWD" -ForegroundColor Green
    $projectDir = $PWD.Path
}
elseif ($git) {
    if (Test-Path $INSTALL_DIR) {
        Write-Host "  Directory exists: $INSTALL_DIR" -ForegroundColor Green
        $projectDir = $INSTALL_DIR
    }
    else {
        Write-Host "  Cloning repository to $INSTALL_DIR ..."
        git clone $REPO_URL $INSTALL_DIR
        $projectDir = $INSTALL_DIR
    }
}
else {
    Write-Host "  ERROR: Not in project dir and git is not available." -ForegroundColor Red
    Write-Host "  Please cd into the bulu-agent directory and re-run." -ForegroundColor Red
    exit 1
}

Set-Location $projectDir
Write-Host "  Working directory: $projectDir" -ForegroundColor Green

# --- Install dependencies --------------------------------------------------

Write-Host ""
Write-Host "[3/4] Installing dependencies..." -ForegroundColor Yellow

& python -m pip install --upgrade pip --quiet 2>$null
& python -m pip install . --quiet
if ($LASTEXITCODE -ne 0) {
    Write-Host "  ERROR: pip install failed." -ForegroundColor Red
    exit 1
}
Write-Host "  Dependencies installed." -ForegroundColor Green

# --- Run setup wizard -------------------------------------------------------

Write-Host ""
Write-Host "[4/4] Launching setup wizard..." -ForegroundColor Yellow
Write-Host ""

& bulu setup

Write-Host ""
Write-Host "  =============================" -ForegroundColor Cyan
Write-Host "   Installation complete!" -ForegroundColor Green
Write-Host "   Run:  bulu run" -ForegroundColor Green
Write-Host "  =============================" -ForegroundColor Cyan
Write-Host ""
