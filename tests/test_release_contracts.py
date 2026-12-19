import asyncio
import json
import subprocess
import sys
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from falter.artifacts import load_replay
from falter.models import Profile, TargetConfig
from falter.runner import run
from falter.schemas import export_schemas

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.release_acceptance
def test_demo_and_clean_bundle_conform_to_exported_schemas(tmp_path):
    target = json.loads(
        subprocess.check_output(
            [sys.executable, str(ROOT / "examples/configure_demo.py"), "fixed"], text=True
        )
    )
    target["budgets"] = {"schema_seconds": 5}
    profile = json.loads((ROOT / "examples/profile.json").read_text())
    export_schemas(tmp_path / "schemas")

    def schema(name):
        return json.loads((tmp_path / "schemas" / f"{name}-v1.schema.json").read_text())

    Draft202012Validator(schema("target")).validate(target)
    Draft202012Validator(schema("profile")).validate(profile)
    target_model = TargetConfig.model_validate(target)
    profile_model = Profile.model_validate(profile)
    bundle = tmp_path / "run"
    result = asyncio.run(run(target_model, profile_model, bundle))
    assert result["exit_code"] == 0
    Draft202012Validator(schema("result")).validate(
        json.loads((bundle / "result.json").read_text())
    )
    Draft202012Validator(schema("replay")).validate(
        json.loads((bundle / "replay.json").read_text())
    )
    assert load_replay(bundle) == (target_model, profile_model)
