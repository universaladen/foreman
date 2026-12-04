"""Where a piece of work stands, in the words Home and History use."""

from dataclasses import dataclass
from enum import IntEnum

from foreman.core.state import STARTABLE
from foreman.domain.errors import ForemanError
from foreman.domain.task import Task, TaskStatus
from foreman.security.display import clean
from foreman.service.app import Foreman, ObjectiveBoard
from foreman.service.delivery import Delivery, DeliveryState


class Stage(IntEnum):
    """How many of the steps (plan, work, review, add) are behind us."""

    NONE = 0
    PLANNED = 1
    TESTED = 2
    REVIEWED = 3
    ADDED = 4


# Which unfinished task matters most to the person, first to last.
_ORDER = (
    (TaskStatus.AWAITING_APPROVAL,),
    (TaskStatus.REVIEWING,),
    (TaskStatus.RUNNING, TaskStatus.VERIFYING),
    (TaskStatus.BLOCKED,),
    tuple(STARTABLE),
    (TaskStatus.FAILED,),
    (TaskStatus.PENDING,),
)

_WORDS = {
    TaskStatus.AWAITING_APPROVAL: "Needs your permission",
    TaskStatus.REVIEWING: "Needs your review",
    TaskStatus.RUNNING: "Being worked on",
    TaskStatus.VERIFYING: "Being checked",
    TaskStatus.BLOCKED: "Stopped, needs you",
    TaskStatus.READY: "Ready to start",
    TaskStatus.REWORK: "Sent back, ready to retry",
    TaskStatus.FAILED: "Failed",
    TaskStatus.PENDING: "Waiting",
}

NOT_ADDED = "Not in your project yet"


@dataclass(frozen=True)
class Progress:
    focus: Task | None
    """The unfinished task the person should look at, if the work is unfinished."""
    delivery: Delivery | None = None
    """Where finished work stands."""
    problem: str = ""
    """Why that could not be found out."""

    @property
    def stage(self) -> Stage:
        if self.focus is not None:
            return Stage.TESTED if self.focus.status is TaskStatus.REVIEWING else Stage.PLANNED
        if self.delivery is None:
            return Stage.PLANNED
        if self.delivery.state in (DeliveryState.ADDED, DeliveryState.NOTHING):
            return Stage.ADDED
        return Stage.REVIEWED

    @property
    def words(self) -> str:
        if self.focus is not None:
            return _WORDS[self.focus.status]
        if self.problem:
            return "Cannot be read"
        state = self.delivery.state if self.delivery else None
        if state is DeliveryState.WAITING:
            return NOT_ADDED
        if state is DeliveryState.ADDED:
            return "In your project"
        if state is DeliveryState.NOTHING:
            return "Finished"
        return "Cancelled"


def focus_task(board: ObjectiveBoard) -> Task | None:
    for statuses in _ORDER:
        for task in board.tasks:
            if task.status in statuses:
                return task
    return None


def progress(app: Foreman, board: ObjectiveBoard) -> Progress:
    focus = focus_task(board)
    if focus is not None or not any(t.status is TaskStatus.DONE for t in board.tasks):
        return Progress(focus)
    try:
        return Progress(None, app.delivery.status(board.objective.id))
    except ForemanError as error:
        return Progress(None, problem=clean(str(error)))
