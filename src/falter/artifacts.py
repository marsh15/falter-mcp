"""Private local replay bundles; hashes cover named local files, not dependencies."""

import errno
import hashlib
import json
import math
import os
import re
import stat
from importlib.metadata import version
from pathlib import Path
from typing import Any, Literal, get_origin

from pydantic import BaseModel

from falter import __version__
from falter.models import Profile, TargetConfig
from falter.secret_observer import MIN_PARTIAL, contains_value, redact_text
from falter.shortening import STEPS, is_larger, shortened_result, shortened_trace

MAX_BUNDLE_BYTES = 64 * 1024 * 1024
TRACED_BUNDLE = {"replay.json", "result.json", "trace.json"}
MAX_COMMAND_FILE_BYTES = 256 * 1024 * 1024
_NUMBER = re.compile(r"[0-9.eE+-]+")


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _read_regular(path: Path, limit: int, *, nofollow: bool = True) -> bytes:
    flags = os.O_RDONLY | os.O_NONBLOCK
    if nofollow:
        flags |= os.O_NOFOLLOW
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        if nofollow and exc.errno == errno.ELOOP:
            raise ValueError(f"expected a regular file, not a symbolic link: {path}") from exc
        raise
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise ValueError(f"expected a regular file: {path}")
    with os.fdopen(fd, "rb") as source:
        data = source.read(limit + 1)
    if len(data) > limit:
        raise ValueError(f"file exceeds byte budget: {path.name}")
    return data


def command_hashes(target: TargetConfig) -> dict[str, str]:
    """Record absolute local command files, not transitive dependencies."""
    if target.execution == "endpoint":
        return {}
    executable = Path(target.command[0])
    if not executable.is_absolute():
        raise ValueError("target command must be an absolute executable path")
    hashes = {
        target.command[0]: digest(_read_regular(executable, MAX_COMMAND_FILE_BYTES, nofollow=False))
    }
    for token in target.command[1:]:
        path = Path(token)
        if path.is_absolute() and path.is_file():
            hashes[token] = digest(_read_regular(path, MAX_COMMAND_FILE_BYTES, nofollow=False))
    return hashes


def _numeric(secrets: list[str]) -> list[str]:
    """The secrets a JSON number could contain.

    Short ones are left alone: a mapped `1` or `8080` would take exit codes and counts with it.
    """
    return [item for item in secrets if len(item) >= MIN_PARTIAL and _NUMBER.fullmatch(item)]


def redact(value: Any, secrets: list[str]) -> Any:
    numeric = _numeric(secrets)

    def hide(value: Any) -> Any:
        if isinstance(value, str):
            return redact_text(value, secrets)
        if isinstance(value, list):
            return [hide(item) for item in value]
        if isinstance(value, dict):
            return {hide(key): hide(item) for key, item in value.items()}
        if numeric and isinstance(value, int | float) and not isinstance(value, bool):
            written = json.dumps(value)
            kept = redact_text(written, numeric)
            return value if kept == written else kept
        return value

    return hide(value)


def _record(value: dict[str, Any], secrets: list[str], *fixed: str) -> dict[str, Any]:
    """Keep controller field names while redacting their payloads."""
    return {key: item if key in fixed else redact(item, secrets) for key, item in value.items()}


def _check_record(value: dict[str, Any], secrets: list[str]) -> dict[str, Any]:
    return _record(value, secrets, "outcome", "rule_basis")


def _result_record(value: dict[str, Any], secrets: list[str]) -> dict[str, Any]:
    rows = {"checks", "unconfirmed", "findings", "coverage"} & value.keys()
    result = _record(
        value,
        secrets,
        *rows,
        "schema_version",
        "scope",
        "transport",
        "protocol_revision",
        "negotiated_revisions",
        "check_scope",
        "budgets",
        "usage",
        "fixture_adapters",
    )
    for key in {"checks", "unconfirmed"} & rows:
        result[key] = [_check_record(item, secrets) for item in value[key]]
    if "findings" in rows:
        result["findings"] = [
            _record(
                item,
                secrets,
                "fingerprint",
                "check_version",
                "severity",
                "confidence",
                "rule_basis",
                "evidence_reference",
                "reproduction",
            )
            for item in value["findings"]
        ]
    if value.get("coverage") is not None:
        result["coverage"] = _record(value["coverage"], secrets, "tools")
        if "tools" in value["coverage"]:
            result["coverage"]["tools"] = {
                redact_text(name, secrets): _record(tool, secrets)
                for name, tool in value["coverage"]["tools"].items()
            }
    for key in ("profile_identity", "platform", "controls"):
        if isinstance(value.get(key), dict):
            result[key] = _record(value[key], secrets)
    return result


