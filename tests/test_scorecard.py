import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from falter.artifacts import digest
from falter.cli import app
from falter.scorecard import badge, build_scorecard, sarif


def check(check_id, outcome="pass", **evidence):
    return {"check_id": check_id, "outcome": outcome, "message": "m", "evidence": evidence}


def finding(check_id, severity="medium", tool="read_file", fingerprint="f" * 64):
    return {
        "check_id": check_id,
        "severity": severity,
        "tool": tool,
        "fingerprint": fingerprint,
        "remediation": "Fix it.",
    }


def result(checks, findings=(), **extra):
    return {
        "schema_version": "1",
        "exit_code": 0,
        "target_identity": "demo",
        "scope": "auto_execution",
        "negotiated_revisions": ["2025-11-25"],
        "check_scope": ["B005"],
        "checks": checks,
        "findings": list(findings),
        **extra,
    }


def test_outcomes_are_counted_by_what_they_say_about_the_server():
    card = build_scorecard(
        result(
            [
                check("P001/P002"),
                check("SC001:t:inputSchema"),
                check("SC003:t:wrong-type", "fail"),
                check("B005:t", "inconclusive"),
                check("B005:u", "blocked"),
                check("SA004:t", "not_applicable"),
                check("SC004", "advisory"),
            ]
        )
    )
    assert card["checks"] == {
        "applicable": 5,
        "reached_verdict": 3,
        "passed": 2,
        "failed": 1,
        "incomplete": 2,
        "not_applicable": 1,
        "advisory": 1,
    }
    assert card["families"]["SC"] == {"passed": 1, "failed": 1, "advisory": 1}
    assert card["families"]["B"] == {"incomplete": 2}


def test_findings_are_grouped_by_severity_and_by_the_kind_of_claim():
    card = build_scorecard(
        result(
            [check("SA002:t", "fail"), check("SC002:t:valid", "fail")],
            [finding("SA002:t", "high"), finding("SC002:t:valid", "medium", "t", "a" * 64)],
        )
    )
    assert card["findings"]["by_severity"] == {"high": 1, "medium": 1, "low": 0}
    assert card["findings"]["by_class"] == {"policy": 1, "spec": 1}
    assert [item["class"] for item in card["findings"]["items"]] == ["policy", "spec"]


def test_a_clean_result_says_no_issue_found_and_never_claims_security():
    card = build_scorecard(result([check("B005:t")], coverage=_coverage(4, 3, 3)))
    assert card["statement"].startswith("No issue found by these checks.")
    assert "not a claim that the server is secure" in card["statement"]
    assert "3 of 4 tools were probed" in card["statement"]


def _coverage(total, probed, succeeded):
    return {"tools_total": total, "tools_probed": probed, "tools_succeeded": succeeded, "tools": {}}


def test_a_result_where_nothing_reached_a_verdict_says_nothing_about_the_server():
    card = build_scorecard(result([check("B005:t", "blocked")]))
    assert card["statement"].startswith("No check reached a verdict")


def test_there_is_no_single_number_in_the_scorecard():
    text = json.dumps(build_scorecard(result([check("B005:t")])))
    for word in ("score", "grade", "rating", "rank"):
        assert word not in text


def test_unconfirmed_failures_are_counted_but_are_not_findings():
    card = build_scorecard(result([check("B005:t")], unconfirmed=[check("B005:u", "fail")]))
    assert card["unconfirmed"] == 1 and card["findings"]["total"] == 0


def test_the_badge_reads_findings_then_checks_reached():
    clean = build_scorecard(result([check("B005:t"), check("B005:u", "blocked")]))
    assert badge(clean) == {
        "schemaVersion": 1,
        "label": "falter",
        "message": "0 high · 0 medium · 1/2 checks",
        "color": "yellow",
    }
    perfect = build_scorecard(result([check("B005:t")]))
    assert badge(perfect)["color"] == "brightgreen"
    none = build_scorecard(result([]))
    assert badge(none)["color"] == "lightgrey" and badge(none)["message"].endswith("0/0 checks")


@pytest.mark.parametrize(("severity", "color"), [("high", "red"), ("medium", "orange")])
def test_the_badge_colour_follows_the_worst_finding(severity, color):
    card = build_scorecard(result([check("SA002:t", "fail")], [finding("SA002:t", severity)]))
    assert badge(card)["color"] == color


def test_sarif_has_one_result_per_finding_with_a_stable_fingerprint():
    document = sarif(
        result(
            [check("SA002:t", "fail")],
            [finding("SA002:t", "high", "read_file", "b" * 64)],
        ),
        artifact="targets/demo.json",
    )
    assert document["version"] == "2.1.0"
    run = document["runs"][0]
    assert run["tool"]["driver"]["name"] == "falter"
    assert [rule["id"] for rule in run["tool"]["driver"]["rules"]] == ["SA002"]
    [item] = run["results"]
    assert item["ruleId"] == "SA002" and item["level"] == "error"
    assert item["partialFingerprints"] == {"falterFingerprint/v1": "b" * 64}
    location = item["locations"][0]
    assert location["physicalLocation"]["artifactLocation"]["uri"] == "targets/demo.json"
    assert location["logicalLocations"] == [{"name": "read_file", "kind": "function"}]
    assert item["properties"] == {"class": "policy"}


