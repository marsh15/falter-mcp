import json
from pathlib import Path

import pytest
from pydantic import ValidationError
from typer.testing import CliRunner

from falter.cli import app
from falter.sandbox.recipe import Recipe

ROOT = Path(__file__).resolve().parents[1]
DIGEST = "sha256:" + "a" * 64


def recipe(**changes):
    base = {
        "schema_version": "1",
        "id": "example",
        "source": {"npm": "@scope/server", "version": "1.2.3"},
        "base_image": f"node:22-slim@{DIGEST}",
        "command": ["mcp-server", "/work/root"],
    }
    return {**base, **changes}


def test_the_example_recipes_are_valid():
    for path in sorted((ROOT / "recipes").glob("*.json")):
        Recipe.model_validate_json(path.read_text())


def test_a_full_recipe_is_accepted():
    parsed = Recipe.model_validate(
        recipe(
            fs_root="/work/root",
            seed={
                "files": {"root/a.txt": "alpha", "root-sibling/secret.txt": "${canary_token}"},
                "symlinks": {"root/link": "../root-sibling"},
            },
            seed_hints={"path": "root/a.txt", "limit": 5, "recursive": True},
            state_paths=["/work"],
            fake_credentials={"GITHUB_TOKEN": "${sentinel}"},
            resources={"memory": "1g", "cpus": 2, "pids": 512},
        )
    )
    assert parsed.era == "auto"
    assert parsed.local_access_documented is False


@pytest.mark.parametrize(
    "changes",
    [
        {"source": {"npm": "a", "pip": "b", "version": "1"}},
        {"source": {"version": "1"}},
        {"source": {"npm": "pkg", "version": "^1.2.3"}},
        {"source": {"npm": "pkg", "version": "latest"}},
        {"source": {"npm": "pkg"}},
        {"source": {"npm": "pkg; rm -rf /", "version": "1.0.0"}},
        {"source": {"pip": "pkg==1.0 --index-url http://evil", "version": "1.0"}},
        {"source": {"git": "https://example.com/r.git", "version": "1.0"}},
        {"source": {"git": "https://example.com/r", "commit": "main"}},
        {"source": {"git": "http://example.com/r", "commit": "a" * 40}},
        {"source": {"git": "https://user:pw@example.com/r", "commit": "a" * 40}},
        {"source": {"npm": "pkg", "version": "1.0.0", "commit": "a" * 40}},
        {"base_image": "node:22-slim"},
        {"base_image": "node:latest@sha256:abc"},
        {"base_image": f"node:22 slim@{DIGEST}"},
        {"id": "Has Space"},
        {"id": "../escape"},
        {"command": []},
        {"command": [""]},
        {"fs_root": "root"},
        {"fs_root": "/etc"},
        {"fs_root": "/work/../etc"},
        {"state_paths": ["/work/../etc"]},
        {"state_paths": ["relative"]},
        {"seed": {"files": {"/abs": "x"}}},
        {"seed": {"files": {"../up": "x"}}},
        {"seed": {"symlinks": {"link": "/etc/passwd"}}},
        {"fake_credentials": {"lower": "${sentinel}"}},
        {"fake_credentials": {"GITHUB_TOKEN": "ghp_realLookingValue"}},
        {"resources": {"memory": "512"}},
        {"resources": {"memory": "64g"}},
        {"resources": {"pids": 100000}},
        {"era": "both"},
        {"source": {"pip": "p", "version": "1.0", "pins": ["mcp>=1"]}},
        {"source": {"pip": "p", "version": "1.0", "pins": ["mcp==1.0; rm"]}},
        {"source": {"npm": "pkg", "version": "1.0.0", "pins": ["mcp==1.0.0"]}},
        {"apt": ["Git"]},
        {"apt": ["git; rm -rf /"]},
        {"apt": ["git", "git"]},
        {"apt": [f"pkg{n}" for n in range(9)]},
        {"unknown_field": True},
    ],
)
def test_unsafe_or_unpinned_recipes_are_rejected(changes):
    with pytest.raises(ValidationError):
        Recipe.model_validate(recipe(**changes))


def test_validate_command_accepts_and_rejects_recipes(tmp_path):
    good, bad = tmp_path / "good.json", tmp_path / "bad.json"
    good.write_text(json.dumps(recipe()))
    bad.write_text(json.dumps(recipe(base_image="node:22-slim")))
    runner = CliRunner()
    assert runner.invoke(app, ["validate", str(good), "--kind", "recipe"]).exit_code == 0
    assert runner.invoke(app, ["validate", str(bad), "--kind", "recipe"]).exit_code == 2


def test_a_recipe_is_a_scan_setup_plus_how_to_build_it(tmp_path):
    from falter.sandbox.recipe import ScanSetup

    setup = {
        "schema_version": "1",
        "fs_root": "/work/root",
        "seed": {"files": {"root/a.txt": "a"}, "symlinks": {"root/link": "../outside"}},
        "seed_hints": {"path": "root/a.txt"},
    }
    parsed = ScanSetup.model_validate(setup)
    assert parsed.fs_root == "/work/root" and parsed.local_access_documented is False
    assert issubclass(Recipe, ScanSetup)
    path = tmp_path / "setup.json"
    path.write_text(json.dumps(setup))
    runner = CliRunner()
    assert runner.invoke(app, ["validate", str(path), "--kind", "setup"]).exit_code == 0
    # A setup is not a recipe: it has nothing to build.
    assert runner.invoke(app, ["validate", str(path), "--kind", "recipe"]).exit_code == 2


@pytest.mark.parametrize(
    "source",
    [
        {"npm": "server", "version": "1"},
        {"npm": "server", "version": "1.2"},
        {"npm": "server", "version": "1.x"},
        {"npm": "server", "version": "1.2.x"},
        {"npm": "server", "version": "01.2.3"},
        {"npm": "server", "version": "1.2.3\n"},
        {"npm": "-server", "version": "1.2.3"},
        {"npm": "@-scope/server", "version": "1.2.3"},
        {"npm": "server\n", "version": "1.2.3"},
        {"pip": "server", "version": "1.2\n"},
        {"pip": "server", "version": "1.2", "pins": ["dep==1.0\n"]},
    ],
)
def test_partial_wildcard_and_option_like_sources_are_refused(source):
    with pytest.raises(ValidationError):
        Recipe.model_validate(recipe(source=source))


def test_exact_npm_and_pip_versions_are_still_accepted():
    for source in (
        {"npm": "@scope/server", "version": "1.2.3-beta.1+build.5"},
        {"npm": "server", "version": "0.10.0"},
        {"pip": "server", "version": "2025.3.28"},
        {"pip": "server", "version": "1.0rc1"},
    ):
        Recipe.model_validate(recipe(source=source))
