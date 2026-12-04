"""How things are worded and coloured. Pure functions, so they can be tested without Qt."""

from datetime import datetime, timedelta

from foreman.domain.events import Event
from foreman.domain.task import TaskStatus
from foreman.security.display import clean

# The columns of the task board, left to right, and which statuses sit in each.
BOARD: tuple[tuple[str, tuple[TaskStatus, ...]], ...] = (
    ("Waiting", (TaskStatus.PENDING,)),
    ("Ready", (TaskStatus.READY, TaskStatus.REWORK)),
    ("Working", (TaskStatus.RUNNING, TaskStatus.VERIFYING)),
    (
        "Needs you",
        (TaskStatus.REVIEWING, TaskStatus.AWAITING_APPROVAL, TaskStatus.BLOCKED),
    ),
    ("Done", (TaskStatus.DONE,)),
    ("Stopped", (TaskStatus.FAILED, TaskStatus.CANCELLED)),
)

_LABELS = {
    TaskStatus.PENDING: "Waiting for other tasks",
    TaskStatus.READY: "Ready to start",
    TaskStatus.RUNNING: "Being worked on",
    TaskStatus.VERIFYING: "Being checked",
    TaskStatus.REVIEWING: "Waiting for your review",
    TaskStatus.REWORK: "Sent back for another attempt",
    TaskStatus.AWAITING_APPROVAL: "Waiting for your approval",
    TaskStatus.BLOCKED: "Blocked",
    TaskStatus.DONE: "Done",
    TaskStatus.FAILED: "Failed",
    TaskStatus.CANCELLED: "Cancelled",
}

GOOD, INFO, WARN, BAD, MUTED = "good", "info", "warn", "bad", "muted"

_TONES = {
    TaskStatus.PENDING: MUTED,
    TaskStatus.READY: INFO,
    TaskStatus.RUNNING: INFO,
    TaskStatus.VERIFYING: INFO,
    TaskStatus.REVIEWING: WARN,
    TaskStatus.REWORK: WARN,
    TaskStatus.AWAITING_APPROVAL: WARN,
    TaskStatus.BLOCKED: BAD,
    TaskStatus.DONE: GOOD,
    TaskStatus.FAILED: BAD,
    TaskStatus.CANCELLED: MUTED,
}

COLORS = {GOOD: "#2e9e5b", INFO: "#3b7ddd", WARN: "#d98a1c", BAD: "#d64545", MUTED: "#8a8f98"}


def status_label(status: TaskStatus) -> str:
    return _LABELS[status]


def status_tone(status: TaskStatus) -> str:
    return _TONES[status]


def duration(span: timedelta | float) -> str:
    seconds = round(span.total_seconds() if isinstance(span, timedelta) else span)
    minutes, secs = divmod(max(seconds, 0), 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}h {minutes}m"
    return f"{minutes}m {secs}s" if minutes else f"{secs}s"


def clock(moment: datetime) -> str:
    return moment.astimezone().strftime("%H:%M:%S")


def day_and_clock(moment: datetime) -> str:
    return moment.astimezone().strftime("%Y-%m-%d %H:%M")


def tokens(count: int | None) -> str:
    return "not reported" if count is None else f"{count:,}"


def _flat(value: object) -> str:
    return " ".join(str(value).split())


def describe(event: Event) -> tuple[str, str]:
    """A line for the activity log: how it should look (a tone) and what it says."""
    data = event.payload
    match event.type:
        case "run.started":
            return (
                INFO,
                f"attempt {data.get('attempt')} started on {data.get('backend', '')}".strip(),
            )
        case "run.finished":
            status = str(data.get("status", "finished"))
            return (GOOD if status == "succeeded" else BAD), f"attempt {status}"
        case "engine.session":
            resumed = " (resumed)" if data.get("resumed") else ""
            return INFO, f"using {data.get('model') or 'the default model'}{resumed}"
        case "engine.message":
            return MUTED, f"says: {_flat(data.get('text'))}"
        case "engine.tool":
            return INFO, f"{data.get('name')} {data.get('target')}"
        case "engine.denied":
            return BAD, f"blocked: {data.get('name')} {data.get('target')}"
        case "engine.retry":
            return WARN, f"retrying after {_flat(data.get('error'))} (try {data.get('attempt')})"
        case "engine.notice":
            return WARN, _flat(data.get("text"))
        case "check.recorded":
            return (GOOD, "check passed") if data.get("passed") else (BAD, "check failed")
        case "review.recorded":
            return (GOOD, "review approved") if data.get("approved") else (WARN, "review rejected")
        case "task.status_changed":
            detail = f" - {_flat(data['detail'])}" if data.get("detail") else ""
            to = str(data.get("to"))
            tone = {"done": GOOD, "blocked": BAD, "failed": BAD, "reviewing": WARN}.get(to, INFO)
            return tone, f"now {to}{detail}"
        case "task.integrated":
            return GOOD, "accepted into the integration branch"
        case "task.created":
            return MUTED, "task created"
        case "objective.added_to_project":
            return GOOD, f"added to your branch {data.get('branch')}"
        case "project.added":
            return INFO, f"project added: {data.get('name')}"
        case "objective.created":
            return INFO, f"objective created with {data.get('tasks')} task(s)"
        case "diff.recorded":
            return MUTED, f"changes recorded: {data.get('changed')} file(s)"
        case "approval.requested":
            return WARN, f"needs your approval to {_flat(data.get('summary'))}"
        case "approval.decided":
            return (GOOD, "command allowed") if data.get("approved") else (BAD, "command refused")
        case "approval.granted":
            return MUTED, f"allowed: {_flat(data.get('summary'))}"
        case "task.rolled_back":
            return WARN, "rolled back"
        case "task.cancel_requested":
            return WARN, "stop requested"
        case "memory.recalled":
            titles = data.get("titles")
            shown = ", ".join(str(t) for t in titles) if isinstance(titles, list) else ""
            return MUTED, f"given notes: {shown}"
        case other:
            extras = " ".join(f"{k}={_flat(v)}" for k, v in data.items() if v not in (None, "", []))
            return MUTED, f"{other} {extras}".strip()


def event_line(event: Event, subject: str = "") -> tuple[str, str]:
    tone, text = describe(event)
    prefix = f"{clock(event.occurred_at)}  "
    if subject:
        prefix += f"{subject}  "
    return tone, clean(prefix + text)
