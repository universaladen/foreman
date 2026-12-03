# Remove Foreman for the current Windows user.
#
#   powershell -ExecutionPolicy Bypass -File uninstall.ps1
#
# Your data (projects, history, memory, settings) is kept unless you pass -RemoveData.
# API keys saved in Windows Credential Manager are not touched: delete them first with
# 'foreman provider delete-key NAME' if you want them gone.
[CmdletBinding()]
param(
    [switch]$RemoveData
)

$ErrorActionPreference = "Stop"

# "DoNotVerify": without it Windows returns nothing for a profile that has no such folder yet.
$menu = [Environment]::GetFolderPath("Programs", "DoNotVerify")
if ($menu) {
    $shortcut = Join-Path $menu "Foreman.lnk"
    if (Test-Path $shortcut) {
        Remove-Item $shortcut
        Write-Host "Start menu shortcut removed."
    }
}

if (Get-Command uv -ErrorAction SilentlyContinue) {
    & uv tool uninstall foreman
    if ($LASTEXITCODE -ne 0) { Write-Host "uv had nothing called foreman to remove." }
} else {
    Write-Host "uv is not available; the program files were not removed." -ForegroundColor Yellow
}

$data = if ($env:FOREMAN_HOME) { $env:FOREMAN_HOME } else { Join-Path $env:LOCALAPPDATA "Foreman" }
if ($RemoveData) {
    if (Test-Path $data) {
        $answer = Read-Host "Delete all Foreman data in $data ? Type yes to confirm"
        if ($answer -eq "yes") {
            Remove-Item -Recurse -Force $data
            Write-Host "Data removed."
        } else {
            Write-Host "Data kept."
        }
    }
} else {
    Write-Host "Your data was kept in $data"
}
