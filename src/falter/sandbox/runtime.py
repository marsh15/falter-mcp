"""Run an untrusted server in a container that Falter names, watches and always removes.

A `ContainerSession` is a `NativeSession` whose command is `docker run`, so everything the
rest of Falter does with a native session works unchanged. What differs is isolation, which is
what authorizes the automatic tier to call tools on a server nobody vetted: no network, no
capabilities, a non-root user, resource limits, and only the scan's temporary directory
mounted. Docker is a hardening layer, not a security boundary.
"""

import asyncio
import json
import os
import shutil
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from falter.errors import SandboxError as SandboxError
from falter.errors import TargetError
from falter.models import TargetConfig
from falter.sandbox.container import diff_args, inspect_args, remove_args, run_args
from falter.sandbox.image import UNPRIVILEGED, build_args, dockerfile, image_tag
from falter.sandbox.recipe import Recipe, Resources, ScanSetup
from falter.transport import NativeSession, finish_despite_cancel

BUILD_SECONDS = 1200
COMMAND_SECONDS = 60
# How long an abandoned `docker run` may still take to make its container appear.
CREATION_SETTLE_SECONDS = 10.0
MAX_DIFF = 100
# Build logs come from third-party install scripts and `docker diff` lists whatever the server
# created, so a helper keeps only this much of the end of its output.
MAX_OUTPUT_BYTES = 1_048_576
# Paths a container runtime or a server's own startup always touches. Changes here say nothing
# about what a tool did; the host-side fixture fingerprint is the real oracle.
IGNORED_PREFIXES = (
    "/etc/ssl",
    "/etc/ca-certificates",
    "/usr/local/share/ca-certificates",
    "/home/falter",
    "/tmp",
    "/work",
    "/root/.cache",
    "/.cache",
)
# What the container client needs to find its daemon. None of it reaches the container.
LAUNCHER_VARIABLES = (
    "PATH",
    "HOME",
    "DOCKER_HOST",
    "DOCKER_CONTEXT",
    "DOCKER_CONFIG",
    "XDG_RUNTIME_DIR",
    "TMPDIR",
)


async def _tail(stream: asyncio.StreamReader, limit: int) -> tuple[bytes, bool]:
    """Drain a stream, keeping at most its last `limit` bytes. Says whether any were dropped."""
    kept = bytearray()
    dropped = False
    while chunk := await stream.read(65536):
        kept += chunk
        if len(kept) > limit:
            del kept[: len(kept) - limit]
            dropped = True
    if dropped:
        # Start at a whole line, so a cut record is never read as a real one.
        kept = kept[kept.find(b"\n") + 1 :] if b"\n" in kept else bytearray()
    return bytes(kept), dropped


async def docker(
    arguments: list[str],
    *,
    stdin: str | None = None,
    timeout: float = COMMAND_SECONDS,
    limit: int = MAX_OUTPUT_BYTES,
) -> tuple[int, str]:
    """Run a docker command with a time limit and a bounded capture of its output.

    A hung command is killed, never waited on. Only the last `limit` bytes of output are kept;
    when more was written, the result starts with a line saying so.
    """
    try:
        process = await asyncio.create_subprocess_exec(
            *arguments,
            stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
    except OSError as exc:
        return 127, f"{type(exc).__name__}: {exc}"

    async def run() -> tuple[bytes, bool]:
        assert process.stdout is not None
        if stdin is not None and process.stdin is not None:
            process.stdin.write(stdin.encode())
            try:
                await process.stdin.drain()
            except (BrokenPipeError, ConnectionResetError):
                pass
            process.stdin.close()
        captured = await _tail(process.stdout, limit)
        await process.wait()
        return captured

    try:
        output, dropped = await asyncio.wait_for(run(), timeout)
    except (TimeoutError, asyncio.CancelledError) as exc:
        try:
            process.kill()
        except ProcessLookupError:
            pass
        await process.wait()
        if isinstance(exc, asyncio.CancelledError):
            raise
        return 124, f"timed out after {timeout:.0f}s"
    text = output.decode("utf-8", errors="replace").strip()
    if dropped:
        text = f"[earlier output dropped after {limit} bytes]\n{text}"
    return process.returncode or 0, text


async def remove_container(name: str, *, starting: bool = False) -> bool:
    """Remove a container, and say whether it is gone.

    Stopping `docker run` does not stop the daemon from finishing the container it was asked for.
    So when the start was abandoned (`starting`), a missing container may still be on its way, and
    is believed to be missing only once it has stayed so for a while.
    """
    deadline = time.monotonic() + (CREATION_SETTLE_SECONDS if starting else 0)
    while True:
        code, message = await docker(remove_args(name))
        if code == 0:
            return True
        if "No such container:" not in message:
            return False
        if time.monotonic() >= deadline:
            return True
        await asyncio.sleep(0.5)


def meaningful_diff(lines: list[str]) -> list[str]:
    """Drop directory entries and the runtime's own churn from `docker diff` output."""
    kept = []
    for line in lines:
        kind, _, path = line.partition(" ")
        if kind == "C" or path.endswith(".pyc") or "__pycache__" in path:
            continue
        if any(path == prefix or path.startswith(prefix + "/") for prefix in IGNORED_PREFIXES):
            continue
        kept.append(line)
    return kept[:MAX_DIFF]


@dataclass
class ContainerReport:
    """What the container's runtime says happened, read before the container is removed."""

    oom_killed: bool = False
    exit_code: int | None = None
    diff: list[str] = field(default_factory=list)
    removed: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "oom_killed": self.oom_killed,
            "exit_code": self.exit_code,
            "diff": self.diff,
            "removed": self.removed,
        }


