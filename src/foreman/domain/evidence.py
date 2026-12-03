"""Evidence gathered about a run: check results, diff report, review, sign-off."""

from typing import Self

from pydantic import AwareDatetime, Field, model_validator

from foreman.domain.base import (
    USER_ACTOR,
    CheckId,
    DomainModel,
    NonEmptyStr,
    RunId,
    Slug,
    utc_now,
)


class CheckResult(DomainModel):
    """Outcome of one acceptance command, as observed by Foreman."""

    run_id: RunId
    check_id: CheckId
    expected_exit_code: int
    exit_code: int | None
    """``None`` when the command never produced one (not started, or timed out)."""
    output_excerpt: str = ""
    recorded_at: AwareDatetime = Field(default_factory=utc_now)

    @property
    def passed(self) -> bool:
        return self.exit_code == self.expected_exit_code


class DiffReport(DomainModel):
    """What a run actually changed, compared with what it was allowed to change."""

    run_id: RunId
    base_commit: NonEmptyStr
    head_commit: NonEmptyStr
    """The exact commit that is verified and, if accepted, integrated."""
    changed_paths: tuple[str, ...] = ()
    out_of_scope_paths: tuple[str, ...] = ()
    weakened_test_paths: tuple[str, ...] = ()
    """Test files the run deleted."""
    secret_paths: tuple[str, ...] = ()
    """Files where the run appears to have written a credential."""
    recorded_at: AwareDatetime = Field(default_factory=utc_now)

    @property
    def flagged_paths(self) -> tuple[str, ...]:
        """Every file that needs your explicit acceptance, once each."""
        found = (*self.out_of_scope_paths, *self.weakened_test_paths, *self.secret_paths)
        return tuple(dict.fromkeys(found))

    @model_validator(mode="after")
    def _flagged_paths_were_changed(self) -> Self:
        if not set(self.flagged_paths) <= set(self.changed_paths):
            raise ValueError("flagged paths must also be listed as changed")
        return self


class ReviewResult(DomainModel):
    run_id: RunId
    reviewer_agent: Slug
    backend_id: Slug
    model: NonEmptyStr | None = None
    approved: bool
    findings: tuple[NonEmptyStr, ...] = ()
    accepts_flagged_changes: bool = False
    """The user explicitly accepts changes Foreman flagged. Agents cannot set this."""
    recorded_at: AwareDatetime = Field(default_factory=utc_now)

    @model_validator(mode="after")
    def _is_consistent(self) -> Self:
        if not self.approved and not self.findings:
            raise ValueError("a rejected review must list at least one finding")
        if self.accepts_flagged_changes:
            if self.reviewer_agent != USER_ACTOR:
                raise ValueError("only the user can accept flagged changes")
            if not self.approved:
                raise ValueError("a rejected review cannot accept flagged changes")
        return self


class SignOff(DomainModel):
    """The user's own verdict on a check that cannot be automated."""

    run_id: RunId
    check_id: CheckId
    approved: bool
    note: str = ""
    recorded_at: AwareDatetime = Field(default_factory=utc_now)


class RunEvidence(DomainModel):
    """Everything recorded about one run, oldest first."""

    run_id: RunId
    checks: tuple[CheckResult, ...] = ()
    diffs: tuple[DiffReport, ...] = ()
    reviews: tuple[ReviewResult, ...] = ()
    sign_offs: tuple[SignOff, ...] = ()

    @model_validator(mode="after")
    def _belongs_to_one_run(self) -> Self:
        records: tuple[CheckResult | DiffReport | ReviewResult | SignOff, ...] = (
            *self.checks,
            *self.diffs,
            *self.reviews,
            *self.sign_offs,
        )
        if any(record.run_id != self.run_id for record in records):
            raise ValueError("evidence from another run")
        return self

    @property
    def diff(self) -> DiffReport | None:
        return self.diffs[-1] if self.diffs else None

    def check_result(self, check_id: CheckId) -> CheckResult | None:
        """The most recent result for a check."""
        return next((r for r in reversed(self.checks) if r.check_id == check_id), None)

    def sign_off(self, check_id: CheckId) -> SignOff | None:
        return next((s for s in reversed(self.sign_offs) if s.check_id == check_id), None)
