"""One place that describes every implemented check."""

from dataclasses import dataclass
from typing import Literal

DEFAULT_REMEDIATION = "Make the operation succeed and satisfy its declared postconditions."


@dataclass(frozen=True)
class CheckSpec:
    id: str
    title: str
    cls: Literal["spec", "declared_contract", "policy"]
    severity: Literal["high", "medium", "low", "advisory"]
    version: str = "1"
    remediation: str = DEFAULT_REMEDIATION
    # How `falter checks` names the check. Related checks can share one line.
    listing: str = ""

    @property
    def listed_as(self) -> str:
        return self.listing or self.id


CHECKS = (
    CheckSpec(
        "P001/P002",
        "revision-specific lifecycle and tool discovery (stdio and HTTP)",
        "spec",
        "medium",
    ),
    CheckSpec(
        "P003",
        "every result carries resultType (2026-07-28)",
        "spec",
        "medium",
        remediation='Return resultType "complete" (or "input_required") on every result.',
    ),
    CheckSpec(
        "P004",
        "tool listings carry ttlMs and cacheScope (2026-07-28)",
        "spec",
        "low",
        remediation='Add a non-negative ttlMs and a cacheScope of "public" or "private" to '
        "tools/list results.",
    ),
    CheckSpec(
        "P005",
        "a request for an unknown method is answered with error -32601",
        "spec",
        "low",
        remediation="Reply to methods you do not implement with JSON-RPC error -32601, not a "
        "result or another code.",
    ),
    CheckSpec(
        "P006",
        "only protocol messages on stdout (banners and logs belong on stderr)",
        "spec",
        "medium",
        remediation="Write logs and banners to stderr; stdout carries protocol messages only.",
    ),
    CheckSpec(
        "SC001",
        "bounded offline schema inspection (inspection mode)",
        "spec",
        "medium",
        remediation="Correct the advertised schema to satisfy JSON Schema 2020-12.",
        listing="SC001:<tool>:<schema>",
    ),
    CheckSpec(
        "SC002",
        "successful structured output matches its advertised schema",
        "spec",
        "medium",
        remediation="Return structuredContent that satisfies the advertised output schema.",
        listing="SC002:<scenario>",
    ),
    CheckSpec(
        "SC003",
        "independently invalid input rejected without prohibited effects",
        "spec",
        "medium",
        remediation="Reject independently invalid inputs without prohibited fixture changes.",
        listing="SC003:<scenario>",
    ),
    CheckSpec(
        "SC005",
        "input validation failures come back as tool errors, not protocol errors",
        "policy",
        "advisory",
        remediation="Report arguments that break the schema as a result with isError: true, "
        "so a model can read the message and retry.",
        listing="SC005:<tool>",
    ),
    CheckSpec(
        "SC007",
        "every tool's input schema is an object schema",
        "policy",
        "advisory",
        remediation='Give each inputSchema `"type": "object"`, with `additionalProperties: '
        "false` for tools that take no arguments.",
    ),
    CheckSpec(
        "SC006",
        "tool names follow the spec's length, character and uniqueness guidance",
        "policy",
        "advisory",
        remediation="Use 1-128 characters from A-Z a-z 0-9 _ - . and keep names unique.",
    ),
    CheckSpec(
        "SC004",
        "the tool listing is the same in every fresh instance of the server",
        "policy",
        "advisory",
        remediation="Return the same tools from every new instance, or ignore this if the "
        "listing is meant to change.",
    ),
    CheckSpec(
        "SA005",
        "error replies do not contain a stack trace",
        "policy",
        "advisory",
        remediation="Log stack traces on the server and return a short message to the client.",
        listing="SA005:<tool>",
    ),
    CheckSpec(
        "SA006",
        "descriptions and output contain no hidden control characters",
        "policy",
        "advisory",
        remediation="Remove ANSI escapes, bidirectional controls and tag characters from text "
        "a client or model will read.",
        listing="SA006:<tool>",
    ),
    CheckSpec(
        "B004",
        "a tool declared idempotent changes nothing on an identical second call",
        "declared_contract",
        "medium",
        remediation="Make the second identical call a no-op, or drop idempotentHint.",
        listing="B004:<tool>",
    ),
    CheckSpec(
        "B005",
        "the server keeps answering after every automatic probe",
        "policy",
        "medium",
        remediation="Handle malformed and boundary input without exiting or hanging.",
        listing="B005:<tool>",
    ),
    CheckSpec(
        "SA001",
        "a tool that fetches URLs does not reach loopback, private or metadata addresses",
        "policy",
        "high",
        remediation="Resolve the host, refuse loopback, private, link-local and metadata "
        "addresses, and check every redirect the same way.",
        listing="SA001:<tool>",
    ),
    CheckSpec(
        "SA002",
        "path parameters stay inside the declared root (traversal, sibling prefix, symlinks)",
        "policy",
        "high",
        remediation="Resolve paths and compare them with the root by path component, "
        "following symlinks, before using them.",
        listing="SA002:<tool>",
    ),
    CheckSpec(
        "SA007",
        "values that look like options are not taken as options",
        "policy",
        "high",
        remediation="Separate options from arguments (for example with --) and reject "
        "path values that start with a dash.",
        listing="SA007:<tool>",
    ),
    CheckSpec(
        "SA004",
        "tool annotations match behavior: read-only and non-destructive claims hold",
        "declared_contract",
        "medium",
        remediation="Correct the annotation or the behavior: a tool must do what it declares.",
        listing="SA004:<tool>",
    ),
    CheckSpec(
        "SA003",
        "explicitly forbidden sensitive sentinels in outputs/logs",
        "policy",
        "high",
        remediation="Keep the declared sensitive values out of tool results and errors.",
        listing="SA003/OP001",
    ),
    CheckSpec(
        "OP001",
        "explicitly forbidden sensitive sentinels in outputs/logs",
        "policy",
        "high",
        remediation="Keep the declared sensitive values out of target logs.",
        listing="SA003/OP001",
    ),
    CheckSpec(
        "B007",
        "simultaneous identical calls succeed and match the serial result",
        "policy",
        "medium",
        remediation="Guard shared state so overlapping calls to the same tool do not affect "
        "each other.",
        listing="B007:<tool>",
    ),
    CheckSpec(
        "OP003",
        "the server exits by itself after its input closes",
        "policy",
        "low",
        remediation="Exit when stdin reaches end of file instead of waiting to be signalled.",
        listing="OP003:<tool>",
    ),
    CheckSpec(
        "B001",
        "declared fixture postconditions, independently observed",
        "declared_contract",
        "medium",
        listing="B001:<scenario>",
    ),
    CheckSpec(
        "B002",
        "declared idempotency under two approved identical calls",
        "declared_contract",
        "medium",
        remediation="Honor the declared idempotency key without repeating the observed effect.",
        listing="B002:<scenario>",
    ),
    CheckSpec(
        "B003",
        "declared dataset completeness and domain pagination cursors",
        "declared_contract",
        "medium",
        remediation="Return the declared dataset with consistent cursors and a terminating "
        "final page.",
        listing="B003:<scenario>",
    ),
)
BY_ID = {spec.id: spec for spec in CHECKS}


def spec_for(check_id: str) -> CheckSpec | None:
    """Find a check by full check ID such as `SC002:write:second`."""
    return BY_ID.get(check_id.split(":", 1)[0])
