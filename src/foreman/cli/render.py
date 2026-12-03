"""Turn service results into terminal text."""

from foreman.core.plan import PlanSpec
from foreman.core.rollback import RollbackPlan
from foreman.domain.agent import AgentDefinition
from foreman.domain.backend import HealthStatus
from foreman.domain.base import MANUAL_BACKEND
from foreman.domain.events import Event
from foreman.domain.memory import MemoryEntry, MemoryHit
from foreman.domain.safety import ActionKind, Approval
from foreman.domain.task import CommandCheck, SummaryCheck, Task, TaskStatus
from foreman.security.display import clean as clean
from foreman.service.agents import AgentRecord, AgentView
from foreman.service.app import ObjectiveBoard, RouteView, RunReport, TaskDetail, UsageLine
from foreman.service.doctor import Finding, Level
from foreman.service.providers import ProviderView
from foreman.service.reports import ObjectiveReport
from foreman.service.reports import markdown as _markdown

_OUTPUT_LINES = 25
_SUMMARY_LINES = 40


def short(identifier: str) -> str:
    prefix, _, rest = identifier.partition("_")
    return f"{prefix}_{rest[:8]}"


def plan(spec: PlanSpec) -> str:
    lines = [f"Objective: {spec.objective}", ""]
    for task in spec.task:
        access = f"may change {', '.join(task.scope)}" if task.writes else "read-only"
        lines.append(f"  {task.key}: {task.title}  [{task.agent}, {access}]")
        if task.depends_on:
            lines.append(f"      after: {', '.join(task.depends_on)}")
        for check in task.check:
            if check.mentions:
                what = f"the summary must mention {list(check.mentions)}"
            elif check.plan:
                what = "the reply must contain a valid plan"
            else:
                what = "you confirm" if check.run is None else f"runs {list(check.run)}"
            lines.append(f"      check: {check.description} ({what})")
    return clean("\n".join(lines))


def health(status: HealthStatus) -> str:
    return clean(f"{status.backend_id}: {status.state} - {status.detail}")


def progress(record: Event) -> str | None:
    """A live line for events worth watching during a run."""
    data = record.payload
    subject = short(record.task_id) if record.task_id else ""
    match record.type:
        case "run.started":
            text = f"attempt {data.get('attempt')} started"
        case "engine.session":
            resumed = " (resumed)" if data.get("resumed") else ""
            text = f"using {data.get('model') or 'default model'}{resumed}"
        case "engine.message":
            text = f"says: {data.get('text')}"
        case "engine.tool":
            text = f"{data.get('name')} {data.get('target')}"
        case "engine.denied":
            text = f"BLOCKED {data.get('name')} {data.get('target')}"
        case "engine.retry":
            text = f"retrying after {data.get('error')} (try {data.get('attempt')})"
        case "engine.notice":
            text = str(data.get("text"))
        case "approval.requested":
            text = f"needs your approval to {data.get('summary')}"
        case "check.recorded":
            text = f"check {'passed' if data.get('passed') else 'FAILED'}"
        case "task.status_changed":
            detail = f" - {data['detail']}" if data.get("detail") else ""
            text = f"now {data.get('to')}{detail}"
        case _:
            return None
    return clean(f"  {subject}  {' '.join(str(text).split())}")


def run_report(report: RunReport) -> str:
    lines = []
    latest = {task.id: task for task in report.attempted}
    for task in latest.values():
        lines.append(f"{short(task.id)}  {task.status:<10} {task.title}")
    if not latest:
        lines.append("no task was attempted")
    for backend, reason in report.paused.items():
        lines.append(f"stopped using {backend}: {reason}")
        if reason.startswith("authentication"):
            if backend == "claude-code":
                lines.append(
                    "  fix the account or sign in again with 'claude auth login', confirm with "
                    "'foreman backend check --live', then retry any blocked task"
                )
            else:
                lines.append(f"  check the key: foreman provider set-key {backend}")
    for task_id, reason in report.refused.items():
        lines.append(f"{short(task_id)} could not start: {reason}")
    for task_id, reason in report.waiting.items():
        lines.append(f"{short(task_id)} has no engine: {reason}")
    for project, backends in report.needs_consent:
        lines.append(f"project '{project.name}' must first allow an engine, for example:")
        lines += [f"  foreman project allow {short(project.id)} {b}" for b in backends]
    if any(task.status is TaskStatus.REVIEWING for task in latest.values()):
        lines.append("review the results with: foreman task show TASK")
    if any(task.status is TaskStatus.AWAITING_APPROVAL for task in latest.values()):
        lines.append("some tasks wait for your approval: foreman approval list")
    return clean("\n".join(lines))


