"""Export versioned schemas describing local Falter artifacts."""

import json
import os
from pathlib import Path
from typing import Any, cast

from falter.corpus import CorpusManifest
from falter.models import CheckResult, Profile, TargetConfig


def _embedded(model_schema: dict[str, Any], name: str) -> dict[str, Any]:
    def rewrite(value: Any) -> Any:
        if isinstance(value, dict):
            return {
                key: (
                    f"#/$defs/{name}/" + item[len("#/") :]
                    if key == "$ref" and isinstance(item, str) and item.startswith("#/$defs/")
                    else rewrite(item)
                )
                for key, item in value.items()
            }
        if isinstance(value, list):
            return [rewrite(item) for item in value]
        return value

    return cast(dict[str, Any], rewrite(model_schema))


def result_schema() -> dict[str, Any]:
    """Describe a stored run result and the fields consumed by summary exports."""
    check_array = {"type": "array", "items": {"$ref": "#/$defs/CheckResult"}}
    string_array = {"type": "array", "items": {"type": "string"}}
    coverage_counts = ("tools_total", "tools_probed", "tools_succeeded")
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "Falter run result v1",
        "type": "object",
        "$defs": {"CheckResult": _embedded(CheckResult.model_json_schema(), "CheckResult")},
        "required": ["schema_version", "scope", "checks", "exit_code"],
        "properties": {
            "schema_version": {"const": "1"},
            "scope": {"enum": ["inspection", "profile_execution", "auto_execution"]},
            "checks": check_array,
            "exit_code": {"enum": [0, 1, 2]},
            "target_identity": {"type": "string"},
            "negotiated_revisions": string_array,
            "check_scope": string_array,
            "unconfirmed": check_array,
            "coverage": {
                "type": ["object", "null"],
                "required": list(coverage_counts),
                "properties": {key: {"type": "integer", "minimum": 0} for key in coverage_counts},
            },
            "findings": {
                "type": "array",
                "items": {
                    "type": "object",
                    "required": ["check_id"],
                    "properties": {
                        "check_id": {"type": "string", "minLength": 1},
                        "severity": {"type": "string"},
                        "tool": {"type": ["string", "null"]},
                        "fingerprint": {"type": ["string", "null"]},
                        "remediation": {"type": "string"},
                    },
                },
            },
        },
    }


def export_schemas(outputdir: Path) -> None:
    """Write JSON Schema documents to a new private directory."""
    schema_version = {"const": "1"}
    schemas: dict[str, dict[str, Any]] = {
        "target-v1.schema.json": TargetConfig.model_json_schema(),
        "profile-v1.schema.json": Profile.model_json_schema(),
        "corpus-v1.schema.json": CorpusManifest.model_json_schema(),
        "result-v1.schema.json": result_schema(),
        "replay-v1.schema.json": {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "title": "Falter replay v1",
            "type": "object",
            "$defs": {
                "Target": _embedded(TargetConfig.model_json_schema(), "Target"),
                "Profile": _embedded(Profile.model_json_schema(), "Profile"),
            },
            "required": [
                "schema_version",
                "falter_version",
                "controller_identity",
                "target",
                "profile",
                "command_hashes",
            ],
            "properties": {
                "schema_version": schema_version,
                "falter_version": {"type": "string"},
                "controller_identity": {
                    "type": "object",
                    "required": ["source_sha256", "dependencies"],
                    "properties": {
                        "source_sha256": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
                        "dependencies": {
                            "type": "object",
                            "additionalProperties": {"type": "string"},
                        },
                    },
                },
                "target": {"$ref": "#/$defs/Target"},
                "profile": {"anyOf": [{"$ref": "#/$defs/Profile"}, {"type": "null"}]},
                "command_hashes": {"type": "object", "additionalProperties": {"type": "string"}},
            },
        },
    }
    outputdir.mkdir(mode=0o700, parents=True, exist_ok=False)
    for name, value in schemas.items():
        fd = os.open(outputdir / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as destination:
            json.dump(value, destination, indent=2)
            destination.write("\n")
