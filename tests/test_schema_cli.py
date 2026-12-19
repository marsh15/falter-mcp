import json
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from falter.cli import app


@pytest.mark.parametrize(
    ("schema", "expected_exit", "outcome"),
    [
        ({"type": "object"}, 0, "pass"),
        ({"type": "bogus"}, 1, "fail"),  # the SDK refuses this listing; Falter inspects it raw
        ({"type": "object", "properties": {"x": {"type": "bogus"}}}, 1, "fail"),
        ({"type": "object", "$ref": "https://example.invalid/schema"}, 2, "unsupported"),
    ],
)
def test_cli_inspects_advertised_schema_without_tool_calls(
    tmp_path: Path, schema: dict, expected_exit: int, outcome: str
) -> None:
    script = tmp_path / "server.py"
    script.write_text(
        """import json, sys
schema = json.loads(sys.argv[1])
for line in sys.stdin:
    request = json.loads(line)
    method = request.get('method')
    if method == 'tools/call':
        sys.exit(99)
    if 'id' not in request:
        continue
    if method == 'initialize':
        result = {'protocolVersion': '2025-11-25', 'capabilities': {'tools': {}},
                  'serverInfo': {'name': 'schema-fixture', 'version': '1'}}
    elif method == 'tools/list':
        result = {'tools': [{'name': 'example', 'inputSchema': schema}]}
    else:
        sys.exit(98)
    print(json.dumps({'jsonrpc': '2.0', 'id': request['id'], 'result': result}), flush=True)
"""
    )
    config = tmp_path / "target.json"
    config.write_text(
        json.dumps(
            {
                "schema_version": "1",
                "id": "schema-fixture",
                "command": [sys.executable, str(script), json.dumps(schema)],
                "maintainer_owned": True,
                "protocol_revision": "2025-11-25",
                "transport": "stdio",
                "budgets": {"schema_seconds": 5},
                "execution": "native",
                "identity": "schema-fixture-v1",
            }
        )
    )
    bundle = tmp_path / "bundle"
    run = CliRunner().invoke(app, ["run", str(config), "--output", str(bundle)])
    assert run.exit_code == expected_exit, (run.output, run.exception)
    result = json.loads((bundle / "result.json").read_text())
    check = next(c for c in result["checks"] if c["check_id"] == "SC001:example:inputSchema")
    assert check["outcome"] == outcome
    assert check["evidence"]["tool"] == "example"
    assert result["tools_exercised"] == []
    assert all(
        '"method":"tools/call"' not in message
        for item in result["evidence"]
        for message in item["messages"]
    )
    if outcome == "fail":
        assert any(finding["check_id"] == check["check_id"] for finding in result["findings"])
