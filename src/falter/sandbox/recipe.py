"""A recipe says how to build one server and what Falter may expect from it.

Recipe strings end up in a generated Dockerfile and a `docker run` command line, so every
field is validated against a strict pattern. Versions are exact and the base image is
pinned by digest, so the same recipe builds the same thing later.
"""

import re
from pathlib import PurePosixPath
from typing import Annotated, Literal

from pydantic import Field, field_validator, model_validator

from falter.models import Contract, NonEmptyString, _validate_fixture_paths

_ID = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
# No leading dash, so a name can never be read as an option by npm install.
_NPM_NAME = re.compile(r"^(@[a-z0-9~][a-z0-9._~-]*/)?[a-z0-9~][a-z0-9._~-]*$")
_PIP_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_VERSION = re.compile(r"^[0-9][0-9A-Za-z.+_-]*$")
# npm treats `1`, `1.2` and `1.x` as ranges, so an npm version must be full semver.
_NPM_VERSION = re.compile(
    r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(-[0-9A-Za-z.-]+)?(\+[0-9A-Za-z.-]+)?$"
)
_COMMIT = re.compile(r"^[0-9a-f]{40}$")
_IMAGE = re.compile(r"^[a-z0-9][a-z0-9._/-]*(:[A-Za-z0-9._-]+)?@sha256:[0-9a-f]{64}$")
_APT_NAME = re.compile(r"^[a-z0-9][a-z0-9+.-]{0,63}$")
_ENV_NAME = re.compile(r"^[A-Z_][A-Z0-9_]*$")
_MEMORY = re.compile(r"^([1-9][0-9]{0,3})([mg])$")
_URL = re.compile(r"^https://[A-Za-z0-9.-]+(:[0-9]+)?/[A-Za-z0-9._~/-]+$")


class Source(Contract):
    """Exactly one of npm, pip or git, pinned to an exact version or commit."""

    npm: str | None = None
    pip: str | None = None
    git: str | None = None
    version: str | None = None
    commit: str | None = None
    # Exact pins for packages the server depends on, as `name==version`, for a pip source. A
    # release from a past year needs the dependencies of its own time: pip would otherwise take
    # today's, and a library that has since changed its API can stop the old server starting.
    pins: list[str] = Field(default_factory=list, max_length=8)

    @model_validator(mode="after")
    def exactly_one_pinned_source(self) -> "Source":
        chosen = [name for name in ("npm", "pip", "git") if getattr(self, name) is not None]
        if len(chosen) != 1:
            raise ValueError("choose exactly one of npm, pip or git")
        if chosen[0] == "git":
            if self.version is not None or not (self.commit and _COMMIT.fullmatch(self.commit)):
                raise ValueError("a git source needs a full 40-character commit and no version")
            if not (self.git and _URL.fullmatch(self.git)):
                raise ValueError("a git source needs a plain https URL")
            return self
        if self.commit is not None:
            raise ValueError("commit applies to a git source only")
        if self.pins and not self.pip:
            raise ValueError("pins apply to a pip source only")
        for pin in self.pins:
            pinned_name, _, pinned_version = pin.partition("==")
            if not (_PIP_NAME.fullmatch(pinned_name) and _VERSION.fullmatch(pinned_version)):
                raise ValueError("a pin must look like name==1.2.3")
        if not (self.version and _VERSION.fullmatch(self.version)) or (
            self.npm and not _NPM_VERSION.fullmatch(self.version)
        ):
            raise ValueError("an exact version is required; ranges are not allowed")
        name, pattern = (self.npm, _NPM_NAME) if self.npm else (self.pip, _PIP_NAME)
        if not (name and pattern.fullmatch(name)) or len(name) > 214:
            raise ValueError("package name contains unsupported characters")
        return self


class Seed(Contract):
    files: dict[str, str] = Field(default_factory=dict)
    symlinks: dict[str, str] = Field(default_factory=dict)

    _files = field_validator("files")(_validate_fixture_paths)
    _links = field_validator("symlinks")(_validate_fixture_paths)

    @field_validator("symlinks")
    @classmethod
    def link_targets_are_relative(cls, value: dict[str, str]) -> dict[str, str]:
        for target in value.values():
            if not target or "\0" in target or PurePosixPath(target).is_absolute():
                raise ValueError("a symlink target must be a relative path")
        return value


