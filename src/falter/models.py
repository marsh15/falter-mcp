"""Strict, portable contracts for a Falter run."""

import json
import re
from enum import StrEnum
from pathlib import PurePosixPath
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

NonEmptyString = Annotated[str, Field(min_length=1)]
PositiveInt = Annotated[int, Field(gt=0)]
PositiveFloat = Annotated[float, Field(gt=0)]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class Outcome(StrEnum):
    PASS = "pass"
    FAIL = "fail"
    ADVISORY = "advisory"
    NOT_APPLICABLE = "not_applicable"
    UNSUPPORTED = "unsupported"
    BLOCKED = "blocked"
    INCONCLUSIVE = "inconclusive"
    HARNESS_ERROR = "harness_error"


class CheckResult(Contract):
    check_id: NonEmptyString
    outcome: Outcome
    required: bool = True
    message: str
    evidence: dict[str, Any] = Field(default_factory=dict)
    rule_basis: str = "declared_contract"


class Budgets(Contract):
    startup_seconds: PositiveFloat = 30
    call_seconds: PositiveFloat = 30
    scenario_seconds: PositiveFloat = 120
    scan_seconds: PositiveFloat = 600
    schema_seconds: PositiveFloat = 1
    schema_bytes: PositiveInt = 262_144
    schema_depth: PositiveInt = 64
    shutdown_seconds: PositiveFloat = 5
    message_bytes: PositiveInt = 2_097_152
    capture_bytes: PositiveInt = 16_777_216
    rpc_calls: PositiveInt = 200
    mrtr_rounds: Annotated[int, Field(ge=0)] = 5


def validate_schema_resource_ids(
    value: dict[str, dict[str, Any] | bool],
) -> dict[str, dict[str, Any] | bool]:
    if len(value) > 64:
        raise ValueError("at most 64 schema resources may be supplied")
    for identifier in value:
        parsed = urlsplit(identifier)
        if (
            parsed.scheme not in {"http", "https", "urn"}
            or "#" in identifier
            or any(ord(char) <= 32 or ord(char) == 127 for char in identifier)
            or parsed.username is not None
            or parsed.password is not None
            or (parsed.scheme in {"http", "https"} and not parsed.hostname)
            or (parsed.scheme == "urn" and not parsed.path)
            or identifier == "urn:falter:schema"
        ):
            raise ValueError(
                "schema resource IDs must be absolute HTTP(S) or URN identifiers without fragments"
            )
    return value


class TargetConfig(Contract):
    schema_version: Literal["1"]
    id: NonEmptyString
    command: list[NonEmptyString] = Field(default_factory=list)
    url: str | None = None
    headers: dict[str, str] = Field(default_factory=dict)
    maintainer_owned: Literal[True]
    protocol_revision: Literal["2025-11-25", "2026-07-28", "auto"]
    transport: Literal["stdio", "streamable_http"]
    execution: Literal["native", "endpoint"]
    identity: NonEmptyString
    env: dict[str, str] = Field(default_factory=dict)
    schema_resources: Annotated[dict[str, dict[str, Any] | bool], Field(max_length=64)] = Field(
        default_factory=dict
    )
    budgets: Budgets = Field(default_factory=Budgets)

    _resources = field_validator("schema_resources")(validate_schema_resource_ids)

    @model_validator(mode="after")
    def validate_transport(self) -> "TargetConfig":
        if self.transport == "stdio":
            if (
                self.execution != "native"
                or not self.command
                or self.url is not None
                or self.headers
            ):
                raise ValueError("stdio requires a native command without URL or headers")
        else:
            if self.execution != "endpoint" or not self.url or self.command or self.env:
                raise ValueError("streamable HTTP requires an endpoint URL without command or env")
            try:
                parsed = urlsplit(self.url)
                port = parsed.port
            except ValueError as exc:
                raise ValueError("invalid endpoint URL") from exc
            if (
                parsed.scheme not in {"http", "https"}
                or not parsed.hostname
                or parsed.username is not None
                or parsed.password is not None
                or "#" in self.url
                or any(ord(char) <= 32 or ord(char) == 127 for char in self.url)
                or (port is not None and port == 0)
            ):
                raise ValueError(
                    "endpoint URL must be an absolute HTTP(S) URL without userinfo or fragment"
                )
            if parsed.scheme == "http" and parsed.hostname.lower() not in {
                "localhost",
                "127.0.0.1",
                "::1",
            }:
                raise ValueError("cleartext HTTP is limited to loopback endpoints")
        return self


