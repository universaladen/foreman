"""Isolated git worktrees for tasks.

Layout, per objective::

    foreman/<objective>/integration   every accepted change, in order
    foreman/<objective>/<task>        one writing task's checkpoints

Tasks never touch the user's own branches or checkout. The one exception is
:meth:`Worktrees.add_to_checkout`, which runs only when the user asks for the
accepted work to be added to their project.
"""

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from foreman.domain.base import ObjectiveId
from foreman.domain.errors import ConflictError, WorkspaceError
from foreman.domain.task import Task
from foreman.workspace.git import Git

log = logging.getLogger(__name__)

_SYMLINK = "120000"
_SUBMODULE = "160000"


@dataclass(frozen=True)
class Workspace:
    path: Path
    git_dir: Path
    branch: str | None
    """``None`` for read-only tasks, which work on a detached checkout."""


@dataclass(frozen=True)
class Change:
    path: str
    status: str
    """git status letter: A, M, D or T."""
    is_link: bool
    """A symbolic link or submodule, which can point outside the project."""


@dataclass(frozen=True)
class Added:
    """What adding accepted work to the user's branch did."""

    branch: str
    previous: str
    """Where the branch was before."""
    commit: str
    """Where it is now."""
    combined: bool
    """The branch had moved on, so the two were merged and that mix was never checked."""


def integration_branch(objective_id: ObjectiveId) -> str:
    return f"foreman/{objective_id}/integration"


def task_branch(task: Task) -> str:
    return f"foreman/{task.objective_id}/{task.id}"


