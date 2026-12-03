# Prove that both release packages work on an empty user profile.
#
#   powershell -ExecutionPolicy Bypass -File packaging\verify-release.ps1
#
# Windows Home has no Windows Sandbox, so "empty profile" means new, empty folders for
# the user profile, application data and uv's tool folders, and no git identity. Python
# and Git installed for the whole computer are still found, and uv's download cache is
# reused. Nothing outside the temporary folder is installed or changed.
[CmdletBinding()]
param(
    [ValidateSet("both", "installer", "standalone")]
    [string]$Only = "both"
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$release = Join-Path $root "dist\release"
$base = Join-Path ([IO.Path]::GetTempPath()) ("foreman-release-" + [guid]::NewGuid().ToString("N").Substring(0, 8))
$cache = (& uv cache dir).Trim()
$saved = @{}
foreach ($name in "USERPROFILE", "HOME", "APPDATA", "LOCALAPPDATA", "FOREMAN_HOME", "UV_TOOL_DIR",
    "UV_TOOL_BIN_DIR", "UV_CACHE_DIR", "VIRTUAL_ENV", "PATH", "QT_QPA_PLATFORM", "GIT_CONFIG_NOSYSTEM") {
    $saved[$name] = [Environment]::GetEnvironmentVariable($name)
}
$results = New-Object System.Collections.Generic.List[string]

function Use-EmptyProfile([string]$folder) {
    $env:USERPROFILE = Join-Path $folder "user"
    $env:HOME = $env:USERPROFILE
    $env:APPDATA = Join-Path $env:USERPROFILE "AppData\Roaming"
    $env:LOCALAPPDATA = Join-Path $env:USERPROFILE "AppData\Local"
    $env:UV_TOOL_DIR = Join-Path $folder "tools"
    $env:UV_TOOL_BIN_DIR = Join-Path $folder "bin"
    $env:UV_CACHE_DIR = $cache
    $env:GIT_CONFIG_NOSYSTEM = "1"
    $env:FOREMAN_HOME = $null
    $env:VIRTUAL_ENV = $null
    # The development environment must not be visible to what is being tested.
    $env:PATH = (($saved["PATH"] -split ";") | Where-Object { $_ -and ($_ -notlike "$root*") }) -join ";"
    New-Item -ItemType Directory -Force $env:APPDATA, $env:LOCALAPPDATA | Out-Null
}

function Invoke-Step([string]$what, [string]$program, [string[]]$arguments) {
    $previous = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    $output = & $program @arguments 2>&1 | Out-String
    $code = $LASTEXITCODE
    $ErrorActionPreference = $previous
    if ($code -ne 0) { throw "$what failed (exit $code):`n$output" }
    $results.Add("ok   $what")
    return $output
}

function Test-Workflow([string]$label, [string]$foreman, [string]$desktop, [string]$folder) {
    $repo = Join-Path $folder "repo"
    New-Item -ItemType Directory $repo | Out-Null
    [IO.File]::WriteAllText((Join-Path $repo "app.py"), "VALUE = 1`n")
    Invoke-Step "$label git init" "git" @("-C", $repo, "init", "-q", "-b", "main") | Out-Null
    Invoke-Step "$label git add" "git" @("-C", $repo, "-c", "core.autocrlf=false", "add", "-A") | Out-Null
    Invoke-Step "$label first commit" "git" @("-C", $repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "start") | Out-Null

    $plan = Join-Path $folder "plan.toml"
    $text = "objective = `"Release check`"`n[[task]]`nkey = `"raise`"`ntitle = `"Raise the value`"`ndescription = `"Set VALUE to 2`"`nwrites = true`nscope = [`"app.py`"]`n[[task.check]]`ndescription = `"value is 2`"`nrun = [`"py`", `"-3.12`", `"-c`", `"import app; assert app.VALUE == 2`"]`n"
    [IO.File]::WriteAllText($plan, $text)

    $doctor = Invoke-Step "$label doctor" $foreman @("doctor")
    Write-Host $doctor
    Invoke-Step "$label project add" $foreman @("project", "add", $repo, "--name", "shop") | Out-Null
    $agents = Invoke-Step "$label agent list (built-in definitions packaged)" $foreman @("agent", "list")
    if ($agents -notmatch "reviewer") { throw "$label the built-in agents are missing" }
    Invoke-Step "$label plan load" $foreman @("plan", "load", "shop", $plan, "--yes") | Out-Null
    $status = Invoke-Step "$label status" $foreman @("status")
    $task = [regex]::Match($status, "task_\w+").Value
    Invoke-Step "$label task start" $foreman @("task", "start", $task) | Out-Null
    $data = Join-Path $env:LOCALAPPDATA "Foreman"
    $worktree = Join-Path $data "worktrees\$((Get-ChildItem (Join-Path $data 'worktrees') -Directory | Select-Object -First 1).Name)"
    [IO.File]::WriteAllText((Join-Path $worktree "app.py"), "VALUE = 2`n")
    $submitted = Invoke-Step "$label submit and run the check (no git identity configured)" $foreman @("task", "submit", $task)
    if ($submitted -notmatch "status: reviewing") { throw "$label the work was not verified:`n$submitted" }
    $done = Invoke-Step "$label review" $foreman @("task", "review", $task, "--approve")
    if ($done -notmatch "status: done") { throw "$label the task did not finish:`n$done" }
    $report = Invoke-Step "$label report" $foreman @("report")
    if ($report -notmatch "1 of 1 tasks done") { throw "$label unexpected report:`n$report" }
    $memory = Invoke-Step "$label memory" $foreman @("memory", "list", "shop")
    if ($memory -notmatch "history") { throw "$label nothing was remembered" }
    Invoke-Step "$label log verify" $foreman @("log", "verify") | Out-Null
    Invoke-Step "$label rollback" $foreman @("rollback", $task, "--yes") | Out-Null

    $env:QT_QPA_PLATFORM = "offscreen"
    $window = Start-Process -FilePath $desktop -ArgumentList "--check-start" -PassThru
    if (-not $window.WaitForExit(90000)) { $window.Kill(); throw "$label the desktop app did not exit" }
    if ($window.ExitCode -ne 0) { throw "$label the desktop app failed with exit code $($window.ExitCode)" }
    $results.Add("ok   $label desktop app starts and closes")
    $env:QT_QPA_PLATFORM = $saved["QT_QPA_PLATFORM"]
}

try {
    New-Item -ItemType Directory $base | Out-Null

    if ($Only -ne "standalone") {
        $folder = Join-Path $base "installer"
        Use-EmptyProfile $folder
        $package = Join-Path $folder "package"
        Copy-Item (Join-Path $release "installer") $package -Recurse
        # The Start menu shortcut is tested too, so first be sure it cannot land in the real one.
        $menu = [Environment]::GetFolderPath("Programs", "DoNotVerify")
        if (-not $menu.StartsWith($env:USERPROFILE, [StringComparison]::OrdinalIgnoreCase)) { throw "installer: the Start menu folder ($menu) is not inside the temporary profile" }
        # -NoPathChange: the user PATH lives in the registry, which a temporary profile cannot isolate.
        Invoke-Step "installer: install.ps1" "powershell" @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", (Join-Path $package "install.ps1"), "-NoPathChange") | Out-Null
        $shortcut = Join-Path $menu "Foreman.lnk"
        if (-not (Test-Path $shortcut)) { throw "installer: no Start menu shortcut at $shortcut" }
        $results.Add("ok   installer: Start menu shortcut created")
        $foreman = Join-Path $env:UV_TOOL_BIN_DIR "foreman.exe"
        $desktop = Join-Path $env:UV_TOOL_BIN_DIR "foreman-desktop.exe"
        Test-Workflow "installer:" $foreman $desktop $folder
        Invoke-Step "installer: uninstall.ps1" "powershell" @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", (Join-Path $package "uninstall.ps1")) | Out-Null
        if (Test-Path $foreman) { throw "installer: foreman.exe is still there after uninstalling" }
        if (Test-Path $shortcut) { throw "installer: the Start menu shortcut is still there after uninstalling" }
        if (-not (Test-Path (Join-Path $env:LOCALAPPDATA "Foreman\foreman.db"))) { throw "installer: uninstalling removed the data" }
        $results.Add("ok   installer: program removed, data kept")
    }

    if ($Only -ne "installer") {
        $folder = Join-Path $base "standalone"
        Use-EmptyProfile $folder
        $program = Join-Path $folder "Foreman"
        Copy-Item (Join-Path $release "standalone") $program -Recurse
        $foreman = Join-Path $program "foreman.exe"
        Test-Workflow "standalone:" $foreman (Join-Path $program "foreman-desktop.exe") $folder

        # Claude Code's safety hook is the program itself in a standalone build.
        $space = Join-Path $folder "space"
        New-Item -ItemType Directory $space | Out-Null
        $policy = Join-Path $folder "policy.json"
        [IO.File]::WriteAllText($policy, (@{ workspace = $space; writable = $true; scope = @("a.txt") } | ConvertTo-Json -Compress))
        foreach ($case in @(@("a.txt", "allow"), @("..\outside.txt", "deny"))) {
            $request = @{ tool_name = "Write"; tool_input = @{ file_path = (Join-Path $space $case[0]); content = "x" } } | ConvertTo-Json -Compress
            $answer = $request | & $foreman --foreman-claude-hook $policy
            if ($answer -notmatch "`"permissionDecision`": ?`"$($case[1])`"") { throw "standalone: hook said $answer for $($case[0])" }
            $results.Add("ok   standalone: safety hook answers '$($case[1])' for $($case[0])")
        }
        # The message on standard error is expected here; Windows PowerShell would treat it as a failure.
        $ErrorActionPreference = "Continue"
        "not json" | & $foreman --foreman-claude-hook $policy 2>$null | Out-Null
        $code = $LASTEXITCODE
        $ErrorActionPreference = "Stop"
        if ($code -ne 2) { throw "standalone: a broken request did not block (exit $code)" }
        $results.Add("ok   standalone: safety hook blocks when it cannot decide")
    }

    $results | ForEach-Object { Write-Host $_ }
    Write-Host "`nAll release checks passed." -ForegroundColor Green
}
catch {
    $results | ForEach-Object { Write-Host $_ }
    Write-Host "`nFAILED: $_" -ForegroundColor Red
    $failed = $true
}
finally {
    foreach ($name in $saved.Keys) { [Environment]::SetEnvironmentVariable($name, $saved[$name]) }
    Start-Sleep -Seconds 2
    Get-ChildItem $base -Recurse -Force -ErrorAction SilentlyContinue | Where-Object { $_.Attributes -band [IO.FileAttributes]::ReadOnly } | ForEach-Object { $_.Attributes = "Normal" }
    Remove-Item $base -Recurse -Force -ErrorAction SilentlyContinue
}
if ($failed) { exit 1 }
