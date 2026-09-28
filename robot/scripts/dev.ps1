# PowerShell helpers for the dev host.
# Usage:  ./dev.ps1 <command>   (e.g. tests, ruff, env, demo, diagnose)

param([Parameter(Position=0)] [string] $Command = "help")

$VENV = $env:PIE_VENV
if (-not $VENV) { $VENV = "C:\Users\kaush\.venvs\pie-venv" }
$PY = Join-Path $VENV "Scripts\python.exe"
$ROOT = Split-Path -Parent $PSScriptRoot

function Invoke-Py([string[]]$Args) {
    & $PY @Args
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}

switch ($Command) {
    "tests"   { Invoke-Py @("-m", "pytest", (Join-Path $ROOT "robot\tests"), "-q") }
    "ruff"    { Invoke-Py @("-m", "ruff", "check", (Join-Path $ROOT "robot\app"), (Join-Path $ROOT "robot\tests"), (Join-Path $ROOT "robot\scripts")) }
    "env"     { Invoke-Py @("-m", "app.cli", "env") }
    "demo"    { Invoke-Py @("-m", "app.cli", "demo") }
    "diagnose"{ Invoke-Py @("-m", "app.cli", "diagnose") }
    "ollama"  { Invoke-Py @("-m", "app.cli", "ollama-smoke") }
    default   { Write-Host "usage: ./dev.ps1 <tests|ruff|env|demo|diagnose|ollama>" }
}