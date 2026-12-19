"""A tool reply does not finish observation of the native process's output."""

import asyncio
import sys
from pathlib import Path

import pytest

from falter.models import Budgets, Profile, TargetConfig
from falter.runner import run

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("overflow", [False, True])
def test_shutdown_capture_controls_final_gate(tmp_path: Path, monkeypatch, overflow: bool):
    script = tmp_path / "writer.py"
    source = (ROOT / "examples/file_writer.py").read_text()
    # The server prints its diagnostics while stopping, whether it is told to by a closed input
    # (the normal case) or by SIGTERM, so output after the last reply is still accounted for.
    shutdown = f"""import atexit, signal, time

def diagnostics():
    if {overflow!r}:
        os.write(2, b"ordinary shutdown diagnostics\\n" * 300)
        time.sleep(0.05)

def shutdown(signum, frame):
    diagnostics()
    raise SystemExit(0)
atexit.register(diagnostics)
signal.signal(signal.SIGTERM, shutdown)
"""
    script.write_text(
        source.replace('if __name__ == "__main__":', shutdown + '\nif __name__ == "__main__":')
    )
    monkeypatch.setenv("FALTER_SHUTDOWN_SENTINEL", "dummy-unused-value")
    target = TargetConfig(
        schema_version="1",
        id="shutdown",
        command=[sys.executable, str(script), "fixed"],
        maintainer_owned=True,
        protocol_revision="2025-11-25",
        transport="stdio",
        execution="native",
        identity="falter-demo-v2",
        env={"VALUE": "FALTER_SHUTDOWN_SENTINEL"},
        budgets=Budgets(schema_seconds=5, capture_bytes=4096),
    )
    profile = Profile.model_validate_json((ROOT / "examples/profile.json").read_text())
    profile = profile.model_copy(
        update={"sensitive_sources": ["FALTER_SHUTDOWN_SENTINEL"], "forbid_secret_logs": True}
    )
    result = asyncio.run(run(target, profile, tmp_path / "run"))
    checks = {check["check_id"]: check for check in result["checks"]}
    assert result["exit_code"] == (2 if overflow else 0)
    assert checks["OP001:write-content"]["outcome"] == ("inconclusive" if overflow else "pass")
    assert checks["B001:write-content"]["outcome"] == ("inconclusive" if overflow else "pass")
    if overflow:
        assert result["usage"]["captured_bytes"] > target.budgets.capture_bytes
        assert "capture budget" in checks["B001:write-content"]["message"]
        assert result["findings"] == []