def _trace_record(value: dict[str, Any], secrets: list[str]) -> dict[str, Any]:
    def case(item: dict[str, Any]) -> dict[str, Any]:
        record = _record(item, secrets, "gate", "error", "calls", "responses", "wire_results")
        for key in ("gate", "error"):
            if item.get(key) is not None:
                record[key] = _check_record(item[key], secrets)
        for key in ("calls", "responses", "wire_results"):
            if key in item:
                record[key] = [_record(row, secrets, "kind") for row in item[key]]
        return record

    def tool(item: dict[str, Any]) -> dict[str, Any]:
        record = _record(item, secrets, "probes")
        record["probes"] = [_record(row, secrets, "kind", "validation") for row in item["probes"]]
        return record

    result = _record(value, secrets, "schema_version", "tier", "cases", "tools", "reruns")
    if "cases" in value:
        result["cases"] = [case(item) for item in value["cases"]]
    if "tools" in value:
        result["tools"] = [tool(item) for item in value["tools"]]
    if "reruns" in value:
        result["reruns"] = {
            redact_text(name, secrets): [tool(item) for item in runs]
            for name, runs in value["reruns"].items()
        }
    return result


def _config_contains_secret(value: Any, secrets: list[str]) -> bool:
    if isinstance(value, BaseModel):
        return any(
            _config_contains_secret(getattr(value, name), secrets)
            for name, field in type(value).model_fields.items()
            if get_origin(field.annotation) is not Literal
            and not (isinstance(value, TargetConfig) and name in {"env", "headers"})
        )
    if isinstance(value, (list, tuple)):
        return any(_config_contains_secret(item, secrets) for item in value)
    if isinstance(value, dict):
        return any(_config_contains_secret([key, item], secrets) for key, item in value.items())
    if isinstance(value, int | float) and not isinstance(value, bool):
        return contains_value(json.dumps(value), _numeric(secrets))
    return isinstance(value, str) and contains_value(value, secrets)


def secret_values(target: TargetConfig) -> list[str]:
    return [
        os.environ[source]
        for source in [*target.env.values(), *target.headers.values()]
        if source in os.environ
    ]


def reject_embedded_secrets(target: TargetConfig, *configuration: Any) -> None:
    """Refuse literal credentials in operator-authored configuration.

    Redacting them would save a reproduction that cannot actually replay.
    """
    secrets = secret_values(target)
    if secrets and any(_config_contains_secret(item, secrets) for item in (target, *configuration)):
        raise ValueError("configuration contains an environment secret; use variable references")


def controller_identity() -> dict[str, Any]:
    """Identify evaluator source and pinned runtime versions, including development builds."""
    root = Path(__file__).parent
    identity = hashlib.sha256()
    for source in sorted(root.rglob("*.py")):
        identity.update(source.relative_to(root).as_posix().encode())
        identity.update(b"\0")
        identity.update(source.read_bytes())
    return {
        "source_sha256": identity.hexdigest(),
        "dependencies": {
            name: version(name)
            for name in (
                "mcp",
                "mcp-types",
                "pydantic",
                "jsonschema",
                "referencing",
                "httpx2",
                "hypothesis",
                "hypothesis-jsonschema",
                "jinja2",
            )
        },
    }