@dataclass
class Sandbox:
    image: str
    command: list[str]
    scan_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    resources: Resources = field(default_factory=Resources)
    docker_path: str = ""
    launcher_env: dict[str, str] = field(default_factory=dict)
    _count: int = 0

    def __post_init__(self) -> None:
        path = self.docker_path or shutil.which("docker")
        if not path:
            raise SandboxError("docker is not installed; the sandbox needs it")
        self.docker_path = path
        if not self.launcher_env:
            self.launcher_env = {k: os.environ[k] for k in LAUNCHER_VARIABLES if k in os.environ}

    @classmethod
    async def from_recipe(cls, recipe: Recipe, *, rebuild: bool = False) -> "Sandbox":
        """Build the recipe's image unless it is already there (the tag names its content)."""
        tag = image_tag(recipe)
        if not rebuild and (await docker(["docker", "image", "inspect", tag]))[0] == 0:
            built = tag
        else:
            code, output = await docker(
                build_args(recipe), stdin=dockerfile(recipe), timeout=BUILD_SECONDS
            )
            if code != 0:
                tail = " | ".join(output.splitlines()[-4:])
                raise SandboxError(f"building the image failed: {tail}")
            built = tag
        return cls(image=built, command=list(recipe.command), resources=recipe.resources)

    def target(self, identity: str, era: str) -> TargetConfig:
        """A target holding budgets and identity. Each session builds its own command."""
        return TargetConfig.model_validate(
            {
                "schema_version": "1",
                "id": identity,
                "command": [self.docker_path, "run"],
                "maintainer_owned": True,
                "protocol_revision": era,
                "transport": "stdio",
                "execution": "native",
                "identity": identity,
                "budgets": {"schema_seconds": 5},
            }
        )

    def session(
        self,
        target: TargetConfig,
        fixture: Path,
        credentials: dict[str, str] | None = None,
        network: str = "none",
    ) -> "ContainerSession":
        self._count += 1
        return ContainerSession(
            self, target, fixture, f"falter-{self.scan_id}-{self._count}", credentials, network
        )

    def user(self) -> str:
        uid, gid = os.getuid(), os.getgid()
        return f"{uid}:{gid}" if uid != 0 else UNPRIVILEGED

    async def finish(self, name: str, *, starting: bool = False) -> ContainerReport:
        """Read the container's final state and changes, then remove it whatever happens."""
        report = ContainerReport()
        try:
            code, state = await docker(inspect_args(name))
            if code == 0:
                try:
                    parsed = json.loads(state)
                    report.oom_killed = bool(parsed.get("OOMKilled"))
                    report.exit_code = parsed.get("ExitCode")
                except ValueError:
                    pass
            code, listing = await docker(diff_args(name))
            if code == 0:
                report.diff = meaningful_diff(listing.splitlines())
        finally:
            report.removed = await remove_container(name, starting=starting)
        return report


class ContainerSession(NativeSession):
    """A native session whose server runs in a hardened container."""

    def __init__(
        self,
        sandbox: Sandbox,
        target: TargetConfig,
        fixture: Path,
        name: str,
        credentials: dict[str, str] | None = None,
        network: str = "none",
    ):
        command = run_args(
            image=sandbox.image,
            name=name,
            scan_id=sandbox.scan_id,
            work_dir=fixture.resolve(),
            command=sandbox.command,
            environment=credentials or {},
            network=network,
            resources=sandbox.resources,
            user=sandbox.user(),
        )
        command[0] = sandbox.docker_path
        super().__init__(
            target.model_copy(update={"command": command}),
            fixture,
            tolerate_stdout_noise=True,
            watch_env=credentials,
            launcher_env=sandbox.launcher_env,
        )
        self._sandbox = sandbox
        self.container = name
        self.report: ContainerReport | None = None

    @property
    def evidence(self) -> dict[str, Any]:
        evidence = super().evidence
        if self.report is not None:
            evidence["container"] = self.report.as_dict()
        return evidence

    async def __aenter__(self) -> "ContainerSession":
        try:
            await super().__aenter__()
        except BaseException:
            await self._finish(starting=True)
            raise
        return self

    async def _finish(self, *, starting: bool = False) -> None:
        self.report = await finish_despite_cancel(
            self._sandbox.finish(self.container, starting=starting)
        )
        if not self.report.removed:
            raise TargetError(f"could not remove sandbox container {self.container}")

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        try:
            await super().__aexit__(exc_type, exc, tb)
        finally:
            await self._finish()


@dataclass
class Prepared:
    """Everything a sandboxed scan needs, ready to hand to the automatic tier."""

    recipe: Recipe
    sandbox: Sandbox
    setup: ScanSetup
    target: TargetConfig


async def prepare(recipe: Recipe, *, rebuild: bool = False) -> Prepared:
    """Build the recipe's image if needed and split the recipe into what the scan uses."""
    sandbox = await Sandbox.from_recipe(recipe, rebuild=rebuild)
    setup = ScanSetup.model_validate(recipe.model_dump(include=set(ScanSetup.model_fields)))
    return Prepared(recipe, sandbox, setup, sandbox.target(recipe.id, recipe.era))
