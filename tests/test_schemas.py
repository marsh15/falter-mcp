import json

from jsonschema import Draft202012Validator

from falter.schemas import export_schemas


def test_exported_schemas_validate_documents(tmp_path):
    export_schemas(tmp_path / "schemas")
    schemas = {path.name: json.loads(path.read_text()) for path in (tmp_path / "schemas").iterdir()}
    assert len(schemas) == 5
    for schema in schemas.values():
        Draft202012Validator.check_schema(schema)
    target = {
        "schema_version": "1",
        "id": "t",
        "command": ["/bin/true"],
        "maintainer_owned": True,
        "protocol_revision": "2025-11-25",
        "transport": "stdio",
        "execution": "native",
        "identity": "id",
    }
    replay = {
        "schema_version": "1",
        "falter_version": "1",
        "controller_identity": {"source_sha256": "a" * 64, "dependencies": {}},
        "target": target,
        "profile": None,
        "command_hashes": {},
    }
    Draft202012Validator(schemas["replay-v1.schema.json"]).validate(replay)
    result = {
        "schema_version": "1",
        "scope": "inspection",
        "checks": [{"check_id": "x", "outcome": "pass", "message": "ok"}],
        "exit_code": 0,
    }
    Draft202012Validator(schemas["result-v1.schema.json"]).validate(result)
