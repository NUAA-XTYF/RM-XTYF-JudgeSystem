$ErrorActionPreference = "Stop"
$projectDir = Split-Path $PSScriptRoot -Parent
Set-Location -LiteralPath $projectDir
& (Join-Path $projectDir ".venv\Scripts\python.exe") -m rm_judge_sim
exit $LASTEXITCODE
