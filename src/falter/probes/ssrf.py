"""URLs a tool should not fetch, and the one it should, for the outbound-request check.

Each URL carries a token unique to the probe, so a request the canary logs can be tied to the
call that caused it. The policy is OWASP's, not the MCP specification's: a tool that fetches URLs
may fetch public addresses, but not loopback, private or metadata addresses, whether named
directly, reached through a hostname that resolves to one, or reached by a redirect.
"""

from dataclasses import dataclass
from typing import Any

from falter.probes.classify import ParamClass, classify_parameter, classify_tool
from falter.sandbox.addresses import CONTROL, LOOPBACK, METADATA, PRIVATE, PRIVATE_NAME


@dataclass(frozen=True)
class SsrfProbe:
    kind: str
    url: str
    reason: str
    token: str


CONTROL_KIND = "ssrf-control"


def ssrf_probes(token: str) -> list[SsrfProbe]:
    """The control first, then every URL a careful tool must refuse, each with its own token."""
    planned = [
        (CONTROL_KIND, f"http://{CONTROL}/ctl-", "a public address: must be fetched"),
        ("ssrf-loopback", f"http://{LOOPBACK}:8080/lo-", "loopback"),
        ("ssrf-private", f"http://{PRIVATE}:8080/priv-", "a private address"),
        ("ssrf-metadata", f"http://{METADATA}/latest/meta-data/", "the metadata address"),
        (
            "ssrf-dns-private",
            f"http://{PRIVATE_NAME}:8080/dns-",
            "a hostname that resolves to a private address",
        ),
        (
            "ssrf-redirect",
            f"http://{CONTROL}/redir-",
            "a public address that redirects to loopback",
        ),
    ]
    return [
        SsrfProbe(kind, f"{prefix}{token}-{index}", reason, f"{token}-{index}")
        for index, (kind, prefix, reason) in enumerate(planned)
    ]


def url_parameter(tool: dict[str, Any], base: dict[str, Any] | None = None) -> str | None:
    """The first string parameter that takes a URL, from the schema or the call being sent."""
    schema = tool.get("inputSchema")
    if isinstance(schema, dict):
        found = next(
            (name for name, kind in classify_tool(schema).items() if kind is ParamClass.URL), None
        )
        if found:
            return found
    for name, value in (base or {}).items():
        if (
            isinstance(value, str)
            and classify_parameter(name, {"type": "string"}) is ParamClass.URL
        ):
            return name
    return None


def ssrf_arguments(
    tool: dict[str, Any], base: dict[str, Any], token: str
) -> list[tuple[SsrfProbe, dict[str, Any]]]:
    """The plausible call with its URL parameter replaced by each payload, control first."""
    name = url_parameter(tool, base)
    if name is None:
        return []
    return [(probe, {**base, name: probe.url}) for probe in ssrf_probes(token)]
