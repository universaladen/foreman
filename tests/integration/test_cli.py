import builtins
import io
import json
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest

from conftest import CHECK_VALUE, PYTHON
from foreman import __version__
from foreman.cli.main import main
from foreman.cli.render import clean
from foreman.config.paths import AppPaths
from foreman.core.executor import Assignment
from foreman.core.routing import ListRouter
from foreman.domain.backend import HealthState, HealthStatus
from foreman.domain.errors import AuthenticationError
from foreman.domain.run import Usage
from foreman.domain.task import Task
from foreman.service.app import Foreman
from foreman.service.engines import Engines
from protocols import Call, OpenAIWords
from support import ScriptedExecutor, set_value
from web_stub import MemoryVault, Reply, web_stub


@pytest.fixture(autouse=True)
def home(paths: AppPaths, monkeypatch: pytest.MonkeyPatch) -> Iterator[AppPaths]:
    monkeypatch.setenv("FOREMAN_HOME", str(paths.root))
    yield paths


Cli = pytest.CaptureFixture[str]


def cli(capsys: Cli, *args: str, code: int = 0) -> str:
    result = main(list(args))
    captured = capsys.readouterr()
    assert result == code, captured.out + captured.err
    return captured.out + captured.err


def write_plan(folder: Path) -> Path:
    # A JSON array of strings is also a valid TOML array.
    path = folder / "plan.toml"
    path.write_text(
        'objective = "Raise the value"\n'
        "[[task]]\n"
        'key = "raise"\n'
        'title = "Raise value"\n'
        'description = "Set VALUE to 2"\n'
        "writes = true\n"
        'scope = ["app.py"]\n'
        f'check = [{{ description = "is 2", run = {json.dumps(list(CHECK_VALUE))} }},\n'
        '         { description = "you agree", manual = true }]\n'
        "[[task]]\n"
        'key = "later"\n'
        'title = "Follow up"\n'
        'description = "After"\n'
        "writes = false\n"
        'depends_on = ["raise"]\n'
        'check = [{ description = "fine", manual = true }]\n',
        encoding="utf-8",
    )
    return path


def word_after(text: str, marker: str) -> str:
    return text.split(marker, 1)[1].split()[0].strip(")")


def test_complete_session(capsys: Cli, repo: Path, tmp_path: Path) -> None:
    assert "no projects yet" in cli(capsys, "project", "list")
    assert "no objectives yet" in cli(capsys, "status")
    assert "added shop" in cli(capsys, "project", "add", str(repo), "--name", "shop")
    assert "shop" in cli(capsys, "project", "list")

    out = cli(capsys, "plan", "load", "shop", str(write_plan(tmp_path)), "--yes")
    assert "will run on this computer" in out
    assert "0/2 done" in out
    name = "task_" + out.rsplit("done", 1)[1].split("task_", 1)[1].split()[0]
    assert "Raise value" in cli(capsys, "status", word_after(out, "shop | "))

    assert "next:" in cli(capsys, "task", "show", name)
    out = cli(capsys, "task", "start", name)
    workspace = Path(out.split("worktree: ", 1)[1].splitlines()[0])
    assert f"foreman task submit {name}" in out

    set_value(workspace, 3)
    out = cli(capsys, "task", "submit", name, code=1)
    assert "[FAILED] is 2" in out
    assert "exit code: 1" in out

    cli(capsys, "task", "start", name)
    set_value(workspace, 2)
    out = cli(capsys, "task", "submit", name)
    assert "[passed] is 2" in out
    assert "git -C" in out
    check = word_after(out, "CHECK = ")

    out = cli(capsys, "task", "review", name, "--approve")
    assert "awaiting your sign-off" in out
    out = cli(capsys, "task", "signoff", name, check, "--approve", "--note", "good")
    assert "status: done" in out
    assert "1/2 done" in cli(capsys, "status")

    events = cli(capsys, "events", "--task", name, "--limit", "100")
    assert "task.integrated" in events
    assert "nothing needed recovering" in cli(capsys, "recover")


def test_flags_reject_cancel_and_retry(capsys: Cli, repo: Path, tmp_path: Path) -> None:
    cli(capsys, "project", "add", str(repo))
    out = cli(capsys, "plan", "load", "project", str(write_plan(tmp_path)), "--yes")
    name = "task_" + out.rsplit("done", 1)[1].split("task_", 1)[1].split()[0]

    for _ in range(3):
        out = cli(capsys, "task", "start", name)
        workspace = Path(out.split("worktree: ", 1)[1].splitlines()[0])
        set_value(workspace, 2)
        (workspace / f"extra{_}.py").write_text("x", encoding="utf-8")
        out = cli(capsys, "task", "submit", name)
        assert "OUTSIDE SCOPE" in out
        assert "--accept-flagged" in out
        error = cli(capsys, "task", "review", name, "--reject", "no", "--accept-flagged", code=1)
        assert "only applies to an approval" in error
        cli(capsys, "task", "review", name, "--reject", "remove the extra file")
    assert "foreman task retry" in cli(capsys, "task", "show", name)
    assert "is now ready" in cli(capsys, "task", "retry", name)
    assert "cancelled" in cli(capsys, "task", "cancel", name)


