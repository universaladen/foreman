"""Where Foreman keeps its runtime data."""

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from foreman.domain.errors import ConfigError

HOME_OVERRIDE = "FOREMAN_HOME"


@dataclass(frozen=True)
class AppPaths:
    root: Path

    @property
    def config_file(self) -> Path:
        return self.root / "config.toml"

    @property
    def database(self) -> Path:
        return self.root / "foreman.db"

    @property
    def logs(self) -> Path:
        return self.root / "logs"

    @property
    def runs(self) -> Path:
        """Per-attempt records: transcripts and the policy that was enforced."""
        return self.logs / "runs"

    @property
    def agents(self) -> Path:
        """Your own agent definitions, one TOML file each."""
        return self.root / "agents"

    @property
    def sessions(self) -> Path:
        """Conversations of model-driven attempts, kept so they can be resumed."""
        return self.root / "sessions"

    @property
    def worktrees(self) -> Path:
        return self.root / "worktrees"

    @property
    def locks(self) -> Path:
        return self.root / "locks"

    @classmethod
    def resolve(cls, environ: Mapping[str, str] | None = None) -> "AppPaths":
        """Use ``FOREMAN_HOME`` if set, otherwise ``%LOCALAPPDATA%\\Foreman``."""
        env = os.environ if environ is None else environ
        if override := env.get(HOME_OVERRIDE):
            root, source = Path(override), HOME_OVERRIDE
        elif local := env.get("LOCALAPPDATA"):
            root, source = Path(local) / "Foreman", "LOCALAPPDATA"
        else:
            raise ConfigError(f"set {HOME_OVERRIDE}: LOCALAPPDATA is not available")
        if not root.is_absolute():
            raise ConfigError(f"{source} must be an absolute path, got {str(root)!r}")
        return cls(root)

    def ensure(self) -> None:
        """Create the data directories."""
        for directory in (self.root, self.logs, self.worktrees, self.locks):
            try:
                directory.mkdir(parents=True, exist_ok=True)
            except OSError as error:
                raise ConfigError(f"cannot create {directory}: {error.strerror}") from error
