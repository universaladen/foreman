"""The ``foreman`` command."""

import argparse
import asyncio
import getpass
import io
import logging
import sys
import time
from collections.abc import Callable, Sequence
from pathlib import Path

from foreman import __version__
from foreman.cli import render
from foreman.config.paths import AppPaths
from foreman.domain.errors import ForemanError
from foreman.domain.events import Event
from foreman.service.app import Foreman

log = logging.getLogger(__name__)

_FOLLOW_SECONDS = 1.0

Handler = Callable[[Foreman, argparse.Namespace], int]


def _say(text: str) -> None:
    print(text)


def _project_add(app: Foreman, args: argparse.Namespace) -> int:
    project = app.add_project(Path(args.folder), args.name)
    _say(render.clean(f"added {project.name}  {project.id}\n  {project.root_path}"))
    return 0


def _project_list(app: Foreman, args: argparse.Namespace) -> int:
    projects = app.projects()
    for project in projects:
        _say(render.clean(f"{render.short(project.id)}  {project.name}  {project.root_path}"))
    if not projects:
        _say("no projects yet: foreman project add FOLDER")
    return 0


def _project_consent(app: Foreman, args: argparse.Namespace) -> int:
    project = app.set_backend_allowed(args.project, args.backend, args.allowed)
    allowed = ", ".join(project.enabled_backends) or "no engine"
    _say(render.clean(f"{project.name}: content may now be sent to {allowed}"))
    if args.allowed:
        _say("Files from this project's tasks can be sent to that provider when it works on them.")
    return 0


def _backend_check(app: Foreman, args: argparse.Namespace) -> int:
    live = args.live or bool(args.model)
    if live:
        _say("sending one very small request, which may count toward limits or cost...")
    status = asyncio.run(app.check_backend(args.backend, live=live, model=args.model))
    _say(render.health(status))
    return 0 if status.state.value == "healthy" else 1


def _run(app: Foreman, args: argparse.Namespace) -> int:
    _say("Working. Hosted providers use your plan limits or API credit. Ctrl+C stops.\n")

    def show(record: Event) -> None:
        if line := render.progress(record):
            _say(line)

    unsubscribe = app.subscribe(show)
    try:
        report = asyncio.run(app.run(args.task, args.using))
    finally:
        unsubscribe()
    _say("")
    _say(render.run_report(report))
    latest = {task.id: task for task in report.attempted}
    succeeded = all(task.status.value == "reviewing" for task in latest.values())
    return 0 if succeeded and not (report.refused or report.waiting) else 1


def _route(app: Foreman, args: argparse.Namespace) -> int:
    view = app.route(args.task)
    _say(render.route(view))
    return 0 if view.chosen else 1


def _provider_list(app: Foreman, args: argparse.Namespace) -> int:
    _say(render.providers(app.providers.overview()))
    return 0


def _provider_models(app: Foreman, args: argparse.Namespace) -> int:
    models = asyncio.run(app.providers.models(args.provider))
    _say(render.clean("\n".join(models)) or "no models reported")
    return 0


def _read_secret() -> str:
    """Ask without echoing. A key is never accepted as a command-line argument."""
    if sys.stdin is not None and sys.stdin.isatty():
        return getpass.getpass("API key (hidden): ")
    return sys.stdin.readline().rstrip("\r\n")


def _provider_set_key(app: Foreman, args: argparse.Namespace) -> int:
    host = app.providers.set_key(args.provider, _read_secret())
    _say(f"saved in Windows Credential Manager; it will only be sent to {host}")
    return 0


def _provider_delete_key(app: Foreman, args: argparse.Namespace) -> int:
    removed = app.providers.delete_key(args.provider)
    _say("key removed" if removed else "no key was saved for that provider")
    return 0


def _agent_list(app: Foreman, args: argparse.Namespace) -> int:
    _say(render.agents(app.agents.overview(), app.agents.problems))
    return 1 if app.agents.problems else 0


def _agent_show(app: Foreman, args: argparse.Namespace) -> int:
    _say(render.agent_record(app.agents.record(args.agent)))
    return 0


