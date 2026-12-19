"""Explicit schema resources resolve offline without weakening missing references."""

import pytest
from pydantic import ValidationError

from falter.models import Outcome, TargetConfig
from falter.schema import DIALECT, inspect_schema, validate_instance

URI = "https://schemas.example.invalid/value"
SCHEMA = {"$ref": URI + "#/$defs/value"}
RESOURCES = {URI: {"$id": URI, "$defs": {"value": {"type": "integer"}}}}


@pytest.mark.parametrize("value,outcome", [(3, Outcome.PASS), ("3", Outcome.FAIL)])
def test_supplied_reference_is_checked_for_real(value, outcome):
    result = validate_instance(SCHEMA, value, resources=RESOURCES, timeout_seconds=5)
    assert result.outcome == outcome, result.message
    assert result.evidence["phase"] == "instance"


def test_inspection_and_chained_reference_resources():
    resources = {**RESOURCES, "urn:example:alias": {"$ref": URI + "#/$defs/value"}}
    result = inspect_schema({"$ref": "urn:example:alias"}, resources=resources, timeout_seconds=5)
    assert result.outcome == Outcome.PASS, result.message


def test_unregistered_reference_still_cannot_resolve():
    result = inspect_schema({"$ref": URI + "/missing"}, resources=RESOURCES, timeout_seconds=5)
    assert result.outcome == Outcome.UNSUPPORTED


def test_boolean_resource_is_a_real_constraint():
    result = validate_instance({"$ref": URI}, {}, resources={URI: False}, timeout_seconds=5)
    assert result.outcome == Outcome.FAIL, result.message
    assert result.evidence["phase"] == "instance"


@pytest.mark.parametrize("resource", [{"type": "bogus"}, {"$schema": "urn:unsupported:dialect"}])
def test_bad_operator_resources_do_not_become_server_findings(resource):
    result = inspect_schema({"$ref": URI}, resources={URI: resource}, timeout_seconds=5)
    assert result.outcome in {Outcome.INCONCLUSIVE, Outcome.UNSUPPORTED}
    assert result.evidence["phase"] == "schema"


def test_reference_resources_share_the_schema_byte_budget():
    result = inspect_schema({}, resources={URI: {"description": "x" * 1000}}, max_bytes=512)
    assert result.outcome == Outcome.INCONCLUSIVE
    assert "budget" in result.message


@pytest.mark.parametrize(
    "schema",
    [
        {"$id": URI},
        {"$defs": {"collision": {"$id": URI, "type": "string"}}},
    ],
)
def test_ambiguous_resource_id_cannot_replace_a_supplied_contract(schema):
    result = inspect_schema(schema, resources=RESOURCES, timeout_seconds=5)
    assert result.outcome == Outcome.INCONCLUSIVE, result.message


def test_nested_resource_reference_and_anchor():
    resources = {
        URI: {
            "$id": URI,
            "$defs": {
                "nested": {
                    "$id": "nested",
                    "$anchor": "number",
                    "type": "integer",
                }
            },
        }
    }
    result = validate_instance(
        {"$ref": URI + "/nested#number"}, 4, resources=resources, timeout_seconds=5
    )
    # URL resolution replaces the final segment, rather than appending to it.
    assert result.outcome == Outcome.UNSUPPORTED
    result = validate_instance(
        {"$ref": "https://schemas.example.invalid/nested#number"},
        4,
        resources=resources,
        timeout_seconds=5,
    )
    assert result.outcome == Outcome.PASS, result.message


@pytest.mark.parametrize(
    "identifier",
    ["relative", "file:///tmp/schema", URI + "#anchor", "urn:", "https://u:p@example.test/schema"],
)
def test_configuration_requires_unambiguous_resource_identifiers(identifier):
    with pytest.raises(ValidationError):
        TargetConfig.model_validate(
            {
                "schema_version": "1",
                "id": "t",
                "identity": "t",
                "maintainer_owned": True,
                "transport": "stdio",
                "execution": "native",
                "command": ["/bin/true"],
                "protocol_revision": "2025-11-25",
                "schema_resources": {identifier: {}},
            }
        )


def test_explicit_dialect_in_supplied_resource_is_supported():
    result = inspect_schema({"$ref": URI}, resources={URI: {"$schema": DIALECT}}, timeout_seconds=5)
    assert result.outcome == Outcome.PASS, result.message


def test_registry_never_fetches_even_a_reachable_reference():
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    requests = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            requests.append(self.path)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"type":"integer"}')

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        uri = f"http://127.0.0.1:{server.server_port}/schema"
        schema = {"$ref": uri}
        missing = inspect_schema(schema, timeout_seconds=5)
        present = inspect_schema(schema, resources={uri: {"type": "integer"}}, timeout_seconds=5)
        assert missing.outcome == Outcome.UNSUPPORTED
        assert present.outcome == Outcome.PASS
        assert requests == []
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def test_resource_budget_is_aggregate_not_just_per_document():
    resources = {URI + str(index): {"description": "x" * 300} for index in range(2)}
    result = inspect_schema({}, resources=resources, max_bytes=512)
    assert result.outcome == Outcome.INCONCLUSIVE
    assert "Combined" in result.message


def test_supplied_resource_depth_and_count_are_bounded():
    result = inspect_schema({}, resources={URI: {"properties": {"x": {}}}}, max_depth=2)
    assert result.outcome == Outcome.INCONCLUSIVE
    result = inspect_schema({}, resources={URI + str(index): {} for index in range(65)})
    assert result.outcome == Outcome.INCONCLUSIVE


def test_competing_anchors_are_not_resolved_arbitrarily():
    resource = {"$defs": {"a": {"$anchor": "same"}, "b": {"$anchor": "same"}}}
    result = inspect_schema({}, resources={URI: resource}, timeout_seconds=5)
    assert result.outcome == Outcome.INCONCLUSIVE, result.message


@pytest.mark.parametrize("identifier", ["urn:falter:schema", "urn:falter:schema#", URI + "#anchor"])
def test_direct_validation_api_also_rejects_reserved_and_fragment_ids(identifier):
    result = validate_instance({"type": "integer"}, "wrong", resources={identifier: {}})
    assert result.outcome == Outcome.INCONCLUSIVE
