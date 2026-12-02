$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Root

if (-not (Test-Path ".venv\Scripts\python.exe")) {
    Write-Error "Virtual environment .venv not found. Create it with: python -m venv .venv && .\.venv\Scripts\pip install -r requirements.txt"
}

& .\.venv\Scripts\python.exe run_local.py @args
