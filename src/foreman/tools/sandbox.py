"""Run a check inside a locked-down Docker container instead of on this computer.

The container has no network, no capabilities, no new privileges, a read-only root,
an unprivileged user and limits on memory, processes and CPU. The checkout is mounted
read-only and copied into a scratch folder that vanishes with the container, so a check
cannot change your files. Foreman never downloads an image: pull it yourself first.

The image must contain ``sh`` and ``cp``. It is a Linux container, so tools that exist
only on Windows (such as the ``py`` launcher) are not available in it.
"""

import re
from collections.abc import Sequence
from pathlib import Path

from foreman.domain.errors import ConfigError

DOCKER = "docker"
_IMAGE = re.compile(r"[a-z0-9][a-z0-9._/-]{0,200}(:[A-Za-z0-9._-]{1,128})?(@sha256:[a-f0-9]{64})?")
_COPY_THEN_RUN = 'cp -r /src/. /work/ && exec "$@"'
_UNPRIVILEGED = "65534:65534"


def check_image(image: str) -> str:
    """The image name, if it is one Docker would read as a name and nothing else."""
    if not _IMAGE.fullmatch(image):
        raise ConfigError(f"not a Docker image name: {image!r}")
    return image


def docker_command(
    image: str, checkout: Path, command: Sequence[str], *, name: str
) -> tuple[str, ...]:
    """The full ``docker run`` command that runs ``command`` on a copy of ``checkout``."""
    check_image(image)
    folder = str(checkout)
    if "," in folder or "\n" in folder:
        raise ConfigError(f"the sandbox cannot mount a folder with a comma in its name: {folder}")
    return (
        DOCKER,
        "run",
        "--rm",
        "--name",
        name,
        "--pull",
        "never",
        "--network",
        "none",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--read-only",
        "--user",
        _UNPRIVILEGED,
        "--pids-limit",
        "256",
        "--memory",
        "2g",
        "--cpus",
        "2",
        "--tmpfs",
        "/tmp:rw,size=512m,mode=1777",  # noqa: S108 - a path inside the container
        "--tmpfs",
        "/work:rw,exec,size=1g,mode=1777",
        "--env",
        "HOME=/tmp",
        "--mount",
        f"type=bind,source={folder},target=/src,readonly",
        "--workdir",
        "/work",
        image,
        "sh",
        "-c",
        _COPY_THEN_RUN,
        "sh",
        *command,
    )


def stop_command(name: str) -> tuple[str, ...]:
    """Ends a container that outlived its time limit; killing the client does not."""
    return (DOCKER, "kill", name)
