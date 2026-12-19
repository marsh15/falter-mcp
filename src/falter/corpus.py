"""Run an operator-reviewed local corpus sequentially in private output bundles."""

import json
import os
from pathlib import Path, PurePosixPath
from typing import Annotated, Any, Literal

from pydantic import Field, field_validator, model_validator

from falter.artifacts import read_json
from falter.models import Contract, NonEmptyString, Profile, TargetConfig


class CorpusEntry(Contract):
    id: NonEmptyString
    target: NonEmptyString
    profile: str | None = None
    exercise: bool = False

    @field_validator("target", "profile")
    @classmethod
    def relative_path(cls, value: str | None) -> str | None:
        if value is None:
            return None
        parts = value.split("/")
        if (
            not value
            or "\\" in value
            or "\0" in value
            or PurePosixPath(value).is_absolute()
            or any(part in {"", ".", ".."} for part in parts)
            or ":" in parts[0]
        ):
            raise ValueError("corpus paths must be portable relative paths")
        return value

    @model_validator(mode="after")
    def validate_exercise(self) -> "CorpusEntry":
        if self.exercise != (self.profile is not None):
            raise ValueError("a profile and exercise authorization must be supplied together")
        return self


class CorpusManifest(Contract):
    schema_version: Literal["1"]
    id: NonEmptyString
    reviewed: Literal[True]
    entries: Annotated[list[CorpusEntry], Field(min_length=1)]

    @model_validator(mode="after")
    def unique_entries(self) -> "CorpusManifest":
        ids = [entry.id for entry in self.entries]
        if len(ids) != len(set(ids)):
            raise ValueError("corpus entry IDs must be unique")
        return self


def _load_config(root: Path, relative: str, model: type[TargetConfig] | type[Profile]) -> Any:
    path = (root / relative).resolve(strict=True)
    if not path.is_relative_to(root):
        raise ValueError("corpus configuration escapes manifest directory")
    return model.model_validate_json(json.dumps(read_json(path, limit=1024 * 1024)))


async def run_corpus(manifest_path: Path, output: Path) -> dict[str, Any]:
    """Validate every entry before sequential execution; never install or build targets."""
    from falter.runner import run

    manifest = CorpusManifest.model_validate_json(json.dumps(read_json(manifest_path, 1024 * 1024)))
    root = manifest_path.resolve(strict=True).parent
    prepared: list[tuple[CorpusEntry, TargetConfig, Profile | None]] = []
    for entry in manifest.entries:
        target = _load_config(root, entry.target, TargetConfig)
        profile = _load_config(root, entry.profile, Profile) if entry.profile else None
        if profile and profile.target_identity != target.identity:
            raise ValueError(f"target identity mismatch in entry {entry.id}")
        if profile and (
            not profile.scenarios
            or any(
                not s.output_only
                and not s.expected_files
                and not s.expected_json_files
                and s.expected_requests is None
                for s in profile.scenarios
            )
        ):
            raise ValueError(f"missing independent assertions in entry {entry.id}")
        prepared.append((entry, target, profile))
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    entries: list[dict[str, Any]] = []
    for index, (entry, target, profile) in enumerate(prepared):
        relative = f"entry-{index + 1:04d}"
        try:
            result = await run(target, profile, output / relative)
            code = result["exit_code"]
            if type(code) is not int or code not in {0, 1, 2}:
                raise ValueError("invalid run exit status")
            entries.append({"id": entry.id, "exit_code": code, "artifact": relative})
        except Exception as exc:
            entries.append(
                {
                    "id": entry.id,
                    "exit_code": 2,
                    "artifact": None,
                    "error": f"Run failed: {type(exc).__name__}",
                }
            )
    codes = {entry["exit_code"] for entry in entries}
    aggregate = 2 if 2 in codes else 1 if 1 in codes else 0
    summary = {"schema_version": "1", "id": manifest.id, "entries": entries, "exit_code": aggregate}
    fd = os.open(output / "corpus-result.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as destination:
        json.dump(summary, destination, indent=2)
        destination.write("\n")
    return summary
