"""Explain to the next attempt why the last one was not accepted."""

from foreman.domain.evidence import RunEvidence
from foreman.domain.run import TaskRun
from foreman.domain.task import ManualCheck, SummaryCheck, Task

_OUTPUT_LINES = 30


def feedback_from(task: Task, run: TaskRun, evidence: RunEvidence) -> tuple[str, ...]:
    notes: list[str] = []
    if run.failure:
        notes.append(f"It ended early ({run.failure.category}): {run.failure.message}")
    for check in task.acceptance_checks:
        if isinstance(check, ManualCheck):
            verdict = evidence.sign_off(check.id)
            if verdict and not verdict.approved:
                notes.append(f"The user rejected '{check.description}'. {verdict.note}".strip())
        elif isinstance(check, SummaryCheck):
            result = evidence.check_result(check.id)
            if result and not result.passed:
                notes.append(
                    f"Your final message must cover '{check.description}': {result.output_excerpt}"
                )
        else:
            result = evidence.check_result(check.id)
            if result and not result.passed:
                tail = "\n".join(result.output_excerpt.rstrip().splitlines()[-_OUTPUT_LINES:])
                notes.append(
                    f"Check '{check.description}' failed with exit code {result.exit_code}. "
                    f"Its output ended:\n{tail}"
                )
    for review in evidence.reviews:
        if not review.approved:
            notes.extend(f"Review finding: {finding}" for finding in review.findings)
    if diff := evidence.diff:
        if diff.out_of_scope_paths:
            paths = ", ".join(diff.out_of_scope_paths)
            notes.append(f"These changes are outside the scope and must be undone: {paths}")
        if diff.secret_paths:
            notes.append(
                "Do not write passwords or keys into files; read them from the environment: "
                + ", ".join(diff.secret_paths)
            )
        if diff.weakened_test_paths:
            notes.append(f"These tests were deleted: {', '.join(diff.weakened_test_paths)}")
        if task.writes_files and not diff.changed_paths:
            notes.append("No files were changed.")
    return tuple(notes)
