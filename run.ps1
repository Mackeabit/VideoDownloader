$ErrorActionPreference = 'Stop'
& "$PSScriptRoot/.venv/Scripts/python.exe" -B "$PSScriptRoot/scripts/launch_app.py"
exit $LASTEXITCODE