def route(view: RouteView) -> str:
    lines = [f"{short(view.task.id)}  {view.task.title}  (agent: {view.task.agent})"]
    lines.append(f"would use: {view.chosen or 'nothing'}")
    lines.append(f"because: {view.reason}")
    lines.append("preference order:")
    lines += [f"  {number}. {name} - {state}" for number, (name, state) in enumerate(view.order, 1)]
    return clean("\n".join(lines))


def providers(views: list[ProviderView]) -> str:
    lines = [f"{'name':<14} {'type':<18} {'key':<11} address"]
    lines += [
        f"{v.name:<14} {v.type:<18} {v.key:<11} {v.base_url or '(set base_url)'}" for v in views
    ]
    return clean("\n".join(lines))


def usage(entries: list[UsageLine]) -> str:
    if not entries:
        return "no automatic attempts yet"
    lines = []
    for entry in entries:
        cost = (
            "cost unknown"
            if entry.estimated_cost_usd is None
            else f"about ${entry.estimated_cost_usd:.4f}"
        )
        line = (
            f"{entry.engine}: {entry.attempts} attempts, {entry.input_tokens} in / "
            f"{entry.output_tokens} out tokens, {cost}"
        )
        if entry.unreported:
            line += f" ({entry.unreported} reported no tokens)"
        lines.append(line)
    lines.append("Costs are estimates. For a subscription they are not what you are billed.")
    return clean("\n".join(lines))


def _task_line(task: Task) -> str:
    line = f"  {short(task.id)}  {task.status:<10} {task.agent:<14} {task.title}"
    return f"{line}\n{'':17}{task.status_detail}" if task.status_detail else line


def board(view: ObjectiveBoard) -> str:
    done = sum(task.status is TaskStatus.DONE for task in view.tasks)
    lines = [
        f"{view.project.name} | {short(view.objective.id)} | {done}/{len(view.tasks)} done",
        f"  {view.objective.text}",
        f"  accepted work: branch {view.integration_branch}",
        *(_task_line(task) for task in view.tasks),
    ]
    return clean("\n".join(lines))


def _next_steps(detail: TaskDetail) -> list[str]:
    task, name = detail.task, short(detail.task.id)
    match task.status:
        case TaskStatus.READY | TaskStatus.REWORK:
            return [
                f"foreman run {name}          (an AI engine does it)",
                f"foreman task start {name}   (you do it)",
            ]
        case TaskStatus.RUNNING if detail.runs[-1].backend_id == MANUAL_BACKEND:
            return [
                f"make your changes in {detail.workspace}",
                f"foreman task submit {name}",
            ]
        case TaskStatus.VERIFYING:
            return [f"foreman task submit {name}   (resumes an interrupted verification)"]
        case TaskStatus.REVIEWING:
            steps = []
            diff = detail.evidence.diff if detail.evidence else None
            if diff and diff.changed_paths:
                steps.append(
                    f'git -C "{detail.project.root_path}" diff '
                    f"{diff.base_commit[:12]} {diff.head_commit[:12]}"
                )
            if any("sign-off" in blocker for blocker in detail.blockers):
                steps.append(
                    f"foreman task signoff {name} CHECK --approve   (for each manual check)"
                )
            flagged = diff is not None and bool(
                diff.flagged_paths or (task.writes_files and not diff.changed_paths)
            )
            option = " --accept-flagged" if flagged else ""
            steps.append(f"foreman task review {name} --approve{option}")
            steps.append(f'foreman task review {name} --reject "what is wrong"')
            return steps
        case TaskStatus.BLOCKED:
            return [f"foreman task retry {name}", f"foreman task cancel {name}"]
        case TaskStatus.AWAITING_APPROVAL:
            return [
                "foreman approval list",
                "foreman approval approve ID   (or: deny ID)",
                f"foreman task cancel {name}",
            ]
        case _:
            return []