@pytest.mark.parametrize(("answer", "code"), [("y", 0), ("n", 1), ("", 1), (None, 1)])
def test_plan_needs_confirmation(
    capsys: Cli,
    repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    answer: str | None,
    code: int,
) -> None:
    def respond(prompt: str) -> str:
        if answer is None:
            raise EOFError
        return answer

    monkeypatch.setattr(builtins, "input", respond)
    cli(capsys, "project", "add", str(repo))
    cli(capsys, "plan", "load", "project", str(write_plan(tmp_path)), code=code)
    loaded = "0/2 done" in cli(capsys, "status")
    assert loaded is (code == 0)


def test_errors_are_plain_messages(capsys: Cli, tmp_path: Path) -> None:
    out = cli(capsys, "task", "show", "task_nothing", code=1)
    assert out.startswith("error: no task matches")
    assert "Traceback" not in out
    assert "not a git repository" in cli(capsys, "project", "add", str(tmp_path), code=1)


def test_unexpected_errors_are_logged_not_dumped(
    capsys: Cli, monkeypatch: pytest.MonkeyPatch, home: AppPaths
) -> None:
    def explode(*args: object) -> None:
        raise ZeroDivisionError("secret detail")

    monkeypatch.setattr(Foreman, "projects", explode)
    out = cli(capsys, "project", "list", code=2)
    assert "unexpected ZeroDivisionError" in out
    assert "secret detail" not in out
    assert "secret detail" in (home.logs / "foreman.jsonl").read_text(encoding="utf-8")


