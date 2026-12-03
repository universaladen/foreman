# 0011: The desktop app is a thin client of the service layer

Status: accepted, 2026-12-02

## Decision

- Qt (PySide6) is used only inside `foreman.desktop`. An import rule stops every other package from importing it, and stops the desktop package from reaching below the service.
- Anything that decides or stores something is a service method, so the command line and the app behave the same. Where a screen needed logic that lived in the command line (report text, control-character stripping) it was moved to a shared layer.
- Slow work runs on one background asyncio thread. Results come back as signals. Nothing slow runs on the window's thread.
- The window polls the newest event number once a second rather than being pushed events, so it also notices changes made by another process, such as a command typed meanwhile.
- A control exists only if it does something. Features not built yet (autonomy levels, permissions, approvals, rollback, milestones, an architecture view, a terminal) are described in text on the screen, not drawn as buttons.
- Every control is registered by name, and a test fails if one is not pressed by some test.

## Consequences

- The window is simple and testable without a display: tests drive the real widgets headlessly and answer dialogs from a script.
- A once-a-second poll means a change can take up to a second to show. That is cheap and simple, and enough here.
- Because pages are thin, a mistake in the service shows up identically in both front ends, and is tested once.
- What the tests cannot judge is how the app looks and feels. That was checked by looking at screenshots, including one on the real display in dark mode, but not by a designer or over time.