def task_detail(detail: TaskDetail) -> str:
    task = detail.task
    lines = [
        f"{task.id}  {task.title}",
        f"status: {task.status}   agent: {task.agent}   "
        f"attempts: {task.attempts}/{task.max_attempts}",
    ]
    if task.status_detail:
        lines.append(f"reason: {task.status_detail}")
    lines += ["", task.description, ""]
    lines.append(f"may change: {', '.join(task.file_scope) or 'nothing (read-only)'}")
    if task.depends_on:
        lines.append(f"after: {', '.join(short(d) for d in task.depends_on)}")
    if detail.workspace:
        lines.append(f"worktree: {detail.workspace}")

    lines.append("checks:")
    for check in task.acceptance_checks:
        evidence = detail.evidence
        if isinstance(check, CommandCheck):
            result = evidence.check_result(check.id) if evidence else None
            state = "not run" if result is None else "passed" if result.passed else "FAILED"
            lines.append(f"  [{state}] {check.description}  {list(check.argv)}")
            if result and not result.passed:
                output = result.output_excerpt.rstrip().splitlines()[-_OUTPUT_LINES:]
                lines.append(f"      exit code: {result.exit_code}")
                lines += [f"      | {line}" for line in output]
        elif isinstance(check, SummaryCheck):
            result = evidence.check_result(check.id) if evidence else None
            state = "not run" if result is None else "passed" if result.passed else "FAILED"
            wants = (
                f"summary must mention {list(check.mentions)}"
                if check.mentions
                else "summary must contain a valid plan"
            )
            lines.append(f"  [{state}] {check.description}  ({wants})")
            if result and not result.passed:
                lines.append(f"      {result.output_excerpt}")
        else:
            verdict = evidence.sign_off(check.id) if evidence else None
            state = (
                "awaiting you"
                if verdict is None
                else "approved"
                if verdict.approved
                else "REJECTED"
            )
            lines.append(f"  [{state}] {check.description}  (CHECK = {short(check.id)})")

    diff = detail.evidence.diff if detail.evidence else None
    if diff:
        lines.append(f"changed files ({len(diff.changed_paths)}):")
        for path in diff.changed_paths:
            flags = []
            if path in diff.out_of_scope_paths:
                flags.append("OUTSIDE SCOPE")
            if path in diff.secret_paths:
                flags.append("POSSIBLE SECRET")
            if path in diff.weakened_test_paths:
                flags.append("TEST DELETED")
            lines.append(f"  {path}  {' '.join(flags)}".rstrip())
    if detail.runs and detail.runs[-1].summary.strip():
        words = detail.runs[-1].summary.strip().splitlines()
        lines.append(f"what the agent reported ({detail.runs[-1].agent}):")
        lines += [f"  | {line}" for line in words[:_SUMMARY_LINES]]
        if len(words) > _SUMMARY_LINES:
            lines.append(f"  | ... {len(words) - _SUMMARY_LINES} more lines in the transcript")
    if detail.runs:
        lines.append("attempts:")
        for run in detail.runs:
            line = f"  {run.attempt}. {run.backend_id}  {run.status}"
            if run.usage.input_tokens is not None:
                line += f"  {run.usage.input_tokens} in / {run.usage.output_tokens} out tokens"
            if run.failure:
                line += f"  {run.failure.category}: {' '.join(run.failure.message.split())}"
            lines.append(line)
        if detail.transcript:
            lines.append(f"transcript: {detail.transcript}")
    if detail.blockers:
        lines.append("still needed:")
        lines += [f"  - {blocker}" for blocker in detail.blockers]
    if steps := _next_steps(detail):
        lines.append("next:")
        lines += [f"  {step}" for step in steps]
    return clean("\n".join(lines))


def event(sequence: int, record: Event) -> str:
    when = record.occurred_at.astimezone().strftime("%Y-%m-%d %H:%M:%S")
    subject = short(record.task_id) if record.task_id else ""
    details = " ".join(f"{k}={v}" for k, v in record.payload.items() if v not in (None, "", []))
    return clean(f"{sequence:>5}  {when}  {record.type:<20} {subject:<13} {details}")


def _can_change(agent: AgentDefinition) -> str:
    if not agent.can_write:
        return "no (read-only)"
    return f"only {', '.join(agent.writable_paths)}" if agent.writable_paths else "yes"


def agents(views: list[AgentView], problems: tuple[str, ...]) -> str:
    lines = [f"{'agent':<16} {'may change files':<34} {'engines (best first)':<30} source"]
    for view in views:
        agent = view.definition
        name = agent.name + ("" if agent.enabled else " (off)")
        change = _can_change(agent)
        change = change if len(change) <= 32 else change[:29] + "..."
        engines = ", ".join(view.engines)
        busy = f"   working on {view.working_on}" if view.working_on else ""
        lines.append(f"{name:<16} {change:<34} {engines:<30} {view.source}{busy}")
    if problems:
        lines += ["", "problems with agent definitions (these were ignored):"]
        lines += [f"  {problem}" for problem in problems]
    return clean("\n".join(lines))