def _agent_export(app: Foreman, args: argparse.Namespace) -> int:
    sys.stdout.write(app.agents.export(args.agent))
    return 0


def _memory_add(app: Foreman, args: argparse.Namespace) -> int:
    entry = app.memory.add(args.project, args.kind, args.title, args.text)
    _say(f"remembered {entry.id[:12]}: {entry.title}")
    return 0


def _memory_list(app: Foreman, args: argparse.Namespace) -> int:
    _say(render.memory_list(app.memory.entries(args.project)))
    return 0


def _memory_search(app: Foreman, args: argparse.Namespace) -> int:
    _say(render.memory_hits(app.memory.search(args.project, " ".join(args.question))))
    return 0


def _memory_show(app: Foreman, args: argparse.Namespace) -> int:
    _say(render.memory_entry(app.memory.show(args.entry)))
    return 0


def _memory_approve(app: Foreman, args: argparse.Namespace) -> int:
    _say(f"approved: {app.memory.approve(args.entry).title}")
    return 0


def _memory_forget(app: Foreman, args: argparse.Namespace) -> int:
    _say(f"forgot: {app.memory.forget(args.entry).title}")
    return 0


def _approval_list(app: Foreman, args: argparse.Namespace) -> int:
    items = app.approvals(pending_only=not args.all, project_reference=args.project)
    _say(render.approvals(items, {p.id: p.name for p in app.projects()}))
    return 0


def _approval_decide(app: Foreman, args: argparse.Namespace) -> int:
    detail = asyncio.run(app.decide_approval(args.approval, approved=args.approved))
    _say("approved" if args.approved else "refused")
    if detail:
        _say(render.clean(f"{render.short(detail.task.id)} is now {detail.task.status}"))
    return 0


def _approval_revoke(app: Foreman, args: argparse.Namespace) -> int:
    app.revoke_approval(args.approval)
    _say("withdrawn; you will be asked again before that command runs")
    return 0


def _rollback(app: Foreman, args: argparse.Namespace) -> int:
    _say(render.rollback(app.plan_rollback(args.task)))
    if not (args.yes or _confirm("Roll back?")):
        _say("nothing changed")
        return 1
    done = app.roll_back(args.task)
    _say(f"rolled back; {len(done.reopen)} task(s) reopened")
    return 0


def _log_verify(app: Foreman, args: argparse.Namespace) -> int:
    check = app.verify_log()
    if check.broken_at is not None:
        _say(f"the activity log was altered: it no longer matches at event {check.broken_at}")
        return 1
    older = (
        f"; {check.older} older events were written before checking began" if check.older else ""
    )
    _say(f"the activity log is intact: {check.checked} events checked{older}")
    return 0


def _project_sandbox(app: Foreman, args: argparse.Namespace) -> int:
    project = app.set_sandbox(args.project, None if args.off else args.docker)
    if project.sandbox_image:
        _say(f"{project.name}: checks now run in a container of {project.sandbox_image}")
    else:
        _say(f"{project.name}: checks run on this computer")
    return 0


def _doctor(app: Foreman, args: argparse.Namespace) -> int:
    findings = asyncio.run(app.doctor())
    _say(render.findings(findings))
    return 1 if render.has_missing(findings) else 0


def _usage(app: Foreman, args: argparse.Namespace) -> int:
    _say(render.usage(app.usage()))
    return 0


def _confirm(question: str) -> bool:
    try:
        return input(f"{question} [y/N] ").strip().lower() in ("y", "yes")
    except EOFError:
        return False


def _plan_load(app: Foreman, args: argparse.Namespace) -> int:
    spec = app.read_plan(Path(args.plan))
    _say(render.plan(spec))
    _say("\nThe commands above will run on this computer, with your rights, when work is checked.")
    _say("Loading the plan allows exactly those commands for this project.")
    if not (args.yes or _confirm("Load this plan?")):
        _say("not loaded")
        return 1
    _say("")
    _say(render.board(app.create_objective(args.project, spec, approve_commands=True)))
    return 0


