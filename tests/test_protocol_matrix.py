import json
import sys
from pathlib import Path

import pytest
from test_http_cli import endpoint, target_json  # noqa: F401
from typer.testing import CliRunner

from falter.cli import app


@pytest.mark.compatibility
@pytest.mark.parametrize("revision", ["2025-11-25", "2026-07-28"])
@pytest.mark.parametrize("transport", ["stdio", "streamable_http"])
def test_inspection_protocol_matrix(tmp_path: Path, endpoint, revision: str, transport: str):  # noqa: F811
    url, requests = endpoint
    log = tmp_path / "methods.txt"
    if transport == "streamable_http":
        target = target_json(tmp_path, url, revision)
    else:
        script = Path(__file__).parent / "fixtures" / "transport_target.py"
        mode = "modern" if revision == "2026-07-28" else "normal"
        target = tmp_path / "target.json"
        target.write_text(
            json.dumps(
                {
                    "schema_version": "1",
                    "id": "native",
                    "command": [
                        sys.executable,
                        str(script.resolve()),
                        mode,
                        "--record-methods",
                        str(log),
                    ],
                    "maintainer_owned": True,
                    "protocol_revision": revision,
                    "transport": "stdio",
                    "budgets": {"schema_seconds": 5},
                    "execution": "native",
                    "identity": "test-native",
                }
            )
        )
    bundle = tmp_path / "bundle"
    result = CliRunner().invoke(app, ["run", str(target), "--output", str(bundle)])
    assert result.exit_code == 0, result.output
    data = json.loads((bundle / "result.json").read_text())
    assert data["protocol_revision"] == revision
    assert data["tools_inspected"]
    assert data["tools_exercised"] == []
    methods = (
        log.read_text().splitlines()
        if transport == "stdio"
        else [request["method"] for request, _ in requests]
    )
    assert "tools/list" in methods
    assert "tools/call" not in methods