def agent_record(record: AgentRecord) -> str:
    view, agent = record.view, record.view.definition
    limits = agent.limits
    lines = [
        f"{agent.display_name} ({agent.name})  [{view.source}]",
        agent.description,
        f"enabled: {'yes' if agent.enabled else 'no'}",
        f"may change files: {_can_change(agent)}",
        f"engines, best first: {', '.join(view.engines)}  (from {view.engines_from})",
        f"limits: turns {limits.max_turns or 'default'}, "
        f"seconds {limits.timeout_seconds or 'default'}",
        f"attempts so far: {record.attempts} ({record.succeeded} finished, {record.failed} failed)",
        "",
        "instructions:",
        *(f"  {line}" for line in agent.instructions.strip().splitlines()),
    ]
    if agent.extra_instructions.strip():
        lines += ["", "your additions:", *(f"  {x}" for x in agent.extra_instructions.splitlines())]
    lines += ["", f"to change this agent: foreman agent export {agent.name}"]
    return clean("\n".join(lines))


def memory_list(entries: list[MemoryEntry]) -> str:
    if not entries:
        return "nothing is remembered for this project yet"
    lines = [f"{'id':<14} {'kind':<13} {'trust':<9} title"]
    for entry in entries:
        title = entry.title if len(entry.title) <= 70 else entry.title[:67] + "..."
        lines.append(f"{entry.id[:12]:<14} {entry.kind.value:<13} {entry.trust.value:<9} {title}")
    return clean("\n".join(lines))


def memory_hits(hits: list[MemoryHit]) -> str:
    if not hits:
        return "no matching notes"
    lines = [f"{'id':<14} {'score':>6} {'trust':<9} title"]
    for hit in hits:
        entry = hit.entry
        lines.append(
            f"{entry.id[:12]:<14} {hit.score:>6.2f} {entry.trust.value:<9} {entry.title[:70]}"
        )
    lines.append("")
    lines.append("Proposed notes are listed here but are never given to an agent until approved.")
    return clean("\n".join(lines))


def memory_entry(entry: MemoryEntry) -> str:
    lines = [
        f"{entry.title}",
        f"{entry.kind.value} | {entry.trust.value} | from {entry.origin.value} | "
        f"{entry.created_at:%Y-%m-%d %H:%M}",
    ]
    if entry.source_run_id:
        lines.append(f"run: {entry.source_run_id}")
    if entry.tags:
        lines.append("tags: " + ", ".join(sorted(entry.tags)))
    return clean("\n".join([*lines, "", entry.body]))


def report(value: ObjectiveReport) -> str:
    return _markdown(value)


def approvals(items: list[Approval], projects: dict[str, str]) -> str:
    if not items:
        return "nothing is waiting for your approval"
    lines = []
    for item in items:
        where = projects.get(item.project_id, "?")
        task = f" for {short(item.task_id)}" if item.task_id else ""
        lines.append(f"{item.id[:13]}  {item.status.value:<9} {where}{task}")
        warning = "  (installs packages)" if item.action is ActionKind.DEPENDENCY_INSTALL else ""
        lines.append(f"    {item.summary}{warning}")
    return clean(chr(10).join(lines))


def rollback(plan: RollbackPlan) -> str:
    lines = [f"Rolling back '{plan.target.title}' will:"]
    lines.append(f"  - move Foreman's integration branch back to {plan.to_commit[:12]}")
    lines.append(f"  - reopen {len(plan.reopen)} task(s):")
    lines += [f"      {short(task.id)}  {task.title}" for task in plan.reopen]
    lines.append("  - forget the memory notes those tasks left")
    if plan.your_branches:
        lines.append("")
        lines.append("This work is already on your own branches, which Foreman will not change.")
        lines.append("To undo it there, run:")
        lines += [f"  {command}" for command in plan.revert_commands()]
    return clean(chr(10).join(lines))


def has_missing(items: list[Finding]) -> bool:
    return any(item.level is Level.MISSING for item in items)


def findings(items: list[Finding]) -> str:
    lines = [f"{item.level.value:<9} {item.name:<22} {item.detail}" for item in items]
    lines.append("")
    lines.append(
        "Something required is missing."
        if has_missing(items)
        else "Foreman can run here. 'optional' items are only needed for the features named."
    )
    return clean(chr(10).join(lines))