class Resources(Contract):
    memory: str | None = None
    cpus: Annotated[float, Field(gt=0, le=4)] | None = None
    pids: Annotated[int, Field(gt=0, le=4096)] | None = None

    @field_validator("memory")
    @classmethod
    def bounded_memory(cls, value: str | None) -> str | None:
        if value is None:
            return value
        match = _MEMORY.fullmatch(value)
        if not match:
            raise ValueError("memory must look like 512m or 2g")
        megabytes = int(match[1]) * (1024 if match[2] == "g" else 1)
        if not 64 <= megabytes <= 4096:
            raise ValueError("memory must be between 64m and 4g")
        return value


def _work_path(value: str) -> str:
    path = PurePosixPath(value)
    if (
        not path.is_absolute()
        or path.parts[:2] != ("/", "work")
        or ".." in path.parts
        or "\0" in value
        or "\\" in value
    ):
        raise ValueError("path must be absolute and inside /work")
    return value


class ScanSetup(Contract):
    """What Falter may expect from a server and how to seed it, for native runs and recipes."""

    schema_version: Literal["1"]
    fs_root: str | None = None
    seed: Seed = Field(default_factory=Seed)
    # Values the planner may use for parameters it cannot guess, keyed by parameter class.
    seed_hints: dict[str, str | int | bool] = Field(default_factory=dict)
    # Accepted and recorded, but no check reads it yet. Removing it would refuse stored setups.
    state_paths: list[str] = Field(default_factory=list)
    fake_credentials: dict[str, str] = Field(default_factory=dict)
    local_access_documented: bool = False

    @field_validator("fs_root")
    @classmethod
    def root_in_work(cls, value: str | None) -> str | None:
        if value is not None and len(PurePosixPath(_work_path(value)).parts) < 3:
            raise ValueError("fs_root must be a directory inside /work, not /work itself")
        return value

    @field_validator("state_paths")
    @classmethod
    def state_in_work(cls, value: list[str]) -> list[str]:
        return [_work_path(item) for item in value]

    @field_validator("fake_credentials")
    @classmethod
    def credential_names(cls, value: dict[str, str]) -> dict[str, str]:
        if any(not _ENV_NAME.fullmatch(name) for name in value):
            raise ValueError("credential names must be upper-case environment variable names")
        if any(item != "${sentinel}" for item in value.values()):
            raise ValueError(
                "a fake credential must be the placeholder ${sentinel}; Falter makes the value"
            )
        return value


class Recipe(ScanSetup):
    id: NonEmptyString
    source: Source
    base_image: str
    # Debian packages the server needs at run time, such as git. Their versions are whatever
    # the base image's distribution serves on the day of the build, so unlike the pinned source
    # they are not reproducible; keep the list to what the server cannot work without.
    apt: list[str] = Field(default_factory=list, max_length=8)
    command: list[NonEmptyString] = Field(min_length=1)
    resources: Resources = Field(default_factory=Resources)
    era: Literal["auto", "2025-11-25", "2026-07-28"] = "auto"

    @field_validator("id")
    @classmethod
    def safe_id(cls, value: str) -> str:
        if not _ID.fullmatch(value):
            raise ValueError("id must be lowercase letters, digits, dot, dash or underscore")
        return value

    @field_validator("base_image")
    @classmethod
    def pinned_image(cls, value: str) -> str:
        if not _IMAGE.fullmatch(value):
            raise ValueError("base image must be pinned by digest (name@sha256:...)")
        return value

    @field_validator("apt")
    @classmethod
    def plain_package_names(cls, value: list[str]) -> list[str]:
        if any(not _APT_NAME.fullmatch(name) for name in value):
            raise ValueError("apt package names must be plain lower-case Debian package names")
        if len(set(value)) != len(value):
            raise ValueError("apt package names must not repeat")
        return value

    @field_validator("command")
    @classmethod
    def plain_argv(cls, value: list[str]) -> list[str]:
        if any("\0" in item for item in value):
            raise ValueError("command arguments cannot contain NUL")
        return value
