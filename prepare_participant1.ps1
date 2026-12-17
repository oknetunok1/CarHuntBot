$ErrorActionPreference = "Stop"

Write-Host "[1/4] Updating uv.lock for the added FastAPI dependencies..."
uv lock
if ($LASTEXITCODE -ne 0) { throw "uv lock failed" }

Write-Host "[2/4] Installing project and development dependencies..."
uv sync --locked
if ($LASTEXITCODE -ne 0) { throw "uv sync failed" }

Write-Host "[3/5] Running Python tests..."
uv run pytest -q
if ($LASTEXITCODE -ne 0) { throw "pytest failed" }

Write-Host "[4/5] Running Ruff..."
uv run ruff check .
if ($LASTEXITCODE -ne 0) { throw "ruff check failed" }

Write-Host "[5/5] Checking Mini App JavaScript syntax..."
if (Get-Command node -ErrorAction SilentlyContinue) {
    node --check web/app.js
    if ($LASTEXITCODE -ne 0) { throw "JavaScript syntax check failed" }
} else {
    Write-Warning "Node.js is not installed; skipped node --check web/app.js"
}

Write-Host "Participant 1 setup and checks completed."