def _validate_fixture_paths[FileValue](
    files: dict[str, FileValue],
) -> dict[str, FileValue]:
    for name in files:
        parts = name.split("/")
        if (
            not name
            or "\\" in name
            or "\0" in name
            or PurePosixPath(name).is_absolute()
            or any(part in {"", ".", ".."} for part in parts)
            or ":" in parts[0]
        ):
            raise ValueError(f"fixture path must be portable and relative: {name!r}")
    return files


_HTTP_METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}
_HEADER_NAME = re.compile(r"^[!#$%&'*+.^_`|~0-9A-Za-z-]+$")


class HttpRequestExpectation(Contract):
    method: str
    path: str
    body: str = ""

    @field_validator("method")
    @classmethod
    def valid_method(cls, value: str) -> str:
        if value not in _HTTP_METHODS:
            raise ValueError("unsupported HTTP method")
        return value

    @field_validator("path")
    @classmethod
    def valid_path(cls, value: str) -> str:
        if not value.startswith("/") or any(c in value for c in "\r\n\0"):
            raise ValueError(
                "HTTP fixture path must start with / and contain no control characters"
            )
        return value


class HttpRoute(HttpRequestExpectation):
    method: str = "GET"
    status: Annotated[int, Field(ge=100, le=599)] = 200
    headers: dict[str, str] = Field(default_factory=dict)

    @field_validator("headers")
    @classmethod
    def valid_headers(cls, value: dict[str, str]) -> dict[str, str]:
        for name, content in value.items():
            if (
                not _HEADER_NAME.fullmatch(name)
                or name.lower() in {"content-length", "transfer-encoding"}
                or any(c in content for c in "\r\n\0")
            ):
                raise ValueError("invalid HTTP response header")
        return value


class HttpFixtureConfig(Contract):
    routes: list[HttpRoute]

    @model_validator(mode="after")
    def unique_routes(self) -> "HttpFixtureConfig":
        keys = [(route.method, route.path) for route in self.routes]
        if len(set(keys)) != len(keys):
            raise ValueError("HTTP fixture routes must be unique")
        return self


class ScenarioCall(Contract):
    id: NonEmptyString
    tool: NonEmptyString
    arguments: dict[str, Any]
    continuations: list[dict[str, Any]] = Field(default_factory=list)


class PaginationContract(Contract):
    cursor_argument: NonEmptyString
    items_field: NonEmptyString
    next_cursor_field: NonEmptyString
    expected_items: Annotated[list[Any], Field(max_length=10_000)]

    @model_validator(mode="after")
    def distinct_fields(self) -> "PaginationContract":
        if self.items_field == self.next_cursor_field:
            raise ValueError("pagination items and cursor fields must be distinct")
        return self


