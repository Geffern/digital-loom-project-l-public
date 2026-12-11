$ErrorActionPreference = 'Stop'
$projectPython = Join-Path $PSScriptRoot '..\.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $projectPython)) {
    throw 'Set up the Python environment from README.md first.'
}
Push-Location $PSScriptRoot
try {
    & $projectPython -X utf8 -m langgraph_cli dev --host 127.0.0.1 --no-browser @args
    exit $LASTEXITCODE
} finally {
    Pop-Location
}
