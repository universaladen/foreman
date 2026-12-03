# Build both ways of installing Foreman into dist\release\.
#
#   powershell -ExecutionPolicy Bypass -File packaging\build-release.ps1
#
#   dist\release\installer\    wheel, pinned library versions and install scripts
#   dist\release\standalone\   a folder with foreman.exe and foreman-desktop.exe
[CmdletBinding()]
param(
    [switch]$SkipStandalone
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
Set-Location $root
$release = Join-Path $root "dist\release"
$installer = Join-Path $release "installer"
if (Test-Path $release) { Remove-Item -Recurse -Force $release }
New-Item -ItemType Directory -Force $installer | Out-Null

function Assert-Success([string]$what) {
    if ($LASTEXITCODE -ne 0) { throw "$what failed with exit code $LASTEXITCODE" }
}

Write-Host "== Installer package"
& uv build --wheel --out-dir $installer
Assert-Success "uv build"
Remove-Item (Join-Path $installer ".gitignore") -ErrorAction SilentlyContinue
& uv export --frozen --no-dev --no-emit-project --no-hashes --output-file (Join-Path $installer "constraints.txt") | Out-Null
Assert-Success "uv export"
Copy-Item (Join-Path $root "packaging\install.ps1"), (Join-Path $root "packaging\uninstall.ps1") $installer
Copy-Item (Join-Path $root "docs\install.md"), (Join-Path $root "LICENSE") $installer

if (-not $SkipStandalone) {
    Write-Host "== Standalone program"
    & uv run --group packaging pyinstaller --noconfirm --clean --distpath $release `
        --workpath (Join-Path $root "build\pyinstaller") (Join-Path $root "packaging\foreman.spec")
    Assert-Success "PyInstaller"
    Copy-Item (Join-Path $root "docs\install.md"), (Join-Path $root "LICENSE") (Join-Path $release "standalone")
}

Get-ChildItem $installer | Select-Object Name, Length | Format-Table -AutoSize
if (-not $SkipStandalone) {
    $size = (Get-ChildItem (Join-Path $release "standalone") -Recurse -File | Measure-Object Length -Sum).Sum
    Write-Host ("Standalone folder: {0:N0} MB" -f ($size / 1MB))
}
