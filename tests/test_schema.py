import multiprocessing
from contextlib import contextmanager

import pytest

from falter.models import Outcome
from falter.schema import DIALECT, inspect_schema, validate_instance
from falter.worker import disposable_worker


@pytest.mark.parametrize(
    "schema",
    [
        {"type": "object"},
        {"$schema": DIALECT, "type": "string"},
        {
            "$defs": {"node": {"type": "object", "properties": {"next": {"$ref": "#/$defs/node"}}}},
            "$ref": "#/$defs/node",
        },
        {
            "$id": "https://example.test/root",
            "$defs": {
                "nested": {
                    "$id": "nested",
                    "$defs": {"value": {"type": "string"}},
                    "$ref": "#/$defs/value",
                }
            },
        },
    ],
)
def test_valid_schema(schema):
    result = inspect_schema(schema, timeout_seconds=5)
    assert result.outcome == Outcome.PASS, result.message
    assert result.rule_basis == "protocol_requirement"


def test_invalid_schema():
    assert inspect_schema({"type": "bogus"}, timeout_seconds=5).outcome == Outcome.FAIL


@pytest.mark.parametrize(
    "schema",
    [
        {"$schema": "urn:example:unknown-dialect"},
        {"$schema": "https://json-schema.org/draft/2099-01/schema"},
        {"$ref": "https://example.com/schema"},
        {"$ref": "#/$defs/missing"},
        {"$defs": {"nested": {"$id": "nested", "$ref": "#/$defs/missing"}}},
    ],
)
def test_unsupported_dialect_and_references(schema):
    assert inspect_schema(schema, timeout_seconds=5).outcome == Outcome.UNSUPPORTED


def test_budgets_are_inconclusive():
    assert inspect_schema({"title": "long"}, max_bytes=2).outcome == Outcome.INCONCLUSIVE
    assert (
        inspect_schema({"properties": {"x": {"type": "string"}}}, max_depth=2).outcome
        == Outcome.INCONCLUSIVE
    )


def test_timeout_cleans_up_worker():
    before = {child.pid for child in multiprocessing.active_children()}
    assert inspect_schema({"type": "object"}, timeout_seconds=1e-6).outcome == Outcome.INCONCLUSIVE
    assert {child.pid for child in multiprocessing.active_children()} == before


@pytest.mark.parametrize(
    ("schema", "instance", "outcome"),
    [
        ({"type": "integer"}, 4, Outcome.PASS),
        ({"type": "integer"}, "4", Outcome.FAIL),
        ({"type": "object", "required": ["name"]}, {}, Outcome.FAIL),
        ({"type": "number", "minimum": 3, "maximum": 5}, 6, Outcome.FAIL),
        ({"allOf": [{"type": "integer"}, {"minimum": 1}]}, 0, Outcome.FAIL),
        ({"$defs": {"number": {"type": "number"}}, "$ref": "#/$defs/number"}, 3, Outcome.PASS),
        ({"$defs": {"number": {"type": "number"}}, "$ref": "#/$defs/number"}, "x", Outcome.FAIL),
    ],
)
def test_instance_validation(schema, instance, outcome):
    from falter.schema import validate_instance

    result = validate_instance(schema, instance, timeout_seconds=5)
    assert result.outcome == outcome, result.message
    assert result.evidence["phase"] == "instance"
    assert result.evidence["expected"] == schema
    assert len(result.evidence["observed"]) <= 2000


def test_instance_validation_checks_schema_and_references_first():
    from falter.schema import validate_instance

    invalid = validate_instance({"type": "bogus"}, 3, timeout_seconds=5)
    assert invalid.outcome == Outcome.FAIL
    assert invalid.evidence["phase"] == "schema"
    unsupported = validate_instance(
        {"$ref": "https://example.invalid/schema"}, 3, timeout_seconds=5
    )
    assert unsupported.outcome == Outcome.UNSUPPORTED
    assert unsupported.evidence["phase"] == "schema"


def test_instance_limits_and_worker_cleanup():
    from falter.schema import validate_instance

    assert validate_instance({}, "long", max_instance_bytes=2).outcome == Outcome.INCONCLUSIVE
    nested = []
    for _ in range(65):
        nested = [nested]
    assert validate_instance({}, nested).outcome == Outcome.INCONCLUSIVE
    before = {child.pid for child in multiprocessing.active_children()}
    schema = {"type": "string", "pattern": "^(a+)+$"}
    assert (
        validate_instance(schema, "a" * 10000 + "!", timeout_seconds=0.1).outcome
        == Outcome.INCONCLUSIVE
    )
    assert {child.pid for child in multiprocessing.active_children()} == before


