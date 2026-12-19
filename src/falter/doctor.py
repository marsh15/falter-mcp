"""Check what this machine can do, and clean up after scans that were interrupted.

Native scans need only Python on Linux or macOS. The container sandbox also needs a working
Docker. Each problem is reported with what it affects, so a missing Docker is a warning for
native use and a failure only when the caller says the sandbox is required.
"""

import platform
import shutil
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass

from falter.sandbox.container import list_leftover_args, remove_args

Runner = Callable[[list[str]], tuple[int, str]]
TIMEOUT_SECONDS = 15


@dataclass(frozen=True)
class Finding:
    name: str
    status: str  # "ok", "warn" or "fail"
    detail: str


def run_command(command: list[str]) -> tuple[int, str]:
    """Run a command with a time limit. A missing or hanging command is a failed command."""
    try:
        done = subprocess.run(
            command, capture_output=True, text=True, timeout=TIMEOUT_SECONDS, check=False
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 127, f"{type(exc).__name__}: {exc}"
    return done.returncode, (done.stdout or done.stderr).strip()


def _docker_problem(require: bool, name: str, detail: str) -> Finding:
    return Finding(name, "fail" if require else "warn", detail)


def diagnose(
    *,
    require_docker: bool = False,
    run: Runner = run_command,
    which: Callable[[str], str | None] = shutil.which,
    system: str | None = None,
    version: tuple[int, int] | None = None,
) -> list[Finding]:
    system = system or platform.system()
    major, minor = version or (sys.version_info.major, sys.version_info.minor)
    supported_python = (major, minor) in {(3, 12), (3, 13)}
    findings = [
        Finding(
            "python",
            "ok" if supported_python else "fail",
            f"{major}.{minor}" + ("" if supported_python else " (Falter needs 3.12 or 3.13)"),
        ),
        Finding(
            "platform",
            "ok" if system in {"Linux", "Darwin"} else "fail",
            system
            + ("" if system in {"Linux", "Darwin"} else " (native runs support Linux and macOS)"),
        ),
    ]
    if which("docker") is None:
        findings.append(
            _docker_problem(require_docker, "docker", "not installed: the sandbox is unavailable")
        )
        return findings
    code, output = run(["docker", "version", "--format", "{{.Server.Version}} {{.Server.Os}}"])
    if code != 0:
        first = output.splitlines()[0] if output else "no output"
        findings.append(
            _docker_problem(
                require_docker,
                "docker",
                f"installed but the daemon is not reachable: {first[:160]}",
            )
        )
        return findings
    findings.append(Finding("docker", "ok", f"daemon {output}"))
    code, context = run(["docker", "context", "show"])
    if code == 0 and context:
        findings.append(Finding("docker context", "ok", context.splitlines()[0]))
    if system == "Linux":
        cgroup2 = run(["test", "-e", "/sys/fs/cgroup/cgroup.controllers"])[0] == 0
        findings.append(
            Finding(
                "cgroup v2",
                "ok" if cgroup2 else "warn",
                "available" if cgroup2 else "not detected: resource limits may not apply",
            )
        )
    code, listing = run(list_leftover_args())
    leftover = listing.split() if code == 0 else []
    findings.append(
        Finding(
            "leftover containers",
            "ok" if not leftover else "warn",
            "none" if not leftover else f"{len(leftover)} stopped (run with --reap)",
        )
    )
    return findings


def reap(run: Runner = run_command) -> tuple[int, int]:
    """Remove stopped Falter containers. Returns (found, removed)."""
    code, listing = run(list_leftover_args())
    if code != 0:
        raise ValueError(f"could not list containers: {listing.splitlines()[0] if listing else ''}")
    names = listing.split()
    # The daemon must still see the container as stopped when it removes it.
    removed = sum(run(remove_args(name, force=False))[0] == 0 for name in names if name.isalnum())
    return len(names), removed
