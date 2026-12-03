# 0013: Two packages, an installer script and a standalone folder

Status: accepted, 2026-12-03. The user chose to ship both.

## Decision

- **Installer package:** a wheel, a constraints file exported from `uv.lock`, and `install.ps1` / `uninstall.ps1`. `uv tool install` puts Foreman in its own environment for the current user. No administrator rights.
- **Standalone folder:** built with PyInstaller as one folder holding `foreman.exe` and `foreman-desktop.exe`, with Python and the libraries inside. Git is still required.
- Neither is code-signed, and the executables are not compressed.

## Choices made while building

- A standalone build has no `python -m`, so `foreman.exe` also serves as Claude Code's safety hook, selected by a private first argument.
- The standalone programs restore Windows' normal DLL search before starting other programs, so a project's own tools do not pick up Foreman's libraries.
- `foreman doctor` says what a computer has and which features need what is missing.
- Uninstalling keeps the user's data unless asked, and confirmed, otherwise.
- `packaging/verify-release.ps1` runs both packages with new, empty user folders.

## Consequences

- Agent plugins work only with the installer package or from source.
- Unsigned programs may be flagged by SmartScreen or antivirus software.
- The installer needs the internet (or a filled uv cache) to fetch libraries.
- "Clean profile" was checked with temporary user folders on the development computer, which already has Python and Git. A fresh computer has not been tried.