class Scenario(Contract):
    id: NonEmptyString
    tool: NonEmptyString
    arguments: dict[str, Any]
    expected_files: dict[str, str | None] = Field(default_factory=dict)
    expected_json_files: dict[str, Any] = Field(default_factory=dict)
    expected_requests: list[HttpRequestExpectation] | None = None
    expected_results: dict[str, dict[str, Any]] = Field(default_factory=dict)
    idempotency_key: NonEmptyString | None = None
    allow_repeat_rejection: bool = False
    pagination: PaginationContract | None = None
    argument_mode: Literal["valid", "invalid"] = "valid"
    output_only: bool = False
    continuations: list[dict[str, Any]] = Field(default_factory=list)
    follow_up_calls: Annotated[list[ScenarioCall], Field(max_length=31)] = Field(
        default_factory=list
    )
    required: bool = True

    _paths = field_validator("expected_files", "expected_json_files")(_validate_fixture_paths)

    @model_validator(mode="after")
    def validate_output_only(self) -> "Scenario":
        if self.pagination is not None:
            if self.idempotency_key or self.argument_mode != "valid" or self.output_only:
                raise ValueError(
                    "pagination requires a valid-input fixture scenario without idempotency"
                )
            if not self.follow_up_calls:
                raise ValueError("pagination requires at least two explicitly approved calls")
            cursor = self.pagination.cursor_argument
            initial = self.arguments.get(cursor)
            if initial is not None and (
                not isinstance(initial, str) or not initial or initial.startswith("${")
            ):
                raise ValueError("pagination cursors must be nonempty strings or an initial null")
            fixed = {key: value for key, value in self.arguments.items() if key != cursor}
            seen = {initial} if initial is not None else set()
            for call in self.follow_up_calls:
                value = call.arguments.get(cursor)
                if (
                    not isinstance(value, str)
                    or not value
                    or value in seen
                    or value.startswith("${")
                ):
                    raise ValueError(
                        "follow-up pagination cursors must be distinct nonempty strings"
                    )
                seen.add(value)
                arguments = {key: value for key, value in call.arguments.items() if key != cursor}
                if (
                    call.tool != self.tool
                    or json.dumps(arguments, sort_keys=True) != json.dumps(fixed, sort_keys=True)
                    or json.dumps(call.continuations, sort_keys=True)
                    != json.dumps(self.continuations, sort_keys=True)
                ):
                    raise ValueError("pagination calls may change only the cursor argument")
        if self.allow_repeat_rejection and self.idempotency_key is None:
            raise ValueError("repeat rejection policy requires an explicit idempotency contract")
        if self.idempotency_key is not None:
            if self.argument_mode != "valid" or self.output_only or len(self.follow_up_calls) != 1:
                raise ValueError(
                    "idempotency requires exactly two valid calls and fixture assertions"
                )
            operation = self.arguments.get(self.idempotency_key)
            if not isinstance(operation, str) or not operation:
                raise ValueError("idempotency key must identify a nonempty string argument")
            repeated = self.follow_up_calls[0]
            if (
                repeated.tool != self.tool
                or json.dumps(repeated.arguments, sort_keys=True)
                != json.dumps(self.arguments, sort_keys=True)
                or json.dumps(repeated.continuations, sort_keys=True)
                != json.dumps(self.continuations, sort_keys=True)
            ):
                raise ValueError(
                    "idempotency calls must repeat the same tool, arguments and continuations"
                )
        if self.expected_results:
            if self.argument_mode != "valid" or self.output_only:
                raise ValueError("result expectations require a valid-input fixture scenario")
            call_ids = {"initial", *(call.id for call in self.follow_up_calls)}
            if not self.expected_results.keys() <= call_ids:
                raise ValueError("result expectations must name a configured call")
        if self.follow_up_calls:
            if self.argument_mode != "valid" or self.output_only:
                raise ValueError("call sequences require valid inputs and fixture postconditions")
            ids = ["initial", *(call.id for call in self.follow_up_calls)]
            if len(set(ids)) != len(ids):
                raise ValueError("call IDs must be unique; initial is reserved for the first call")
        if self.output_only and (
            self.argument_mode != "valid"
            or self.expected_files
            or self.expected_json_files
            or self.expected_requests is not None
        ):
            raise ValueError(
                "output-only scenarios cannot declare invalid inputs or fixture postconditions"
            )
        return self

    @property
    def has_assertions(self) -> bool:
        """Whether something independent of the tool's own reply can decide this scenario."""
        return bool(
            self.output_only
            or self.expected_files
            or self.expected_json_files
            or self.expected_requests is not None
        )

    def planned_calls(self) -> list[ScenarioCall]:
        return [
            ScenarioCall(
                id="initial",
                tool=self.tool,
                arguments=self.arguments,
                continuations=self.continuations,
            ),
            *self.follow_up_calls,
        ]

    def output_check_id(self, call: ScenarioCall) -> str:
        return f"SC002:{self.id}" + (f":{call.id}" if self.follow_up_calls else "")

    def behavior_check_id(self) -> str:
        family = (
            "SC003"
            if self.argument_mode == "invalid"
            else "B002"
            if self.idempotency_key
            else "B003"
            if self.pagination is not None
            else "B001"
        )
        return f"{family}:{self.id}"


class Profile(Contract):
    schema_version: Literal["1"]
    id: NonEmptyString
    version: NonEmptyString
    target_identity: NonEmptyString
    tool_allowlist: list[NonEmptyString]
    scenarios: list[Scenario]
    seed_files: dict[str, str] = Field(default_factory=dict)
    http_fixture: HttpFixtureConfig | None = None
    sensitive_sources: list[NonEmptyString] = Field(default_factory=list)
    forbid_secret_output: bool = False
    forbid_secret_logs: bool = False

    _paths = field_validator("seed_files")(_validate_fixture_paths)

    @model_validator(mode="after")
    def validate_scenarios(self) -> "Profile":
        if (self.forbid_secret_output or self.forbid_secret_logs) and not self.sensitive_sources:
            raise ValueError("secret policies require explicit sensitive sources")
        if self.http_fixture is None and any(
            s.expected_requests is not None for s in self.scenarios
        ):
            raise ValueError("request expectations require an HTTP fixture")
        ids = [scenario.id for scenario in self.scenarios]
        if len(ids) != len(set(ids)):
            raise ValueError("scenario IDs must be unique")
        check_ids = [
            scenario.output_check_id(call)
            for scenario in self.scenarios
            for call in scenario.planned_calls()
        ]
        if len(check_ids) != len(set(check_ids)):
            raise ValueError("scenario and call names must produce unique check IDs")
        allowed = set(self.tool_allowlist)
        if any(
            call.tool not in allowed
            for scenario in self.scenarios
            for call in scenario.planned_calls()
        ):
            raise ValueError("scenario tool must be in tool_allowlist")
        return self