def test_late_worker_result_is_not_accepted(monkeypatch):
    import falter.schema as schema_module

    times = iter([100.0, 102.0])
    monkeypatch.setattr(schema_module, "monotonic", lambda: next(times))
    result = schema_module.validate_instance({"type": "integer"}, 1, timeout_seconds=1)
    assert result.outcome == Outcome.INCONCLUSIVE
    assert "deadline" in result.message


DRAFT7 = "http://json-schema.org/draft-07/schema#"
DRAFT4 = "http://json-schema.org/draft-04/schema#"


@pytest.mark.parametrize(
    "dialect",
    [
        DRAFT7,
        "http://json-schema.org/draft-07/schema",
        "http://json-schema.org/draft-06/schema#",
        DRAFT4,
        "https://json-schema.org/draft/2019-09/schema",
        "https://json-schema.org/draft/2020-12/schema",
    ],
)
def test_every_supported_dialect_can_be_inspected_and_validated(dialect):
    schema = {"$schema": dialect, "type": "object", "properties": {"n": {"type": "integer"}}}
    assert inspect_schema(schema, timeout_seconds=5).outcome == Outcome.PASS
    assert validate_instance(schema, {"n": 1}, timeout_seconds=5).outcome == Outcome.PASS
    failed = validate_instance(schema, {"n": "x"}, timeout_seconds=5)
    assert failed.outcome == Outcome.FAIL and failed.evidence["phase"] == "instance"


def test_a_schema_is_judged_by_the_rules_of_the_dialect_it_declares():
    # In draft-04 exclusiveMinimum is a boolean modifier of minimum; in 2020-12 it is a number.
    draft4 = {"$schema": DRAFT4, "minimum": 5, "exclusiveMinimum": True}
    assert validate_instance(draft4, 5, timeout_seconds=5).outcome == Outcome.FAIL
    assert validate_instance(draft4, 6, timeout_seconds=5).outcome == Outcome.PASS
    modern = {"minimum": 5, "exclusiveMinimum": True}
    assert inspect_schema(modern, timeout_seconds=5).outcome == Outcome.FAIL  # invalid in 2020-12


def test_draft07_references_resolve_through_definitions():
    schema = {
        "$schema": DRAFT7,
        "type": "object",
        "properties": {"item": {"$ref": "#/definitions/item"}},
        "required": ["item"],
        "definitions": {"item": {"type": "string", "minLength": 2}},
    }
    assert validate_instance(schema, {"item": "ab"}, timeout_seconds=5).outcome == Outcome.PASS
    assert validate_instance(schema, {"item": "a"}, timeout_seconds=5).outcome == Outcome.FAIL
    broken = {**schema, "properties": {"item": {"$ref": "#/definitions/missing"}}}
    assert inspect_schema(broken, timeout_seconds=5).outcome == Outcome.UNSUPPORTED


def test_unknown_dialects_are_still_unsupported_and_never_guessed():
    for dialect in ("urn:example:other", "http://json-schema.org/draft-03/schema#"):
        result = inspect_schema({"$schema": dialect}, timeout_seconds=5)
        assert result.outcome == Outcome.UNSUPPORTED


def test_a_supplied_resource_must_use_the_same_dialect_as_the_schema():
    uri = "https://example.com/item"
    schema = {"$schema": DRAFT7, "$ref": uri}
    same = {"$schema": DRAFT7, "type": "string"}
    other = {"$schema": "https://json-schema.org/draft/2020-12/schema", "type": "string"}
    assert inspect_schema(schema, resources={uri: same}, timeout_seconds=5).outcome == Outcome.PASS
    mixed = inspect_schema(schema, resources={uri: other}, timeout_seconds=5)
    assert mixed.outcome == Outcome.UNSUPPORTED


def test_a_slow_start_is_not_charged_to_the_schema(monkeypatch):
    """On a loaded host, starting Python can take longer than the whole validation limit."""
    import falter.schema as schema_module

    clock = [100.0]

    @contextmanager
    def slow_to_start(target, args):
        with disposable_worker(target, args) as receiver:
            clock[0] += 10
            yield receiver

    monkeypatch.setattr(schema_module, "monotonic", lambda: clock[0])
    monkeypatch.setattr(schema_module, "disposable_worker", slow_to_start)
    assert schema_module.inspect_schema({}, timeout_seconds=5).outcome == Outcome.PASS


def test_a_worker_that_never_starts_is_inconclusive_and_stopped(monkeypatch):
    monkeypatch.setattr("falter.worker.STARTUP_SECONDS", 0)
    before = {child.pid for child in multiprocessing.active_children()}
    result = inspect_schema({"type": "object"}, timeout_seconds=5)
    assert result.outcome == Outcome.INCONCLUSIVE and "did not start" in result.message
    assert {child.pid for child in multiprocessing.active_children()} == before
