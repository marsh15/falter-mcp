"""Exercise spawned validators through the installed console entry point."""

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_console_profile_uses_default_schema_deadline(tmp_path: Path):
    config = tmp_path / "target.json"
    config.write_text(
        json.dumps(
            {
                "schema_version": "1",
                "id": "console-demo",
                "command": [sys.executable, str(ROOT / "examples" / "file_writer.py"), "fixed"],
                "maintainer_owned": True,
                "protocol_revision": "2025-11-25",
                "transport": "stdio",
                "execution": "native",
                "identity": "falter-demo-v2",
            }
        )
    )
    bundle = tmp_path / "run"
    invocation = subprocess.run(
        [
            str(Path(sys.executable).with_name("falter")),
            "run",
            str(config),
            "--profile",
            str(ROOT / "examples" / "profile.json"),
            "--exercise",
            "--output",
            str(bundle),
        ],
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert invocation.returncode == 0, invocation.stdout + invocation.stderr
    result = json.loads((bundle / "result.json").read_text())
    assert result["budgets"]["schema_seconds"] == 1
    assert [(check["check_id"], check["outcome"]) for check in result["checks"]] == [
        ("B001:write-content", "pass"),
        ("SC002:write-content", "pass"),
    ]


def test_console_bootstrap_does_not_load_the_execution_sdk():
    invocation = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; import falter.cli; assert 'mcp' not in sys.modules",
        ],
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert invocation.returncode == 0, invocation.stdout + invocation.stderr
