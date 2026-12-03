# Install Foreman for the current Windows user. No administrator rights are needed.
#
#   powershell -ExecutionPolicy Bypass -File install.ps1
#
# It needs Git and uv (https://docs.astral.sh/uv/). uv downloads Python 3.12 if the
# computer has none, and Foreman's libraries from the Python Package Index.
[CmdletBinding()]
param(
    # Do not create a Start menu shortcut.
    [switch]$NoShortcut,
    # Do not add uv's program folder to your user PATH.
    [switch]$NoPathChange
)

$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path

function Stop-WithMessage([string]$message) {
    Write-Host $message -ForegroundColor Red
    exit 1
}

foreach ($needed in @(@("git", "https://git-scm.com/download/win"), @("uv", "https://docs.astral.sh/uv/"))) {
    if (-not (Get-Command $needed[0] -ErrorAction SilentlyContinue)) {
        Stop-WithMessage "Foreman needs '$($needed[0])'. Install it from $($needed[1]) and run this again."
    }
}

$wheel = Get-ChildItem -Path $here -Filter "foreman-*.whl" | Select-Object -First 1
if (-not $wheel) { Stop-WithMessage "No foreman-*.whl next to this script." }

$arguments = @("tool", "install", "--force", "--python", "3.12")
$pins = Join-Path $here "constraints.txt"
if (Test-Path $pins) { $arguments += @("--constraints", $pins) }
$arguments += $wheel.FullName

Write-Host "Installing $($wheel.Name) ..."
& uv @arguments
if ($LASTEXITCODE -ne 0) { Stop-WithMessage "uv could not install Foreman (exit code $LASTEXITCODE)." }

$bin = (& uv tool dir --bin).Trim()
$program = Join-Path $bin "foreman.exe"
$window = Join-Path $bin "foreman-desktop.exe"
if (-not (Test-Path $program)) { Stop-WithMessage "Installed, but $program is missing." }

if (-not $NoPathChange) {
    # Adds uv's program folder to your user PATH, so 'foreman' works in new terminals.
    & uv tool update-shell
}

if (-not $NoShortcut -and (Test-Path $window)) {
    # "DoNotVerify": without it Windows returns nothing for a profile that has no such folder yet.
    $menu = [Environment]::GetFolderPath("Programs", "DoNotVerify")
    if ($menu) {
        New-Item -ItemType Directory -Force $menu | Out-Null
        $shell = New-Object -ComObject WScript.Shell
        $shortcut = $shell.CreateShortcut((Join-Path $menu "Foreman.lnk"))
        $shortcut.TargetPath = $window
        $shortcut.Description = "Foreman: local AI engineering workspace"
        $shortcut.Save()
        Write-Host "Start menu shortcut created."
    } else {
        Write-Host "No Start menu folder was found, so no shortcut was created." -ForegroundColor Yellow
    }
}

Write-Host ""
& $program doctor
Write-Host ""
Write-Host "Installed. Command line: $program"
Write-Host "Desktop app:    $window"
