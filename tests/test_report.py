import json
import stat
from pathlib import Path

import pytest

from falter.artifacts import digest
from falter.report import render_report


def sample() -> dict:
    attack = '<script>alert("x")</script><a href="https://evil.test">link</a>'
    return {
        "schema_version": "1",
        "run_id": attack,
        "target_identity": attack,
        "scope": "profile_execution",
        "exit_code": 1,
        "platform": {"system": attack},
        "controls": {"note": attack},
        "evidence": [{"raw": attack}],
        "checks": [
            {
                "check_id": attack,
                "outcome": "fail",
                "required": True,
                "message": attack,
                "evidence": {"expected": attack, "observed": attack},
            }
        ],
    }


def test_escapes_untrusted_data_and_creates_private_file(tmp_path: Path):
    (tmp_path / "result.json").write_text(json.dumps(sample()))
    output = tmp_path / "report.html"
    render_report(tmp_path, output)
    html = output.read_text()
    assert "<script>" not in html
    assert "<a href=" not in html
    assert "&lt;script&gt;" in html
    assert "expected" in html and "observed" in html
    assert stat.S_IMODE(output.stat().st_mode) == 0o600
    with pytest.raises(FileExistsError):
        render_report(tmp_path, output)
    assert output.read_text() == html


@pytest.mark.parametrize(
    "change",
    [
        {"schema_version": "2"},
        {"checks": {}},
        {"exit_code": True},
        {
            "checks": [
                {
                    "check_id": "x",
                    "outcome": "invented",
                    "required": True,
                    "message": "x",
                    "evidence": {},
                }
            ]
        },
    ],
)
def test_rejects_malformed_results(tmp_path: Path, change: dict):
    data = sample()
    data.update(change)
    (tmp_path / "result.json").write_text(json.dumps(data))
    output = tmp_path / "report.html"
    with pytest.raises(ValueError):
        render_report(tmp_path, output)
    assert not output.exists()


def test_report_verifies_bundle_when_manifest_is_present(tmp_path: Path):
    documents = {"result.json": json.dumps(sample()).encode(), "replay.json": b"{}"}
    for name, payload in documents.items():
        (tmp_path / name).write_bytes(payload)
    (tmp_path / "manifest.json").write_text(
        json.dumps({"schema_version": "1", "sha256": {k: digest(v) for k, v in documents.items()}})
    )
    render_report(tmp_path, tmp_path / "verified.html")

    (tmp_path / "result.json").write_bytes(documents["result.json"] + b"\n")
    output = tmp_path / "tampered.html"
    with pytest.raises(ValueError, match="artifact integrity mismatch: result.json"):
        render_report(tmp_path, output)
    assert not output.exists()


def test_long_repetitive_evidence_renders_quickly(tmp_path: Path):
    import time

    data = sample()
    expected = {f"k{i}": "ab" * 2000 for i in range(400)}
    observed = {f"k{i}": "ba" * 2000 for i in range(400)}
    data["checks"][0]["evidence"] = {"expected": expected, "observed": observed}
    (tmp_path / "result.json").write_text(json.dumps(data))
    started = time.perf_counter()
    render_report(tmp_path, tmp_path / "report.html")
    assert time.perf_counter() - started < 10


def test_a_long_check_message_is_not_copied_into_every_finding(tmp_path: Path):
    data = sample()
    data["checks"][0]["message"] = "m" * 100_000
    data["findings"] = [
        {"check_id": "x", "evidence_reference": "result.json#/checks/0", "severity": "high"}
        for _ in range(300)
    ]
    (tmp_path / "result.json").write_text(json.dumps(data))
    render_report(tmp_path, tmp_path / "report.html")
    html = (tmp_path / "report.html").read_text()
    assert html.count("m" * 100_000) == 1 and len(html) < 2_000_000
