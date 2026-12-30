"""A run too large for its bundle keeps its verdicts and says what was shortened."""

import json
import random
import sys
import time
from dataclasses import asdict

import pytest

from falter import artifacts
from falter.artifacts import load_documents, write_bundle
from falter.auto_checks import ToolTrace, credential_checks
from falter.models import TargetConfig
from falter.reevaluate import _tool_trace
from falter.repro import reproduce
from falter.shortening import is_larger, shorten, shortened_trace


def make_target(**changes):
    return TargetConfig.model_validate(
        {
            "schema_version": "1",
            "id": "t",
            "command": [sys.executable],
            "maintainer_owned": True,
            "protocol_revision": "auto",
            "transport": "stdio",
            "execution": "native",
            "identity": "t@1",
            **changes,
        }
    )


def any_json(chance, depth):
    pick = chance.random()
    if depth and pick < 0.3:
        return [any_json(chance, depth - 1) for _ in range(chance.randint(0, 6))]
    if depth and pick < 0.6:
        names = (chance.choice(["a", "\u00e9", "k" * 90, "type"]) + str(n) for n in range(6))
        return {name: any_json(chance, depth - 1) for name in names}
    return chance.choice([None, True, 7, 10**80, 1.5, "", "x" * 300, "\x01\u00e9" * 60, "ok"])


def test_a_value_is_kept_whole_or_brought_near_its_limit():
    chance = random.Random(4)
    for _ in range(3000):
        value = any_json(chance, 4)
        size = len(json.dumps(value))
        for limit in (64, 512, 4096):
            kept = shorten(value, limit)
            assert kept is value or len(json.dumps(kept, ensure_ascii=False)) < limit * 4 + 400
            assert type(kept) is type(value) or kept == "[cut]"
            assert (kept is value) == (not is_larger(value, limit))
        assert not is_larger(value, size)


def test_what_is_shortened_says_so_and_small_entries_come_first():
    answer = {"content": [{"type": "text", "text": "y" * 9000}] * 9, "isError": True, "n": 3}
    kept = shorten(answer, 512)
    assert kept["isError"] is True and kept["n"] == 3
    assert list(kept) == list(answer)
    assert kept["content"][0]["type"] == "text"
    assert kept["content"][0]["text"].endswith("y [cut]")
    assert len(answer["content"]) == 9 and len(answer["content"][0]["text"]) == 9000


def test_a_shortened_list_does_not_end_in_part_of_a_record():
    # Where the cut falls depends on how long the names are.
    for extra in range(24):
        names = [f"KEY_{n:02d}" + "X" * extra for n in range(30)]
        leaks = [{"source": f"synthetic:{name}", "channel": "stdout"} for name in names]
        tool = ToolTrace("t", {}, credentials=dict.fromkeys(names, "v"), startup_leaks=leaks)
        [short] = shortened_trace({"tools": [asdict(tool)]}, 1024, True)["tools"]
        assert 1 < len(short["startup_leaks"]) < 30
        # Judging the record again reads every field of every leak.
        assert credential_checks(_tool_trace(short))[0].outcome == "fail"


def test_a_value_nested_too_deeply_is_shortened_without_an_error():
    value = "x"
    for _ in range(300):
        value = [value]
    assert len(json.dumps(shorten(value, 512))) < 200


def test_keys_json_turns_into_text_are_counted_as_text():
    value = {1: "x" * 900, None: 2}
    assert is_larger(value, 800) and not is_larger(value, 1000)
    assert shorten(value, 500)[None] == 2 and shorten(value, 500)[1].endswith("[cut]")


def test_measuring_a_value_that_repeats_a_large_one_takes_no_time():
    large = ["x"] * 50_000
    started = time.process_time()
    assert is_larger([large] * 50_000, 1_000_000)
    assert time.process_time() - started < 1


def big_run(size, arguments=None, **definition):
    """What an automatic scan of one tool that accepted invalid input records."""
    reply = {"content": [{"type": "text", "text": "y" * size}], "isError": False}
    probe = {
        "kind": "wrong-type",
        "reason": "r",
        "arguments": arguments or {"a": 1},
        "validation": "established",
        "response": reply,
    }
    check = {
        "check_id": "SC003:t:wrong-type",
        "outcome": "fail",
        "required": True,
        "message": "Invalid input was accepted",
        "rule_basis": "protocol_requirement",
        "evidence": {"tool": "t", "arguments": probe["arguments"], "response": reply},
    }
    result = {
        "schema_version": "1",
        "scope": "auto_execution",
        "exit_code": 1,
        "checks": [check],
        "unconfirmed": [],
        "findings": [
            {
                "check_id": check["check_id"],
                "tool": "t",
                "fingerprint": "f" * 64,
                "expected": "rejection",
                "observed": reply,
                "reproduction": "falter repro",
            }
        ],
        "evidence": [{"stderr": "e" * size, "messages": ["m" * size], "responses": []}],
    }
    tool = {"name": "t", "tool": {"name": "t", **definition}, "note": None, "probes": [probe]}
    trace = {"schema_version": "1", "tier": "auto", "canary": None, "cases": []}
    return result, {**trace, "tools": [tool], "reruns": {"t": [tool, tool]}}


