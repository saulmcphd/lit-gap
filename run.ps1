$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

if (-not (Test-Path ".venv")) {
    Write-Host "Creating virtual environment..."
    py -3 -m venv .venv
}

& ".\.venv\Scripts\python.exe" -m pip install --quiet --disable-pip-version-check -r requirements.txt

if (-not (Test-Path ".env")) {
    Copy-Item ".env.example" ".env"
    Write-Host ""
    Write-Host "Created .env — open it and paste your ANTHROPIC_API_KEY, then re-run run.ps1" -ForegroundColor Yellow
    Write-Host "(Get a key at https://platform.claude.com/settings/keys)" -ForegroundColor Yellow
    Write-Host ""
    notepad .env
    exit
}

Start-Process "http://127.0.0.1:8756"
& ".\.venv\Scripts\python.exe" -m uvicorn app.main:app --port 8756
