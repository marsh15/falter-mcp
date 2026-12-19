"""Build the `docker run` command that holds an untrusted server, and the cleanup commands.

The container has no network of its own (or shares the canary's), no capabilities, a
non-root user, memory, CPU and process limits, and sees only a bind-mounted /work. The
root filesystem stays writable so `docker diff` can show what the server changed. Docker
is a hardening layer here, not a security boundary.
"""

import re
from pathlib import Path

from falter.sandbox.image import UNPRIVILEGED
from falter.sandbox.recipe import Resources

DEFAULT_MEMORY = "512m"
DEFAULT_CPUS = 1.0
DEFAULT_PIDS = 256
_NAME = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}$")
_IMAGE = re.compile(r"^([a-z0-9][a-z0-9._/-]*(:[A-Za-z0-9._-]+)?|sha256:[0-9a-f]{64})$")
_SCAN = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}$")
_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_HOST_PATH = re.compile(r"^/[A-Za-z0-9/._ +@-]+$")
# The docker client copies proxy settings from its config.json into every container it runs,
# credentials included, unless the variable is set on the command line. Setting each one empty
# keeps the operator's proxy out of a container that runs untrusted code.
PROXY_VARIABLES = tuple(
    name
    for base in ("HTTP_PROXY", "HTTPS_PROXY", "FTP_PROXY", "NO_PROXY", "ALL_PROXY")
    for name in (base, base.lower())
)
_RESERVED = {
    "HOME",
    "FALTER_FIXTURE",
    "PYTHONDONTWRITEBYTECODE",
    "npm_config_cache",
    *PROXY_VARIABLES,
}


def _network(value: str) -> str:
    if value == "none":
        return value
    prefix, _, name = value.partition(":")
    if prefix == "container" and _NAME.fullmatch(name):
        return value
    raise ValueError("network must be none or container:<name>")


def run_args(
    *,
    image: str,
    name: str,
    scan_id: str,
    work_dir: Path,
    command: list[str],
    environment: dict[str, str],
    network: str = "none",
    resources: Resources | None = None,
    user: str = UNPRIVILEGED,
) -> list[str]:
    """Arguments for an interactive, unprivileged container. It is not removed on exit.

    Environment values appear in `docker inspect` and process listings, so pass synthetic
    values only, never real credentials.
    """
    if not _NAME.fullmatch(name) or not _SCAN.fullmatch(scan_id):
        raise ValueError("invalid container name or scan id")
    if not _IMAGE.fullmatch(image):
        raise ValueError("invalid image reference")
    if not command or any("\0" in item for item in command):
        raise ValueError("command must be a nonempty argument vector")
    mount = str(work_dir)
    if not work_dir.is_absolute() or not _HOST_PATH.fullmatch(mount) or "," in mount:
        raise ValueError("work directory must be a plain absolute path")
    for key, value in environment.items():
        if not _ENV_NAME.fullmatch(key) or key in _RESERVED or "\0" in value or "\n" in value:
            raise ValueError(f"unsupported environment entry: {key!r}")
    if not re.fullmatch(r"[0-9]{1,10}:[0-9]{1,10}", user) or user.startswith("0:"):
        raise ValueError("the container must run as a numeric, non-root user")
    limits = resources or Resources()
    memory = limits.memory or DEFAULT_MEMORY
    uid, gid = user.split(":")
    scratch = f"rw,nodev,nosuid,uid={uid},gid={gid}"
    return [
        "docker",
        "run",
        "-i",
        "--pull=never",
        "--name",
        name,
        "--label",
        f"falter.scan={scan_id}",
        "--network",
        _network(network),
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--user",
        user,
        "--cpus",
        str(limits.cpus or DEFAULT_CPUS),
        "--memory",
        memory,
        "--memory-swap",
        memory,
        "--pids-limit",
        str(limits.pids or DEFAULT_PIDS),
        "--tmpfs",
        f"/tmp:{scratch},mode=0700,size=256m",
        "--tmpfs",
        f"/home/falter:{scratch},mode=0700,size=64m",
        "--mount",
        f"type=bind,source={mount},target=/work",
        "--workdir",
        "/work",
        "--env",
        "HOME=/home/falter",
        "--env",
        "FALTER_FIXTURE=/work",
        "--env",
        "PYTHONDONTWRITEBYTECODE=1",
        "--env",
        "npm_config_cache=/tmp/.npm",
        *[arg for name in PROXY_VARIABLES for arg in ("--env", f"{name}=")],
        *[arg for key, value in sorted(environment.items()) for arg in ("--env", f"{key}={value}")],
        image,
        *command,
    ]


def diff_args(name: str) -> list[str]:
    return ["docker", "diff", _checked(name)]


def inspect_args(name: str) -> list[str]:
    return ["docker", "inspect", "--format", "{{json .State}}", _checked(name)]


def remove_args(name: str, *, force: bool = True) -> list[str]:
    # --volumes also removes anonymous volumes an image declares, which would otherwise keep
    # whatever the untrusted server wrote there after the container is gone.
    return ["docker", "rm", *(["--force"] if force else []), "--volumes", _checked(name)]


def list_scan_args(scan_id: str) -> list[str]:
    """Find every container a scan left behind, by its label."""
    if not _SCAN.fullmatch(scan_id):
        raise ValueError("invalid scan id")
    return ["docker", "ps", "--all", "--quiet", "--filter", f"label=falter.scan={scan_id}"]


def list_leftover_args() -> list[str]:
    """Find stopped Falter containers without selecting a live target or canary."""
    return [
        "docker",
        "ps",
        "--all",
        "--quiet",
        "--filter",
        "label=falter.scan",
        "--filter",
        "status=exited",
        "--filter",
        "status=dead",
    ]


def _checked(name: str) -> str:
    if not _NAME.fullmatch(name):
        raise ValueError("invalid container name")
    return name