def test_follow_stops_on_ctrl_c(capsys: Cli, repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cli(capsys, "project", "add", str(repo))

    def interrupt(seconds: float) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr("foreman.cli.main.time.sleep", interrupt)
    assert "project.added" in cli(capsys, "events", "--follow", code=130)


def engines_with(
    monkeypatch: pytest.MonkeyPatch, executor: ScriptedExecutor, health: HealthState
) -> None:
    """Offer a scripted engine under Claude Code's name, with a fixed health report."""
    executor.backend_id = "claude-code"

    def router(self: Engines, using: str | None = None) -> ListRouter:
        return ListRouter((executor,))

    monkeypatch.setattr(Engines, "router", router)

    async def check(runner: object, cwd: Path, *, live: bool) -> HealthStatus:
        return HealthStatus(backend_id="claude-code", state=health, detail=f"live={live}")

    monkeypatch.setattr("foreman.service.app.check_health", check)


def loaded(capsys: Cli, repo: Path, tmp_path: Path) -> str:
    cli(capsys, "project", "add", str(repo), "--name", "shop")
    out = cli(capsys, "plan", "load", "shop", str(write_plan(tmp_path)), "--yes")
    return "task_" + out.rsplit("done", 1)[1].split("task_", 1)[1].split()[0]


def test_run_needs_consent_then_does_the_work(
    capsys: Cli, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def work(assignment: Assignment) -> None:
        assignment.report.session("s", "model-x")
        assignment.report.activity("session", model="model-x", resumed=True)
        assignment.report.activity("message", text="working\x1b[2J on it")
        assignment.report.activity("tool", name="Edit", target="app.py")
        assignment.report.activity("denied", name="Write", target="x")
        assignment.report.activity("retry", attempt=1, error="overloaded")
        assignment.report.activity("notice", text="a notice")
        assignment.report.usage(Usage(input_tokens=12, output_tokens=3))
        set_value(assignment.workspace, 2)

    engines_with(monkeypatch, ScriptedExecutor(work), HealthState.HEALTHY)
    name = loaded(capsys, repo, tmp_path)

    out = cli(capsys, "run", code=1)
    assert "no task was attempted" in out
    assert "must first allow an engine" in out
    assert "claude-code" in out
    assert "unknown backend" in cli(capsys, "project", "allow", "shop", "other", code=1)
    assert "now be sent to claude-code" in cli(capsys, "project", "allow", "shop", "claude-code")

    out = cli(capsys, "run", name)
    for expected in (
        "using model-x (resumed)",
        "says: working[2J on it",
        "Edit app.py",
        "BLOCKED Write x",
        "retrying after overloaded",
        "a notice",
        "check passed",
        "now reviewing",
        "review the results",
    ):
        assert expected in out
    shown = cli(capsys, "task", "show", name)
    assert "claude-code  succeeded  12 in / 3 out tokens" in shown
    assert "cannot be started now" in cli(capsys, "run", name, code=1)
    assert "no engine" in cli(capsys, "project", "deny", "shop", "claude-code")


def test_run_reports_a_refused_account(
    capsys: Cli, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(assignment: Assignment) -> None:
        raise AuthenticationError("subscription refused", backend_id="claude-code")

    engines_with(monkeypatch, ScriptedExecutor(refuse), HealthState.HEALTHY)
    name = loaded(capsys, repo, tmp_path)
    cli(capsys, "project", "allow", "shop", "claude-code")
    out = cli(capsys, "run", code=1)
    assert "stopped using claude-code: authentication: subscription refused" in out
    assert "foreman backend check --live" in out
    assert "authentication: subscription refused" in cli(capsys, "task", "show", name)


def test_claude_health_is_reported(capsys: Cli, monkeypatch: pytest.MonkeyPatch) -> None:
    executor = ScriptedExecutor()
    engines_with(monkeypatch, executor, HealthState.UNAUTHENTICATED)
    assert "unauthenticated" in cli(capsys, "backend", "check", code=1)
    assert "live=False" in cli(capsys, "backend", "check", code=1)
    assert "may count toward" in cli(capsys, "backend", "check", "--live", code=1)
    assert executor.seen == []


def test_provider_commands(
    capsys: Cli, repo: Path, tmp_path: Path, home: AppPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = MemoryVault()
    monkeypatch.setattr("foreman.security.credentials.WinVaultKeyring", lambda: vault)
    key = "cli-key-" + "R5t" * 10
    with web_stub() as stub:
        stub.routes["/models"] = Reply({"data": [{"id": "big"}]})
        home.ensure()
        home.config_file.write_text(
            f'[routing]\ndefault = ["lab:big"]\n[providers.lab]\ntype = "openai-compatible"\n'
            f'base_url = "{stub.url}"\nrequires_key = true\n',
            encoding="utf-8",
        )
        assert "(set base_url)" in cli(capsys, "provider", "list")

        monkeypatch.setattr("sys.stdin", io.StringIO(f"{key}\n"))
        out = cli(capsys, "provider", "set-key", "lab")
        assert "Credential Manager" in out and key not in out

        class Terminal(io.StringIO):
            def isatty(self) -> bool:
                return True

        monkeypatch.setattr("sys.stdin", Terminal())
        monkeypatch.setattr("getpass.getpass", lambda prompt: key)
        cli(capsys, "provider", "set-key", "lab")
        assert list(vault.saved.values()) == [key]

        assert "saved" in cli(capsys, "provider", "list")
        assert "big" in cli(capsys, "provider", "models", "lab")
        assert "1 models" in cli(capsys, "backend", "check", "lab")
        assert "may count toward" in cli(
            capsys, "backend", "check", "lab", "--model", "big", code=1
        )

        name = loaded(capsys, repo, tmp_path)
        out = cli(capsys, "route", name, code=1)
        assert "would use: nothing" in out and "does not allow" in out
        cli(capsys, "project", "allow", "shop", "lab")
        assert "would use: lab:big" in cli(capsys, "route", name)
        assert "no automatic attempts yet" in cli(capsys, "usage")

        words = OpenAIWords()
        edit = {"file_path": "app.py", "content": "VALUE = 2\n"}
        stub.replies = [words.reply("", (Call("Write", edit),)), words.reply("Done.")]
        out = cli(capsys, "run", name, "--using", "lab:big")
        assert "now reviewing" in out and "Write app.py" in out
        out = cli(capsys, "usage")
        assert "lab:big: 1 attempts, 200 in / 40 out tokens, cost unknown" in out

        assert "key removed" in cli(capsys, "provider", "delete-key", "lab")
        assert "no key was saved" in cli(capsys, "provider", "delete-key", "lab")
        for log in home.logs.rglob("*"):
            if log.is_file():
                assert key not in log.read_text(encoding="utf-8", errors="replace")
        assert key not in (home.root / "foreman.db").read_bytes().decode("utf-8", "replace")


def test_a_failed_provider_run_points_to_the_key(
    capsys: Cli, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(assignment: Assignment) -> None:
        raise AuthenticationError("bad key", backend_id="openai")

    executor = ScriptedExecutor(refuse)
    engines_with(monkeypatch, executor, HealthState.HEALTHY)
    executor.backend_id = "openai"
    name = loaded(capsys, repo, tmp_path)
    cli(capsys, "project", "allow", "shop", "openai")
    out = cli(capsys, "run", name, code=1)
    assert "stopped using openai: authentication: bad key" in out
    assert "foreman provider set-key openai" in out


def test_cancel_says_when_the_engine_was_only_asked(
    capsys: Cli, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    name = loaded(capsys, repo, tmp_path)
    task = Foreman.cancel_task

    def still_running(app: Foreman, reference: str) -> Task:
        return app.task_detail(reference).task

    monkeypatch.setattr(Foreman, "cancel_task", still_running)
    assert "asked the engine to stop" in cli(capsys, "task", "cancel", name)
    monkeypatch.setattr(Foreman, "cancel_task", task)


def test_terminal_control_characters_are_removed() -> None:
    assert clean("a\x1b[31mred\x07\x9b0m\r\nb\tc") == "a[31mred0m\nb\tc"


def test_module_entry_point_reports_its_version() -> None:
    result = subprocess.run(  # noqa: S603
        [PYTHON, "-m", "foreman", "--version"], capture_output=True, text=True, check=True
    )
    assert result.stdout.strip() == f"foreman {__version__}"
