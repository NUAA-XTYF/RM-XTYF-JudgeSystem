param([string]$Python = "")
$ErrorActionPreference = "Stop"
$projectDir = Split-Path $PSScriptRoot -Parent
Set-Location -LiteralPath $projectDir
if (-not $Python) { $Python = Join-Path $projectDir ".venv\Scripts\python.exe" }
if (-not (Test-Path -LiteralPath $Python)) {
    throw "Create .venv and install requirements-dev.txt first."
}
$originalBuildPath = $env:PATH
try {
    # Codex's PDF tooling ships ICU with version-suffixed symbols. Qt on
    # Windows requires the system ICU ABI; do not collect the PDF tool's DLL.
    $env:PATH = (($originalBuildPath -split ";") | Where-Object { $_ -notlike "*codex-runtimes*" }) -join ";"
    & $Python -m PyInstaller --clean --noconfirm --onedir --windowed --hidden-import serial.urlhandler.protocol_loop --name RM-XTYF-JudgeSystem launcher.py
    $buildExit = $LASTEXITCODE
} finally {
    $env:PATH = $originalBuildPath
}
if ($buildExit -ne 0) { throw "PyInstaller failed." }
$releaseDir = Join-Path $projectDir "dist\RM-XTYF-JudgeSystem"
Copy-Item -LiteralPath (Join-Path $projectDir "scenarios") -Destination $releaseDir -Recurse -Force
Copy-Item -LiteralPath (Join-Path $projectDir "docs") -Destination $releaseDir -Recurse -Force
Copy-Item -LiteralPath (Join-Path $projectDir "README.md") -Destination $releaseDir -Force
Write-Output "Built: $releaseDir\RM-XTYF-JudgeSystem.exe"