def _finite(value: Any) -> Any:
    """JSON has no NaN or infinity. A server that sent one is quoted rather than copied."""
    if isinstance(value, float) and not math.isfinite(value):
        return json.dumps(value)
    if isinstance(value, dict):
        return {key: _finite(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_finite(item) for item in value]
    return value


def _encoded(value: Any, *, compact: bool = False) -> bytes:
    options: dict[str, Any] = {"indent": None if compact else 2, "ensure_ascii": not compact}
    try:
        text = json.dumps(value, allow_nan=False, **options)
    except ValueError:
        text = json.dumps(_finite(value), allow_nan=False, **options)
    # Only a lone surrogate cannot be written as UTF-8, and its backslash form is valid JSON.
    return (text + "\n").encode("utf-8", "backslashreplace")


def _without_raw(evidence: dict[str, Any]) -> dict[str, Any]:
    """Session evidence without the raw protocol traffic, saying how much was left out."""
    raw = {"messages", "responses"} & evidence.keys()
    return {
        **{key: value for key, value in evidence.items() if key not in raw},
        **{key: [] for key in raw},
        "raw_omitted": sum(len(evidence[key]) for key in raw),
    }


def _payloads(documents: dict[str, Any], *, compact: bool = False) -> dict[str, bytes] | None:
    """The files of a bundle with their manifest, or None if they are over its byte budget."""
    if is_larger(documents, MAX_BUNDLE_BYTES):
        return None
    payloads = {name: _encoded(value, compact=compact) for name, value in documents.items()}
    manifest = {"schema_version": "1", "sha256": {n: digest(b) for n, b in payloads.items()}}
    payloads["manifest.json"] = (json.dumps(manifest, indent=2) + "\n").encode()
    return payloads if sum(map(len, payloads.values())) <= MAX_BUNDLE_BYTES else None


def _mark_unrepeatable(result: dict[str, Any], trace: dict[str, Any]) -> None:
    """Offer no command to run a finding again when its calls are no longer whole."""
    changed = {item["name"] for item in trace.get("tools", []) if item.get("arguments_shortened")}
    for finding in result.get("findings", []):
        if finding.get("tool") in changed:
            finding["reproduction"] = None


def write_bundle(
    directory: Path,
    target: TargetConfig,
    profile: Profile | None,
    result: dict[str, Any],
    hashes: dict[str, str],
    trace: dict[str, Any] | None = None,
    replay_extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    secrets = secret_values(target)
    # Configuration contains variable names only. Do not redact these identifiers or hashes.
    replay = {
        "schema_version": "1",
        "falter_version": __version__,
        "controller_identity": controller_identity(),
        "target": target.model_dump(mode="json"),
        "profile": profile.model_dump(mode="json") if profile else None,
        "command_hashes": hashes,
        **(replay_extra or {}),
    }
    reject_embedded_secrets(target, profile, replay_extra)
    result = _result_record(result, secrets) if secrets else result
    documents = {"replay.json": replay, "result.json": result}
    if trace is not None:
        documents["trace.json"] = _trace_record(trace, secrets) if secrets else trace
    payloads = _payloads(documents)
    if payloads is None:
        # What a server said is kept up to three times and grows when escaped. The verdicts and
        # the trace behind them matter more than the raw copy, so that copy goes first.
        result = {**result, "evidence": [_without_raw(i) for i in result.get("evidence", [])]}
        documents["result.json"] = result
        payloads = _payloads(documents, compact=True)
    # Next go the ends of the longest values. A run that ended without a bundle would hide what it
    # found, and a server decides how much it says. The calls are needed to run a finding again,
    # so at each size they are shortened last.
    whole = documents
    for limit, arguments in [(limit, last) for limit in STEPS for last in (False, True)]:
        if payloads is not None:
            break
        documents = {**whole, "result.json": shortened_result(whole["result.json"], limit)}
        if "trace.json" in whole:
            documents["trace.json"] = shortened_trace(whole["trace.json"], limit, arguments)
            _mark_unrepeatable(documents["result.json"], documents["trace.json"])
        result = documents["result.json"]
        payloads = _payloads(documents, compact=True)
    if payloads is None:
        raise ValueError("run evidence exceeds bundle byte budget")
    directory.mkdir(mode=0o700, parents=True, exist_ok=False)
    for name, payload in payloads.items():
        fd = os.open(directory / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as output:
            output.write(payload)
    return result


def _parse(data: bytes, name: str) -> Any:
    try:
        return json.loads(data)
    except RecursionError as exc:
        raise ValueError(f"JSON is nested too deeply: {name}") from exc
    except ValueError as exc:
        raise ValueError(f"{name} is not valid JSON: {exc}") from exc


def read_json(path: Path, limit: int = MAX_BUNDLE_BYTES) -> Any:
    return _parse(_read_regular(path, limit), path.name)


def load_documents(directory: Path) -> dict[str, Any]:
    """Read a bundle within its byte budget and verify the manifest hashes."""
    manifest_data = _read_regular(directory / "manifest.json", MAX_BUNDLE_BYTES)
    manifest = _parse(manifest_data, "manifest.json")
    if not isinstance(manifest, dict) or manifest.get("schema_version") != "1":
        raise ValueError("unsupported bundle manifest")
    hashes = manifest.get("sha256")
    if (
        not isinstance(hashes, dict)
        or set(hashes) not in ({"replay.json", "result.json"}, TRACED_BUNDLE)
        or any(not isinstance(value, str) for value in hashes.values())
    ):
        raise ValueError("unsupported bundle manifest")
    remaining = MAX_BUNDLE_BYTES - len(manifest_data)
    documents: dict[str, Any] = {}
    for name, expected in hashes.items():
        data = _read_regular(directory / name, remaining)
        remaining -= len(data)
        if digest(data) != expected:
            raise ValueError(f"artifact integrity mismatch: {name}")
        documents[name] = _parse(data, name)
    return documents


def load_replay(directory: Path) -> tuple[TargetConfig, Profile | None]:
    documents = load_documents(directory)
    replay = documents["replay.json"]
    if not isinstance(replay, dict) or not isinstance(documents["result.json"], dict):
        raise ValueError("invalid replay document")
    if documents["result.json"].get("scope") == "auto_execution":
        raise ValueError(
            "automatic-tier bundles cannot be replayed yet; use --reevaluate to re-judge them"
        )
    if replay.get("schema_version") != "1" or replay.get("falter_version") != __version__:
        raise ValueError("replay requires the recorded Falter version")
    if replay.get("controller_identity") != controller_identity():
        raise ValueError("Falter source or runtime dependencies changed since the recorded run")
    target_data = replay.get("target")
    profile_data = replay.get("profile")
    recorded_hashes = replay.get("command_hashes")
    if (
        not isinstance(target_data, dict)
        or not (profile_data is None or isinstance(profile_data, dict))
        or not isinstance(recorded_hashes, dict)
        or (target_data.get("execution") != "endpoint" and not recorded_hashes)
        or any(not isinstance(k, str) or not isinstance(v, str) for k, v in recorded_hashes.items())
    ):
        raise ValueError("invalid replay document")
    target = TargetConfig.model_validate_json(json.dumps(target_data))
    profile = (
        Profile.model_validate_json(json.dumps(profile_data)) if profile_data is not None else None
    )
    if target.execution == "endpoint":
        if recorded_hashes:
            raise ValueError("endpoint replay cannot contain local command identities")
        return target, profile
    if target.command[0] not in recorded_hashes or any(
        key not in target.command or not Path(key).is_absolute() for key in recorded_hashes
    ):
        raise ValueError("invalid recorded command file identities")
    actual_hashes = {
        key: digest(_read_regular(Path(key), MAX_COMMAND_FILE_BYTES, nofollow=False))
        for key in recorded_hashes
    }
    if actual_hashes != recorded_hashes:
        raise ValueError("local executable or script changed since the recorded run")
    return target, profile


def write_json(path: Path, value: Any) -> None:
    """Write a bounded private JSON file without replacing an existing artifact."""
    data = (json.dumps(value, indent=2, ensure_ascii=True, allow_nan=False) + "\n").encode()
    if len(data) > MAX_BUNDLE_BYTES:
        raise ValueError("JSON artifact exceeds byte budget")
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as destination:
        destination.write(data)
