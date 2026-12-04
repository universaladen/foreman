"""Phase 8's exit criterion: every control performs a real action.

Each control is registered by name when the screen is built. Every other desktop test
presses controls through the same names and records them. This test, which runs last,
fails if the app has a control no test has used, or if a test names one that does not
exist. Adding a button without a test that presses it makes this test fail.
"""

from pathlib import Path

import pytest
from desk import COVERED, Desk, desk_fixture, programs_fixture, qapp_fixture  # noqa: F401

NEEDED_MODULES = {
    "test_desktop_activity_memory_settings.py",
    "test_desktop_agents_models.py",
    "test_desktop_dashboard.py",
    "test_desktop_home.py",
    "test_desktop_projects.py",
    "test_desktop_safety.py",
    "test_desktop_workflow.py",
}


def test_every_control_in_the_app_was_used_by_a_test(
    desk: Desk, request: pytest.FixtureRequest
) -> None:
    collected = {Path(str(item.fspath)).name for item in request.session.items}
    if not collected >= NEEDED_MODULES:
        pytest.skip("run the whole desktop folder to check that every control was used")
    existing = desk.window.ctx.controls.names()
    assert existing - COVERED == set(), "controls no test has used"
    assert COVERED - existing == set(), "tests name controls that do not exist"


def test_there_are_controls_on_every_screen(desk: Desk) -> None:
    names = desk.window.ctx.controls.names()
    assert {name.split(".")[0] for name in names} == {*desk.window.pages, "window"}
    assert len(names) >= 40