def _plan_draft(app: Foreman, args: argparse.Namespace) -> int:
    out = Path(args.out)
    if out.exists() and not args.force:
        _say(f"{out} already exists; choose another with --out, or pass --force")
        return 1
    _say("Drafting a plan. The project-manager agent reads the project; this uses your engine.\n")

    def show(record: Event) -> None:
        if line := render.progress(record):
            _say(line)

    unsubscribe = app.subscribe(show)
    try:
        draft = asyncio.run(app.draft_plan(args.project, " ".join(args.goal), args.using))
    finally:
        unsubscribe()
    _say("")
    _say(render.plan(draft.plan))
    _say("\nA model wrote this plan. Read it, especially the commands: they will run on this")
    _say("computer, with your rights, when each task's work is checked.")
    if not (args.yes or _confirm("Save this plan?")):
        app.finish_draft(draft.task_id, keep=False)
        _say("discarded")
        return 1
    app.finish_draft(draft.task_id, keep=True)
    out.write_text(draft.text, encoding="utf-8")
    _say(f"saved to {out}. Edit it if you like, then: foreman plan load {args.project} {out}")
    return 0


def _report(app: Foreman, args: argparse.Namespace) -> int:
    text = render.report(app.report(args.objective))
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
        _say(f"report written to {args.out}")
    else:
        sys.stdout.write(text)
    return 0


def _status(app: Foreman, args: argparse.Namespace) -> int:
    boards = app.boards(args.objective)
    _say("\n\n".join(render.board(board) for board in boards) or "no objectives yet")
    return 0


def _task_show(app: Foreman, args: argparse.Namespace) -> int:
    _say(render.task_detail(app.task_detail(args.task)))
    return 0


def _task_start(app: Foreman, args: argparse.Namespace) -> int:
    _say(render.task_detail(app.start_task(args.task)))
    return 0


def _task_submit(app: Foreman, args: argparse.Namespace) -> int:
    detail = asyncio.run(app.submit_task(args.task))
    _say(render.task_detail(detail))
    # A failing exit code lets scripts see that verification did not pass.
    return 0 if detail.task.status.value == "reviewing" else 1


def _task_signoff(app: Foreman, args: argparse.Namespace) -> int:
    detail = app.sign_off(args.task, args.check, approved=args.approve, note=args.note)
    _say(render.task_detail(detail))
    return 0


def _task_review(app: Foreman, args: argparse.Namespace) -> int:
    approved = args.reject is None
    if args.accept_flagged and not approved:
        raise ForemanError("--accept-flagged only applies to an approval")
    detail = app.review_task(
        args.task,
        approved=approved,
        findings=tuple(args.reject or ()),
        accept_flagged=args.accept_flagged,
    )
    _say(render.task_detail(detail))
    return 0


def _task_cancel(app: Foreman, args: argparse.Namespace) -> int:
    task = app.cancel_task(args.task)
    verb = "cancelled" if task.status.value == "cancelled" else "asked the engine to stop"
    _say(render.clean(f"{verb} {render.short(task.id)}  {task.title}"))
    return 0


def _task_retry(app: Foreman, args: argparse.Namespace) -> int:
    task = app.retry_task(args.task)
    _say(render.clean(f"{render.short(task.id)} is now {task.status}  {task.title}"))
    return 0


def _recover(app: Foreman, args: argparse.Namespace) -> int:
    recovered = asyncio.run(app.recover())
    for task in recovered:
        _say(render.clean(f"{render.short(task.id)} is now {task.status}  {task.title}"))
    if not recovered:
        _say("nothing needed recovering")
    return 0