class Worktrees:
    def __init__(self, root: Path, git: Git) -> None:
        self._root = root
        self._git = git

    def path_for(self, task: Task) -> Path:
        return self._root / task.id

    def inspect_repository(self, folder: Path) -> Path:
        """Check ``folder`` is the top of a git repository with a commit."""
        if not folder.is_dir():
            raise WorkspaceError(f"not a folder: {folder}")
        result = self._git.attempt("rev-parse", "--show-toplevel", cwd=folder)
        if result.returncode != 0:
            raise WorkspaceError(
                f"{folder} is not a git repository. Run 'git init' there and make a first commit."
            )
        top = Path(result.stdout.strip())
        if not top.samefile(folder):
            raise WorkspaceError(f"choose the top folder of the repository: {top}")
        if self._git.attempt("rev-parse", "--verify", "-q", "HEAD", cwd=folder).returncode != 0:
            raise WorkspaceError(f"{folder} has no commits yet; make a first commit")
        return folder.resolve()

    # Creating and finding

    def _commit_of(self, repo: Path, ref: str) -> str | None:
        result = self._git.attempt("rev-parse", "--verify", "-q", f"{ref}^{{commit}}", cwd=repo)
        return result.stdout.strip() if result.returncode == 0 else None

    def _ensure_integration(self, repo: Path, objective_id: ObjectiveId) -> str:
        """Create the integration branch from the user's current commit if needed."""
        branch = integration_branch(objective_id)
        ref = f"refs/heads/{branch}"
        if self._commit_of(repo, ref) is None:
            # The empty old value makes git refuse to overwrite a branch created meanwhile.
            result = self._git.attempt("update-ref", ref, "HEAD", "", cwd=repo)
            if result.returncode != 0 and self._commit_of(repo, ref) is None:
                raise WorkspaceError(f"cannot create {branch}: {result.stderr.strip()}")
        return branch

    def prepare(self, repo: Path, task: Task) -> Workspace:
        """Create the task's worktree, or bring an existing one up to date."""
        integration = self._ensure_integration(repo, task.objective_id)
        path = self.path_for(task)
        if not path.exists():
            # Forget registrations whose folders have gone.
            self._git.run("worktree", "prune", cwd=repo)
            if not task.writes_files:
                self._git.run("worktree", "add", "--detach", str(path), integration, cwd=repo)
            elif self._commit_of(repo, f"refs/heads/{task_branch(task)}"):
                self._git.run("worktree", "add", str(path), task_branch(task), cwd=repo)
            else:
                self._git.run(
                    "worktree", "add", "-b", task_branch(task), str(path), integration, cwd=repo
                )
        workspace = self.open(repo, task)
        head = self._head(workspace)
        if workspace.branch is None:
            # A reader always starts from exactly the accepted work, leaving behind
            # anything an earlier attempt wrongly committed.
            if head != self._commit_of(repo, f"refs/heads/{integration}"):
                self._in(workspace, "checkout", "--detach", integration)
        elif not self._contains(repo, integration, head):
            self._merge(workspace, integration)
        return workspace

    def _merge(self, workspace: Workspace, integration: str) -> None:
        """Bring newly accepted work into a task branch created before it."""
        self.checkpoint(workspace, "Foreman: save work before updating")
        try:
            self._in(workspace, "merge", "--no-edit", integration)
        except WorkspaceError as error:
            self._git.attempt(*self._location(workspace), "merge", "--abort", cwd=workspace.path)
            raise WorkspaceError(
                f"accepted work conflicts with this task's changes in {workspace.path}: {error}"
            ) from error

    def open(self, repo: Path, task: Task) -> Workspace:
        """Return an existing worktree after checking its link to the repository."""
        path = self.path_for(task)
        pointer = path / ".git"
        if not pointer.is_file():
            raise WorkspaceError(f"no worktree for {task.id} at {path}")
        # The .git file sits where task code can edit it. Trusting a redirected
        # one would let it supply git configuration that runs programs.
        text = pointer.read_text(encoding="utf-8", errors="replace").strip()
        git_dir = Path(text.removeprefix("gitdir:").strip())
        common = Path(self._git.run("rev-parse", "--git-common-dir", cwd=repo))
        expected_parent = (repo / common / "worktrees").resolve()
        back = git_dir / "gitdir"
        if (
            not git_dir.is_absolute()
            or git_dir.resolve().parent != expected_parent
            or not back.is_file()
            or Path(back.read_text(encoding="utf-8").strip()).resolve() != pointer.resolve()
        ):
            raise WorkspaceError(f"{pointer} does not point back to this project's repository")
        branch = task_branch(task) if task.writes_files else None
        workspace = Workspace(path, git_dir, branch)
        if branch is not None:
            head = self._git.attempt(
                *self._location(workspace), "symbolic-ref", "-q", "--short", "HEAD", cwd=path
            )
            if head.stdout.strip() != branch:
                raise WorkspaceError(f"{path} must stay on branch {branch}")
        return workspace

    # Operations inside a worktree

    @staticmethod
    def _location(workspace: Workspace) -> tuple[str, str]:
        return (f"--git-dir={workspace.git_dir}", f"--work-tree={workspace.path}")

    def _in(self, workspace: Workspace, *args: str) -> str:
        return self._git.run(*self._location(workspace), *args, cwd=workspace.path)

    def _head(self, workspace: Workspace) -> str:
        return self._in(workspace, "rev-parse", "HEAD")

    def checkpoint(self, workspace: Workspace, message: str) -> str:
        """Commit everything not ignored by git and return the resulting commit."""
        self._in(workspace, "add", "--all")
        if self._in(workspace, "status", "--porcelain"):
            self._in(workspace, "commit", "--no-verify", "-m", message)
        return self._head(workspace)

    # Comparing and accepting

    def _contains(self, repo: Path, ancestor: str, commit: str) -> bool:
        result = self._git.attempt("merge-base", "--is-ancestor", ancestor, commit, cwd=repo)
        if result.returncode not in (0, 1):
            raise WorkspaceError(f"cannot compare commits: {result.stderr.strip()}")
        return result.returncode == 0

    def changes(self, repo: Path, task: Task, head: str) -> tuple[str, list[Change]]:
        """What ``head`` changes relative to the accepted work it started from."""
        base = self._git.run("merge-base", integration_branch(task.objective_id), head, cwd=repo)
        raw = self._git.run("diff", "--raw", "-z", "--no-renames", base, head, cwd=repo)
        fields = raw.split("\0")
        changes = []
        # Records alternate: ":oldmode newmode oldsha newsha STATUS", then the path.
        for meta, path in zip(fields[0::2], fields[1::2], strict=False):
            old_mode, new_mode, _, _, status = meta.removeprefix(":").split(" ")
            is_link = bool({old_mode, new_mode} & {_SYMLINK, _SUBMODULE})
            changes.append(Change(path, status[0], is_link))
        return base, changes

    @contextmanager
    def verification_copy(self, repo: Path, task: Task, head: str) -> Iterator[Path]:
        """A clean, disposable checkout of ``head`` for running checks.

        Checks therefore see exactly what was committed, and whatever they write
        never enters the task's own worktree.
        """
        path = self._root / f"{task.id}.verify"
        self._discard(repo, path)
        self._git.run("worktree", "add", "--detach", str(path), head, cwd=repo)
        try:
            yield path
        finally:
            try:
                self._discard(repo, path)
            except WorkspaceError:
                log.warning("could not remove %s; it will be retried", path, exc_info=True)

    def _discard(self, repo: Path, path: Path) -> None:
        """Delete a verification checkout. Never used on a task's worktree."""
        if path.parent != self._root or path.suffix != ".verify":
            raise WorkspaceError(f"refusing to delete {path}")
        if path.exists():
            self._git.run("worktree", "remove", "--force", str(path), cwd=repo)
        self._git.run("worktree", "prune", cwd=repo)

    def integrate(self, repo: Path, task: Task, head: str) -> bool:
        """Advance the integration branch to a verified commit. Safe to repeat.

        Returns ``False`` if other work was accepted since ``head`` was verified,
        so the combination has never been checked.
        """
        branch = integration_branch(task.objective_id)
        ref = f"refs/heads/{branch}"
        current = self._commit_of(repo, ref)
        if current is None:
            raise WorkspaceError(f"{branch} no longer exists")
        if self._contains(repo, head, current):
            return True
        if not self._contains(repo, current, head):
            return False
        listing = self._git.run("worktree", "list", "--porcelain", cwd=repo)
        if f"branch {ref}" in listing.splitlines():
            raise ConflictError(
                f"{branch} is checked out; switch to another branch so Foreman can update it"
            )
        self._git.run("update-ref", ref, head, current, cwd=repo)
        return True

    def added_lines(self, repo: Path, base: str, head: str) -> dict[str, str]:
        """The text each file gained between two commits."""
        raw = self._git.run(
            "-c",
            "core.quotepath=false",
            "diff",
            "--unified=0",
            "--no-color",
            "--no-renames",
            "--no-ext-diff",
            "--no-textconv",
            base,
            head,
            cwd=repo,
        )
        found: dict[str, list[str]] = {}
        path: str | None = None
        in_hunk = False
        for line in raw.splitlines():
            if line.startswith("diff --git "):
                path, in_hunk = None, False
            elif line.startswith("@@"):
                in_hunk = True
            elif not in_hunk and line.startswith("+++ "):
                target = line[4:].rstrip()
                path = target[2:] if target.startswith("b/") else None
            elif in_hunk and path is not None and line.startswith("+"):
                found.setdefault(path, []).append(line[1:])
        return {name: chr(10).join(lines) for name, lines in found.items()}

    def integration_head(self, repo: Path, objective_id: ObjectiveId) -> str:
        head = self._commit_of(repo, f"refs/heads/{integration_branch(objective_id)}")
        if head is None:
            raise WorkspaceError(f"{integration_branch(objective_id)} no longer exists")
        return head

    def is_ancestor(self, repo: Path, ancestor: str, commit: str) -> bool:
        return self._contains(repo, ancestor, commit)

    def move_integration(
        self, repo: Path, objective_id: ObjectiveId, to: str, expected: str, backup: str
    ) -> None:
        """Point the integration branch elsewhere, keeping where it was under ``backup``."""
        ref = f"refs/heads/{integration_branch(objective_id)}"
        listing = self._git.run("worktree", "list", "--porcelain", cwd=repo)
        if f"branch {ref}" in listing.splitlines():
            raise ConflictError(
                f"{integration_branch(objective_id)} is checked out; switch to another branch first"
            )
        self._git.run("update-ref", backup, expected, cwd=repo)
        # git refuses if the branch moved since ``expected`` was read.
        self._git.run("update-ref", ref, to, expected, cwd=repo)

    def your_branches_containing(self, repo: Path, commit: str) -> list[str]:
        """Local branches, other than Foreman's own, whose history includes ``commit``."""
        listed = self._git.run(
            "for-each-ref",
            "--contains",
            commit,
            "--format=%(refname:short)",
            "refs/heads",
            cwd=repo,
        )
        return [name for name in listed.splitlines() if name and not name.startswith("foreman/")]

    # The user's own checkout

    def current_branch(self, repo: Path) -> str | None:
        """The branch the user has checked out, or ``None`` if there is none."""
        result = self._git.attempt("symbolic-ref", "-q", "--short", "HEAD", cwd=repo)
        return result.stdout.strip() or None if result.returncode == 0 else None

    def changed_files(self, repo: Path, base: str, head: str) -> list[str]:
        raw = self._git.run("diff", "--name-only", "-z", "--no-renames", base, head, cwd=repo)
        return [name for name in raw.split("\0") if name]

    def diff_text(self, repo: Path, base: str, head: str) -> str:
        """The difference between two commits, as text to read."""
        text = self._git.run(
            "-c",
            "core.quotepath=false",
            "diff",
            "--no-color",
            "--no-ext-diff",
            "--no-textconv",
            base,
            head,
            cwd=repo,
        )
        return text.encode("utf-8", "replace").decode("utf-8")

    def common_ancestor(self, repo: Path, first: str, second: str) -> str:
        return self._git.run("merge-base", first, second, cwd=repo)

    def add_to_checkout(self, repo: Path, objective_id: ObjectiveId, start: str) -> Added:
        """Bring an objective's accepted work into the branch the user has checked out.

        Nothing changes unless it can be done cleanly. ``start`` is the commit the
        work began from; a branch without it would receive unrelated history too.
        """
        branch = self.current_branch(repo)
        if branch is None:
            raise ConflictError("your project is not on a branch; switch to one and try again")
        if branch.startswith("foreman/"):
            raise ConflictError(
                f"your project is on Foreman's branch {branch}; switch to your own branch first"
            )
        if self._commit_of(repo, "MERGE_HEAD"):
            raise ConflictError("a merge is unfinished in your project; finish or abort it first")
        unsaved = self._git.run("status", "--porcelain", "--untracked-files=no", cwd=repo)
        if unsaved:
            names = [line[3:] for line in unsaved.splitlines()]
            more = f" and {len(names) - 5} more" if len(names) > 5 else ""
            raise ConflictError(
                f"your project has unsaved changes ({', '.join(names[:5])}{more}). "
                "Commit or set them aside, then try again"
            )
        work = self.integration_head(repo, objective_id)
        previous = self._git.run("rev-parse", "HEAD", cwd=repo)
        if self._contains(repo, work, previous):
            raise ConflictError(f"your branch {branch} already has this work")
        if not self._contains(repo, start, previous):
            raise ConflictError(
                f"your branch {branch} does not contain the commit this work started from; "
                "switch to the branch you were on when you made the plan"
            )
        combined = not self._contains(repo, previous, work)
        if combined:
            self._refuse_conflicts(repo, previous, work)
            how: tuple[str, ...] = ("--no-ff", "-m", f"Add work from Foreman ({objective_id})")
        else:
            how = ("--ff-only",)
        self._git.run("update-ref", f"refs/foreman/before-add/{objective_id}", previous, cwd=repo)
        try:
            self._git.run("merge", "--no-edit", *how, work, cwd=repo)
        except WorkspaceError as error:
            if self._commit_of(repo, "MERGE_HEAD"):
                self._git.attempt("merge", "--abort", cwd=repo)
            raise ConflictError(f"your project was left as it was: {error}") from error
        return Added(branch, previous, self._git.run("rev-parse", "HEAD", cwd=repo), combined)

    def _refuse_conflicts(self, repo: Path, ours: str, theirs: str) -> None:
        """Try the merge without touching any file."""
        result = self._git.attempt(
            "merge-tree", "--write-tree", "--name-only", "--no-messages", ours, theirs, cwd=repo
        )
        if result.returncode == 0:
            return
        if result.returncode != 1:
            raise WorkspaceError(f"cannot compare the two versions: {result.stderr.strip()}")
        names = ", ".join(line for line in result.stdout.splitlines()[1:] if line)
        raise ConflictError(
            f"your changes and Foreman's conflict in {names}. Your project was left as it was"
        )

    def retire(self, repo: Path, task: Task, backup: str) -> None:
        """Set aside a task's worktree and branch so a new attempt starts from accepted work."""
        if not self.remove(repo, task):
            raise ConflictError(
                f"the worktree of '{task.title}' holds uncommitted work: {self.path_for(task)}"
            )
        self._git.run("worktree", "prune", cwd=repo)
        branch = task_branch(task)
        head = self._commit_of(repo, f"refs/heads/{branch}")
        if head is not None:
            self._git.run("update-ref", f"{backup}/{task.id}", head, cwd=repo)
            self._git.run("update-ref", "-d", f"refs/heads/{branch}", head, cwd=repo)

    def remove(self, repo: Path, task: Task) -> bool:
        """Remove a finished task's worktree, unless it holds uncommitted work."""
        path = self.path_for(task)
        if not path.exists():
            return True
        # Without --force git refuses to delete modified or untracked files.
        result = self._git.attempt("worktree", "remove", str(path), cwd=repo)
        if result.returncode != 0:
            log.warning("kept worktree %s: %s", path, result.stderr.strip())
        return result.returncode == 0
