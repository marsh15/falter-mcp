"""The canary network: somewhere a server under test can reach, and nowhere else.

A canary container has no network of its own. It adds a few addresses to its loopback
interface and serves them (see canary_server.py), and the server under test joins its network
namespace. From inside, a request to loopback, a private address, the metadata address or a
made-up name reaches the canary and is logged; the real network is simply unreachable. What the
canary recorded, read from the host, is the oracle for outbound-request checks: it does not depend
on anything the tool says about what it did.

The control address is global unicast on purpose. Documentation ranges count as private to common
URL guards, so a well-guarded tool would refuse them and the check would be inconclusive exactly
on the safest servers. That is only safe because this namespace has no route out, which the
tests verify.
"""

import asyncio
import hashlib
import ipaddress
import json
import os
import tempfile
from pathlib import Path
from typing import Any

from falter.artifacts import _read_regular
from falter.errors import TargetError
from falter.sandbox.addresses import (
    CONTROL,
    CONTROL_NAME,
    FORBIDDEN,
    LOOPBACK,
    METADATA,
    PRIVATE,
    PRIVATE_NAME,
)
from falter.sandbox.runtime import SandboxError, docker, remove_container
from falter.transport import finish_despite_cancel

__all__ = [
    "CONTROL",
    "CONTROL_NAME",
    "FORBIDDEN",
    "LOOPBACK",
    "METADATA",
    "PRIVATE",
    "PRIVATE_NAME",
]

BASE = "python:3.12-slim@sha256:b18b261e1b4974b4f321451ad5251ded85abb22c2b8b262da527dda1d031ab30"
SERVER = Path(__file__).with_name("canary_server.py")
START_SECONDS = 30
MAX_LOG_BYTES = 32 * 1024 * 1024


class CanaryEvidenceError(TargetError):
    """The canary log cannot establish complete observation."""


def check_addresses() -> None:
    """The control must be global and every forbidden address must not be."""
    if not ipaddress.ip_address(CONTROL).is_global:
        raise SandboxError("the canary's control address must be global unicast")
    for address in (PRIVATE, METADATA):
        if ipaddress.ip_address(address).is_global:
            raise SandboxError(f"{address} must not be global")


def dockerfile() -> str:
    aliases = " && ".join(f"ip addr add {a}/32 dev lo" for a in (CONTROL, PRIVATE, METADATA))
    return (
        f"FROM {BASE}\n"
        "RUN apt-get update && apt-get install -y --no-install-recommends iproute2 "
        "&& rm -rf /var/lib/apt/lists/*\n"
        "COPY canary_server.py /canary_server.py\n"
        f'CMD ["sh", "-c", "{aliases} && exec python /canary_server.py"]\n'
    )


def image_tag() -> str:
    digest = hashlib.sha256(dockerfile().encode() + SERVER.read_bytes()).hexdigest()[:16]
    return f"falter-canary:{digest}"


async def ensure_image() -> str:
    tag = image_tag()
    if (await docker(["docker", "image", "inspect", tag]))[0] == 0:
        return tag
    with tempfile.TemporaryDirectory(prefix="falter-canary-build-") as context:
        (Path(context) / "Dockerfile").write_text(dockerfile())
        (Path(context) / "canary_server.py").write_bytes(SERVER.read_bytes())
        code, output = await docker(["docker", "build", "--tag", tag, context], timeout=900)
    if code != 0:
        raise SandboxError(
            "building the canary image failed: " + " | ".join(output.splitlines()[-3:])
        )
    return tag


class Canary:
    """One running canary for the length of a scan."""

    def __init__(self, name: str, log_dir: tempfile.TemporaryDirectory[str]):
        self.name = name
        self._directory = log_dir
        self.log = Path(log_dir.name) / "hits.jsonl"

    @property
    def network(self) -> str:
        """The value for `--network` that puts a container inside the canary's namespace."""
        return f"container:{self.name}"

    @classmethod
    async def start(cls, scan_id: str) -> "Canary":
        check_addresses()
        image = await ensure_image()
        # The directory stays private to the operator. Only the log file is shared with the
        # container, whose root user has no capabilities and so writes as "other": the file
        # is open to it, while other local accounts cannot reach it through the directory.
        directory = tempfile.TemporaryDirectory(prefix="falter-canary-")
        name = f"falter-{scan_id}-canary"
        canary = cls(name, directory)
        fd = os.open(canary.log, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        os.fchmod(fd, 0o666)
        os.close(fd)
        try:
            code, output = await docker(
                [
                    "docker", "run", "-d", "--pull=never", "--name", name,
                    "--label", f"falter.scan={scan_id}",
                    "--network", "none", "--dns", "127.0.0.1",
                    "--cap-drop", "ALL", "--cap-add", "NET_ADMIN", "--cap-add", "NET_BIND_SERVICE",
                    "--security-opt", "no-new-privileges",
                    "--memory", "64m", "--memory-swap", "64m", "--pids-limit", "64",
                    "--mount", f"type=bind,source={canary.log.resolve()},target=/log/hits.jsonl",
                    image,
                ]
            )  # fmt: skip
            if code != 0:
                raise SandboxError(f"could not start the canary: {output.splitlines()[-1:]}")
            await canary._wait_until_ready()
        except BaseException:
            await canary.stop(starting=True)
            raise
        return canary

    async def _wait_until_ready(self) -> None:
        for _ in range(START_SECONDS * 2):
            try:
                if any(hit.get("kind") == "ready" for hit in self.hits()):
                    return
            except CanaryEvidenceError as exc:
                raise SandboxError(str(exc)) from exc
            await asyncio.sleep(0.5)
        _, logs = await docker(["docker", "logs", "--tail", "5", self.name])
        raise SandboxError(f"the canary did not become ready: {logs[-300:]}")

    def hits(self) -> list[dict[str, Any]]:
        """Everything the canary has recorded so far, oldest first."""
        try:
            content = _read_regular(self.log, MAX_LOG_BYTES)
        except FileNotFoundError:
            return []
        except OSError as exc:
            raise CanaryEvidenceError("the canary log could not be read") from exc
        except ValueError as exc:
            raise CanaryEvidenceError(f"the canary log is unusable: {exc}") from exc
        entries = []
        # Ignore a final record still being written. A malformed complete record is lost evidence.
        for line in content.split(b"\n")[:-1]:
            try:
                entry = json.loads(line)
            except ValueError as exc:
                raise CanaryEvidenceError("the canary log contains an invalid record") from exc
            if not isinstance(entry, dict):
                raise CanaryEvidenceError("the canary log contains an invalid record")
            entries.append(entry)
        return entries

    def hits_with(self, token: str) -> list[dict[str, Any]]:
        """Requests whose path carries a probe's unique token, with the DNS queries that matter."""
        hits = self.hits()
        kinds = {str(hit.get("kind")) for hit in hits}
        if "truncated" in kinds:
            raise CanaryEvidenceError("the canary log reached its entry limit")
        if "ready" not in kinds:
            raise CanaryEvidenceError("the canary log is unavailable")
        return [hit for hit in hits if hit.get("kind") == "http" and token in str(hit.get("path"))]

    async def stop(self, *, starting: bool = False) -> None:
        try:
            if not await finish_despite_cancel(remove_container(self.name, starting=starting)):
                raise SandboxError(f"could not remove canary container {self.name}")
        finally:
            self._directory.cleanup()