def test_a_run_too_large_even_without_raw_traffic_keeps_its_verdicts(tmp_path, monkeypatch):
    monkeypatch.setattr(artifacts, "MAX_BUNDLE_BYTES", 60_000)
    result, trace = big_run(50_000)
    returned = write_bundle(tmp_path / "bundle", make_target(), None, result, {}, trace)
    stored = load_documents(tmp_path / "bundle")
    assert stored["result.json"] == returned
    [check] = returned["checks"]
    assert (returned["exit_code"], check["outcome"]) == (1, "fail")
    assert check["evidence"]["response"]["content"][0]["text"].endswith("y [cut]")
    assert returned["shortened_over_bytes"] == stored["trace.json"]["shortened_over_bytes"] == 4096
    # The calls were small, so they are whole and the finding can still be run again.
    assert returned["findings"][0]["reproduction"] == "falter repro"
    assert "not_repeatable" not in stored["trace.json"]["tools"][0]
    # Nothing the caller holds was changed.
    assert (result, trace) == big_run(50_000)


def many_fields(count):
    fields = {f"field_{n}": {"type": "string"} for n in range(count)}
    return {"type": "object", "properties": {**fields, "total": {"type": "integer"}}}


@pytest.mark.parametrize(
    ("arguments", "definition"),
    [
        ({"a": "z" * 50_000}, {}),
        # Judged by what is left of its schema, a server that is still wrong would look fixed.
        (None, {"outputSchema": many_fields(1500)}),
    ],
)
def test_a_finding_that_cannot_be_repeated_as_it_was_is_not_run_again(
    tmp_path, monkeypatch, arguments, definition
):
    monkeypatch.setattr(artifacts, "MAX_BUNDLE_BYTES", 60_000)
    result, trace = big_run(10, arguments, **definition)
    returned = write_bundle(tmp_path / "bundle", make_target(), None, result, {}, trace)
    assert returned["findings"][0]["reproduction"] is None
    with pytest.raises(ValueError, match="too large to store whole"):
        import asyncio

        asyncio.run(reproduce(tmp_path / "bundle", "f" * 16))


def test_replies_are_shortened_before_the_definition_a_finding_is_judged_by(tmp_path, monkeypatch):
    monkeypatch.setattr(artifacts, "MAX_BUNDLE_BYTES", 120_000)
    result, trace = big_run(50_000, outputSchema=many_fields(300))
    returned = write_bundle(tmp_path / "bundle", make_target(), None, result, {}, trace)
    [tool] = load_documents(tmp_path / "bundle")["trace.json"]["tools"]
    assert returned["shortened_over_bytes"] < len(json.dumps(tool["tool"]))
    assert tool["tool"] == trace["tools"][0]["tool"] and "not_repeatable" not in tool
    assert returned["findings"][0]["reproduction"] == "falter repro"


def test_a_run_that_fits_is_stored_as_it_is(tmp_path):
    result, trace = big_run(5000)
    returned = write_bundle(tmp_path / "bundle", make_target(), None, result, {}, trace)
    assert returned == result and load_documents(tmp_path / "bundle")["trace.json"] == trace


def test_a_secret_is_hidden_before_anything_is_cut(tmp_path, monkeypatch):
    secret = "S3cret-" + "v" * 40
    monkeypatch.setenv("FALTER_TEST_SECRET", secret)
    monkeypatch.setattr(artifacts, "MAX_BUNDLE_BYTES", 60_000)
    result, trace = big_run(10)
    # Wherever a text is cut, it is cut inside a copy of the secret.
    trace["tools"][0]["probes"][0]["response"]["content"][0]["text"] = secret * 3000
    target = make_target(env={"KEY": "FALTER_TEST_SECRET"})
    returned = write_bundle(tmp_path / "bundle", target, None, result, {}, trace)
    assert "shortened_over_bytes" in returned
    for path in (tmp_path / "bundle").iterdir():
        assert secret[:8] not in path.read_text()
