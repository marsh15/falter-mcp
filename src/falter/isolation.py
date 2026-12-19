"""Build restrictions for controlled disposable-worker acceptance experiments.

This module does not enable production execution of untrusted targets.
"""

import platform
import re

_IMAGE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._:/-]*@sha256:[0-9a-f]{64}$")
_NAME = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}$")


def restricted_container_args(
    image_digest: str, command: list[str], *, disposable_worker: bool, name: str
) -> list[str]:
    """Construct a fixed restricted Docker invocation for a disposable Linux worker."""
    if platform.system() != "Linux" or disposable_worker is not True:
        raise ValueError("a disposable Linux worker is required")
    if not _IMAGE.fullmatch(image_digest):
        raise ValueError("image must be pinned by a SHA-256 digest")
    if not _NAME.fullmatch(name):
        raise ValueError("invalid container name")
    if not command or any(not isinstance(arg, str) or "\0" in arg for arg in command):
        raise ValueError("command must be a nonempty argument vector")
    return [
        "docker",
        "run",
        "--pull=never",
        "--name",
        name,
        "--network",
        "none",
        "--read-only",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--user",
        "65532:65532",
        "--cpus",
        "1",
        "--memory",
        "512m",
        "--memory-swap",
        "512m",
        "--pids-limit",
        "128",
        "--tmpfs",
        "/work:rw,nodev,nosuid,size=256m,uid=65532,gid=65532,mode=0700",
        "--workdir",
        "/work",
        "--env",
        "FALTER_SYNTHETIC=fixture",
        image_digest,
        *command,
    ]
