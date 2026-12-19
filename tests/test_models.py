import pytest
from pydantic import ValidationError

from falter.models import Budgets, CheckResult, Outcome, Profile, TargetConfig


def target(**changes):
    values = dict(
        schema_version="1",
        id="target",
        command=["server"],
        maintainer_owned=True,
        protocol_revision="2025-11-25",
        transport="stdio",
        execution="native",
        identity="sha256:abc",
    )
    values.update(changes)
    return values


def profile(**changes):
    values = dict(
        schema_version="1",
        id="profile",
        version="1",
        target_identity="sha256:abc",
        tool_allowlist=["write"],
        scenarios=[
            dict(id="one", tool="write", arguments={}, expected_files={"dir/file.txt": "content"})
        ],
    )
    values.update(changes)
    return values


def test_defaults_are_independent():
    first = CheckResult(check_id="one", outcome=Outcome.PASS, message="")
    second = CheckResult(check_id="two", outcome=Outcome.PASS, message="")
    first.evidence["item"] = 1
    assert second.evidence == {}
    assert second.rule_basis == "declared_contract"
    assert TargetConfig(**target()).budgets == Budgets()


@pytest.mark.parametrize(
    "changes",
    [
        dict(command=[]),
        dict(command=[""]),
        dict(maintainer_owned=False),
        dict(protocol_revision="old"),
        dict(transport="http"),
        dict(execution="docker"),
        dict(identity=""),
        dict(extra="value"),
        dict(env={"x": 1}),
        dict(budgets={"rpc_calls": 0}),
        dict(budgets={"startup_seconds": -1}),
        dict(budgets={"message_bytes": True}),
    ],
)
def test_invalid_targets_rejected(changes):
    with pytest.raises(ValidationError):
        TargetConfig(**target(**changes))


@pytest.mark.parametrize(
    "path", ["", ".", "../file", "a/../file", "/file", "a\\file", "a//file", "a/./file", "C:/file"]
)
def test_fixture_paths_must_be_portable(path):
    with pytest.raises(ValidationError):
        Profile(**profile(seed_files={path: "content"}))
    with pytest.raises(ValidationError):
        Profile(
            **profile(
                scenarios=[
                    dict(id="one", tool="write", arguments={}, expected_files={path: "content"})
                ]
            )
        )


def test_scenarios_require_allowed_tools_and_unique_ids():
    scenario = dict(id="one", tool="write", arguments={}, expected_files={})
    with pytest.raises(ValidationError):
        Profile(**profile(scenarios=[scenario, scenario]))
    with pytest.raises(ValidationError):
        Profile(**profile(tool_allowlist=[]))


@pytest.mark.parametrize("value", [float("inf"), float("-inf"), float("nan")])
def test_deadlines_must_be_finite(value):
    with pytest.raises(ValidationError):
        Budgets(scan_seconds=value)


def http_target(**changes):
    values = target(
        transport="streamable_http", execution="endpoint", command=[], url="https://example.org/mcp"
    )
    values.update(changes)
    return values


@pytest.mark.parametrize(
    "url",
    [
        "https://example.org/mcp",
        "http://localhost:8000/mcp",
        "http://127.0.0.1/mcp",
        "http://[::1]/mcp",
    ],
)
def test_http_endpoint_and_modern_revision(url):
    config = TargetConfig(
        **http_target(
            url=url, protocol_revision="2026-07-28", headers={"Authorization": "MCP_TOKEN"}
        )
    )
    assert config.url == url
    assert config.headers == {"Authorization": "MCP_TOKEN"}


@pytest.mark.parametrize(
    "changes",
    [
        dict(url="http://example.org/mcp"),
        dict(url="https://user:password@example.org"),
        dict(url="https://example.org/#fragment"),
        dict(url="https://example.org/#"),
        dict(url="https://example.org:invalid"),
        dict(url="https://example.org/\nsecret"),
        dict(url="relative"),
        dict(url=None),
        dict(command=["server"]),
        dict(env={"X": "Y"}),
        dict(execution="native"),
    ],
)
def test_http_invalid_config_rejected(changes):
    with pytest.raises(ValidationError):
        TargetConfig(**http_target(**changes))


def test_stdio_rejects_endpoint_options_and_budget_allows_zero():
    for changes in [
        dict(url="https://example.org"),
        dict(headers={"X": "SOURCE"}),
        dict(execution="endpoint"),
    ]:
        with pytest.raises(ValidationError):
            TargetConfig(**target(**changes))
    assert Budgets(mrtr_rounds=0).mrtr_rounds == 0
    with pytest.raises(ValidationError):
        Budgets(mrtr_rounds=-1)


def test_scenario_supports_absent_file_and_invalid_arguments():
    config = Profile(
        **profile(
            scenarios=[
                dict(
                    id="one",
                    tool="write",
                    arguments={},
                    argument_mode="invalid",
                    expected_files={"absent": None},
                )
            ]
        )
    )
    assert config.scenarios[0].expected_files == {"absent": None}
    assert config.scenarios[0].argument_mode == "invalid"
    with pytest.raises(ValidationError):
        Profile(**profile(seed_files={"nul\0file": "content"}))
