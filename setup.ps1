$ErrorActionPreference = "Stop"

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    throw "uv is required. Install it from https://docs.astral.sh/uv/."
}

uv sync --all-groups
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

if (Test-Path .git) {
    uv run pre-commit install
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} else {
    Write-Output "Dependencies installed. Run 'git init' before installing pre-commit hooks."
}