def _events(app: Foreman, args: argparse.Namespace) -> int:
    last = 0
    while True:
        for sequence, record in app.events(after=last, task_reference=args.task, limit=args.limit):
            _say(render.event(sequence, record))
            last = sequence
        if not args.follow:
            return 0
        time.sleep(_FOLLOW_SECONDS)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="foreman", description="Local AI engineering workspace.")
    parser.add_argument("--version", action="version", version=f"foreman {__version__}")
    top = parser.add_subparsers(required=True, metavar="COMMAND")

    def command(
        group: "argparse._SubParsersAction[argparse.ArgumentParser]",
        name: str,
        handler: Handler,
        help_text: str,
    ) -> argparse.ArgumentParser:
        sub = group.add_parser(name, help=help_text, description=help_text)
        sub.set_defaults(handler=handler)
        return sub

    def group(name: str, help_text: str) -> "argparse._SubParsersAction[argparse.ArgumentParser]":
        sub = top.add_parser(name, help=help_text, description=help_text)
        return sub.add_subparsers(required=True, metavar="ACTION")

    projects = group("project", "manage projects")
    add = command(projects, "add", _project_add, "register a git repository")
    add.add_argument("folder")
    add.add_argument("--name")
    command(projects, "list", _project_list, "list projects")
    for name, allowed, help_text in (
        ("allow", True, "let an engine receive this project's content"),
        ("deny", False, "stop an engine receiving this project's content"),
    ):
        consent = command(projects, name, _project_consent, help_text)
        consent.add_argument("project", help="project name or id")
        consent.add_argument("backend", help="for example claude-code")
        consent.set_defaults(allowed=allowed)
    sandbox = command(projects, "sandbox", _project_sandbox, "choose where checks run")
    sandbox.add_argument("project", help="project name or id")
    where = sandbox.add_mutually_exclusive_group(required=True)
    where.add_argument("--docker", metavar="IMAGE", help="a Docker image you have already pulled")
    where.add_argument("--off", action="store_true", help="run checks on this computer")

    asks = group("approval", "answer Foreman's requests to run commands")
    listing = command(asks, "list", _approval_list, "list requests waiting for you")
    listing.add_argument("--all", action="store_true", help="include answered ones")
    listing.add_argument("--project", help="only this project")
    for name, approved, help_text in (
        ("approve", True, "allow the command"),
        ("deny", False, "refuse the command"),
    ):
        answer = command(asks, name, _approval_decide, help_text)
        answer.add_argument("approval", help="request id")
        answer.set_defaults(approved=approved)
    command(asks, "revoke", _approval_revoke, "withdraw an approval").add_argument("approval")

    logs = group("log", "check the activity log")
    command(logs, "verify", _log_verify, "has the log been altered?")

    command(top, "doctor", _doctor, "check this computer has what Foreman needs")

    undo = command(top, "rollback", _rollback, "undo accepted work on Foreman's branches")
    undo.add_argument("task", help="a finished task")
    undo.add_argument("--yes", action="store_true", help="do not ask for confirmation")

    backends = group("backend", "check AI engines")
    check = command(backends, "check", _backend_check, "is an engine ready?")
    check.add_argument("backend", nargs="?", default="claude-code")
    check.add_argument(
        "--live", action="store_true", help="also send one very small request to prove it works"
    )
    check.add_argument("--model", help="model to test (implies --live)")

    providers = group("provider", "manage model providers and their keys")
    command(providers, "list", _provider_list, "list providers")
    for name, handler, help_text in (
        ("models", _provider_models, "list a provider's models"),
        ("set-key", _provider_set_key, "save an API key (you are asked for it)"),
        ("delete-key", _provider_delete_key, "remove a saved API key"),
    ):
        command(providers, name, handler, help_text).add_argument("provider")

    agents = group("agent", "see the agents and what each may do")
    command(agents, "list", _agent_list, "list agents")
    for name, handler, help_text in (
        ("show", _agent_show, "show an agent in full"),
        ("export", _agent_export, "print an agent as TOML to save and edit as your own"),
    ):
        command(agents, name, handler, help_text).add_argument("agent")

    memory = group("memory", "what Foreman remembers about a project")
    note = command(memory, "add", _memory_add, "tell Foreman something every task should know")
    note.add_argument("project", help="project name or id")
    note.add_argument("title")
    note.add_argument("--text", required=True, help="the details")
    note.add_argument(
        "--kind",
        default="decision",
        help="architecture, decision, lesson or bug (default decision)",
    )
    command(memory, "list", _memory_list, "list what is remembered").add_argument("project")
    look = command(memory, "search", _memory_search, "find notes matching a question")
    look.add_argument("project")
    look.add_argument("question", nargs="+")
    for name, handler, help_text in (
        ("show", _memory_show, "show a note in full"),
        ("approve", _memory_approve, "confirm a note is right"),
        ("forget", _memory_forget, "delete a note"),
    ):
        command(memory, name, handler, help_text).add_argument("entry", help="note id")

    run = command(top, "run", _run, "have engines work on ready tasks")
    run.add_argument("task", nargs="?", help="only this task")
    run.add_argument(
        "--using", metavar="BACKEND[:MODEL]", help="use only this, ignoring your routing"
    )

    route = command(top, "route", _route, "show which engine would take a task")
    route.add_argument("task")
    command(top, "usage", _usage, "show tokens and estimated cost by engine")

    plans = group("plan", "load plans")
    load = command(plans, "load", _plan_load, "create an objective from a plan file")
    load.add_argument("project", help="project name or id")
    load.add_argument("plan", help="TOML plan file")
    load.add_argument("--yes", action="store_true", help="do not ask for confirmation")

    draft = command(plans, "draft", _plan_draft, "have an agent propose a plan for a goal")
    draft.add_argument("project", help="project name or id")
    draft.add_argument("goal", nargs="+", help="what you want done, in your own words")
    draft.add_argument("--out", default="plan.toml", help="where to save it (default plan.toml)")
    draft.add_argument("--force", action="store_true", help="replace the file if it exists")
    draft.add_argument("--yes", action="store_true", help="save without asking")
    draft.add_argument(
        "--using", metavar="BACKEND[:MODEL]", help="use only this, ignoring your routing"
    )

    summary = command(top, "report", _report, "report on an objective: work, cost, what needs you")
    summary.add_argument("objective", nargs="?", help="default: the newest")
    summary.add_argument("--out", help="write the report to this file")

    status = command(top, "status", _status, "show objectives and their tasks")
    status.add_argument("objective", nargs="?")

    tasks = group("task", "work on tasks")
    for name, handler, help_text in (
        ("show", _task_show, "show a task and what it needs"),
        ("start", _task_start, "begin a task by hand in its own worktree"),
        ("submit", _task_submit, "check your work"),
        ("cancel", _task_cancel, "abandon a task"),
        ("retry", _task_retry, "give a blocked task another chance"),
    ):
        command(tasks, name, handler, help_text).add_argument("task")

    signoff = command(tasks, "signoff", _task_signoff, "judge a manual check")
    signoff.add_argument("task")
    signoff.add_argument("check")
    verdict = signoff.add_mutually_exclusive_group(required=True)
    verdict.add_argument("--approve", action="store_true")
    verdict.add_argument("--reject", dest="approve", action="store_false")
    signoff.add_argument("--note", default="")

    review = command(tasks, "review", _task_review, "accept or reject verified work")
    review.add_argument("task")
    decision = review.add_mutually_exclusive_group(required=True)
    decision.add_argument("--approve", action="store_true")
    decision.add_argument("--reject", nargs="+", metavar="FINDING")
    review.add_argument(
        "--accept-flagged",
        action="store_true",
        help="also accept out-of-scope changes, deleted tests or an empty change",
    )

    command(top, "recover", _recover, "resolve work interrupted by a crash")

    events = command(top, "events", _events, "show the activity log")
    events.add_argument("--task")
    events.add_argument("--limit", type=int, default=50, choices=range(1, 1001), metavar="N")
    events.add_argument("--follow", action="store_true", help="keep watching; Ctrl+C stops")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            # A character the console cannot show must not crash a command.
            stream.reconfigure(errors="replace")
    args = build_parser().parse_args(argv)
    handler: Handler = args.handler
    try:
        with Foreman.open(AppPaths.resolve()) as app:
            try:
                return handler(app, args)
            except ForemanError:
                raise
            except Exception as error:
                # Logged (and redacted) while logging is still open.
                log.exception("command failed")
                sys.stderr.write(
                    f"unexpected {type(error).__name__}; details in {app.paths.logs}\n"
                )
                return 2
    except ForemanError as error:
        sys.stderr.write(render.clean(f"error: {error}") + "\n")
        return 1
    except KeyboardInterrupt:
        return 130
