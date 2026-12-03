# Installing Foreman

Foreman runs on Windows 11, for the current user. Neither way below needs administrator rights, and Foreman refuses to run engines or checks if you give it them.

## What the computer needs

| | Installer package | Standalone folder |
|---|---|---|
| [Git for Windows](https://git-scm.com/download/win) | required | required |
| [uv](https://docs.astral.sh/uv/) | required | not needed |
| Python | uv downloads 3.12 if missing | included |
| Internet during install | yes (Python packages) | no |
| Agent plugins | supported | not supported |

To have agents do work you also need at least one model: [Ollama](https://ollama.com) with a model that supports tools, Claude Code 2.1.295 or newer signed in with a Claude plan, or an API key for a hosted provider. Docker is only needed for the optional sandbox.

## Installer package

Unpack the `installer` folder, open PowerShell in it and run:

```powershell
powershell -ExecutionPolicy Bypass -File install.ps1
```

It installs the pinned library versions with uv, adds uv's program folder to your user `PATH` (skip with `-NoPathChange`), creates a Start menu shortcut called Foreman (skip with `-NoShortcut`) and runs `foreman doctor`. Open a new terminal afterwards so the new `PATH` applies.

`-ExecutionPolicy Bypass` applies only to that one command; it does not change your computer's policy.

To update, run the new package's `install.ps1`. To remove:

```powershell
powershell -ExecutionPolicy Bypass -File uninstall.ps1
```

## Standalone folder

Copy the `standalone` folder somewhere you can write to, for example `%LOCALAPPDATA%\Programs\Foreman`. Run `foreman-desktop.exe` for the app, or `foreman.exe` in a terminal. Keep the files together. To remove it, delete the folder.

The programs are not code-signed, so Windows SmartScreen or antivirus software may warn about them. If you did not build them yourself or get them from a source you trust, do not run them.

## Check the computer

```powershell
foreman doctor
```

It lists what is present, what is optional and which features need it, and exits with an error only if something required is missing.

## Your data

Projects, history, memory, settings and logs live in `%LOCALAPPDATA%\Foreman` (or `FOREMAN_HOME`). Installing, updating and removing the programs leaves them alone; `uninstall.ps1 -RemoveData` deletes them after asking. API keys are in Windows Credential Manager; remove them with `foreman provider delete-key NAME`.

Foreman does not move data between computers: project paths and git branches are specific to the machine.

## First steps

With the standalone folder, run these from inside it and type `.\foreman.exe` instead of `foreman`.

```powershell
foreman project add C:\path\to\your\repo --name shop
foreman project allow shop ollama
```

Set your preferred model in `%LOCALAPPDATA%\Foreman\config.toml`:

```toml
[routing]
default = ["ollama:qwen3.5:4b"]
```

Then see the [README](../README.md#using-it) for plans, runs, reviews and reports.

## Building the packages

From a source checkout:

```powershell
powershell -ExecutionPolicy Bypass -File packaging\build-release.ps1
```

The results are in `dist\release\`. Each build replaces that folder.

To check both packages:

```powershell
powershell -ExecutionPolicy Bypass -File packaging\verify-release.ps1
```

It installs and runs each one with new, empty user folders: add a project, load a plan, do the work by hand, verify, review, report, roll back, start the desktop app and, for the installer, uninstall.

## What has been tested

On 2026-12-03, on Windows 11 Home with Python 3.12 and Git 2.39.1 already installed for the whole computer:

- both packages passed the checks above with empty user folders;
- the standalone build completed a real task with a local model (`qwen3.5:4b` through Ollama).

Not tested: a different or freshly installed computer, uv downloading Python, the `PATH` change (the check skips it, because it would alter the real user settings), and how SmartScreen or antivirus software treats a downloaded copy.
