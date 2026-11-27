param([string]$Python = 'python')

$ErrorActionPreference = 'Stop'
Push-Location -LiteralPath $PSScriptRoot
try {
    $options = @('--noconfirm', '--clean', '--onefile', '--noupx')
    & $Python -m PyInstaller @options --console --name Flow4D-DICOM-Sorter sort_flow4d.py
    if ($LASTEXITCODE -ne 0) { throw 'CLI build failed' }
    & $Python -m PyInstaller @options --windowed --name Flow4D-DICOM-Initializer desktop.py
    if ($LASTEXITCODE -ne 0) { throw 'Desktop build failed' }
} finally {
    Pop-Location
}