def test_sarif_levels_follow_severity_and_a_clean_run_has_no_results():
    levels = [
        sarif(result([], [finding("SC002:t:valid", severity)]))["runs"][0]["results"][0]["level"]
        for severity in ("high", "medium", "low")
    ]
    assert levels == ["error", "warning", "note"]
    assert sarif(result([]))["runs"][0]["results"] == []


@pytest.mark.parametrize("findings", [[], [finding("SA002:t", "high")]])
def test_sarif_keeps_coverage_and_incomplete_checks_next_to_findings(findings):
    document = result(
        [check("SA002:t", "fail"), check("B005:u", "inconclusive")],
        findings,
        coverage=_coverage(4, 3, 2),
        unconfirmed=[check("B005:v", "fail")],
    )
    run = sarif(document)["runs"][0]
    card = build_scorecard(document)
    assert run["properties"]["checks"] == card["checks"]
    assert run["properties"]["coverage"] == card["coverage"]
    assert run["properties"]["unconfirmed"] == 1
    assert run["properties"]["statement"] == card["statement"]
    assert len(run["results"]) == len(findings)


def make_bundle(tmp_path: Path, document: object) -> Path:
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    payload = (json.dumps(document) + "\n").encode()
    (bundle / "result.json").write_bytes(payload)
    (bundle / "replay.json").write_text("{}")
    manifest = {
        "schema_version": "1",
        "sha256": {"result.json": digest(payload), "replay.json": digest(b"{}")},
    }
    (bundle / "manifest.json").write_text(json.dumps(manifest))
    return bundle


def test_the_command_writes_all_three_documents_from_a_verified_bundle(tmp_path):
    bundle = make_bundle(tmp_path, result([check("SA002:t", "fail")], [finding("SA002:t", "high")]))
    outcome = CliRunner().invoke(
        app,
        [
            "scorecard",
            str(bundle),
            "--output",
            str(tmp_path / "card.json"),
            "--badge",
            str(tmp_path / "badge.json"),
            "--sarif",
            str(tmp_path / "out.sarif"),
            "--sarif-artifact",
            "demo.json",
        ],
    )
    assert outcome.exit_code == 0, outcome.output
    assert json.loads((tmp_path / "card.json").read_text())["findings"]["total"] == 1
    assert json.loads((tmp_path / "badge.json").read_text())["color"] == "red"
    uri = json.loads((tmp_path / "out.sarif").read_text())["runs"][0]["results"][0]
    assert uri["locations"][0]["physicalLocation"]["artifactLocation"]["uri"] == "demo.json"


def test_the_command_refuses_to_overwrite_and_to_read_a_modified_bundle(tmp_path):
    bundle = make_bundle(tmp_path, result([check("B005:t")]))
    existing = tmp_path / "card.json"
    existing.write_text("keep")
    runner = CliRunner()
    assert runner.invoke(app, ["scorecard", str(bundle), "--output", str(existing)]).exit_code == 2
    assert existing.read_text() == "keep"
    with (bundle / "result.json").open("a") as stored:
        stored.write(" ")
    fresh = tmp_path / "other.json"
    assert runner.invoke(app, ["scorecard", str(bundle), "--output", str(fresh)]).exit_code == 2
    assert not fresh.exists()


def test_invalid_summary_destinations_leave_no_partial_exports(tmp_path):
    bundle = make_bundle(tmp_path, result([check("B005:t")]))
    card = tmp_path / "card.json"
    existing = tmp_path / "existing.json"
    existing.write_text("keep")
    alias = tmp_path / "alias"
    alias.symlink_to(tmp_path, target_is_directory=True)
    for badge_path in (alias / card.name, tmp_path / "missing" / "badge.json", existing):
        outcome = CliRunner().invoke(
            app, ["scorecard", str(bundle), "--output", str(card), "--badge", str(badge_path)]
        )
        assert outcome.exit_code == 2, outcome.output
        assert not card.exists()
        assert existing.read_text() == "keep"


@pytest.mark.parametrize(
    "document",
    [
        [],
        result([], [None]),
        result({}),
        result([check("B005:t", "invalid")]),
        result([], schema_version="2"),
        result([], unconfirmed={}),
        result([], coverage={}),
    ],
)
def test_invalid_result_shape_is_reported_as_a_scorecard_error(tmp_path, document):
    bundle = make_bundle(tmp_path, document)
    card = tmp_path / "card.json"
    badge_path = tmp_path / "badge.json"
    sarif_path = tmp_path / "out.sarif"
    outcome = CliRunner().invoke(
        app,
        [
            "scorecard",
            str(bundle),
            "--output",
            str(card),
            "--badge",
            str(badge_path),
            "--sarif",
            str(sarif_path),
        ],
    )
    assert outcome.exit_code == 2, outcome.output
    assert "Scorecard error:" in outcome.output
    assert not any(path.exists() for path in (card, badge_path, sarif_path))
