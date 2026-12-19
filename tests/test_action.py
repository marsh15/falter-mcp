import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
ACTION = ROOT / ".github/actions/falter/action.yml"


def run_action(tmp_path, exercise, profile=""):
    source = ACTION.read_text()
    script = source.split("      run: |\n", 1)[1]
    script = "\n".join(line[8:] for line in script.splitlines())
    binary = tmp_path / "uv"
    binary.write_text(
        '#!/bin/sh\nprintf "%s\\n" "$@" >> "$CAPTURE"\nprintf "%s\\n" "---" >> "$CAPTURE"\n'
    )
    binary.chmod(0o755)
    capture = tmp_path / "calls"
    dangerous = "$(touch injected); 'quoted'"
    environment = {
        **os.environ,
        "GITHUB_ACTION_PATH": str(ACTION.parent),
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "CAPTURE": str(capture),
        "FALTER_TARGET": dangerous,
        "FALTER_PROFILE": profile,
        "FALTER_EXERCISE": exercise,
        "FALTER_OUTPUT": "output with spaces",
    }
    result = subprocess.run(
        ["bash", "-c", script],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )
    return result, capture, dangerous


def test_action_passes_inputs_as_arguments(tmp_path):
    result, capture, dangerous = run_action(tmp_path, "true", "profile with spaces")
    assert result.returncode == 0, result.stderr
    args = capture.read_text().splitlines()
    assert dangerous in args
    assert "profile with spaces" in args
    assert "output with spaces" in args
    assert not (tmp_path / "injected").exists()
    assert "--exercise" in args


@pytest.mark.parametrize(
    ("exercise", "profile"), [("true", ""), ("false", "profile"), ("$(touch injected)", "")]
)
def test_action_rejects_invalid_exercise_before_execution(tmp_path, exercise, profile):
    result, capture, _ = run_action(tmp_path, exercise, profile)
    assert result.returncode == 2
    assert not capture.exists()
    assert not (tmp_path / "injected").exists()


def test_flag_like_target_cannot_turn_the_action_into_a_help_success(tmp_path):
    import sys

    script = ACTION.read_text().split("      run: |\n", 1)[1]
    script = "\n".join(line[8:] for line in script.splitlines())
    binary = tmp_path / "uv"
    binary.write_text(
        f"#!{sys.executable}\n"
        "import os, sys\n"
        "if sys.argv[1] == 'sync': sys.exit(0)\n"
        "args = sys.argv[2:]\n"
        "args = args[args.index('falter') + 1:]\n"
        "os.execv(os.environ['REAL_FALTER'], [os.environ['REAL_FALTER'], *args])\n"
    )
    binary.chmod(0o755)
    environment = {
        **os.environ,
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "GITHUB_ACTION_PATH": str(ACTION.parent),
        "REAL_FALTER": str(Path(sys.executable).with_name("falter")),
        "FALTER_TARGET": "--help",
        "FALTER_PROFILE": "",
        "FALTER_EXERCISE": "false",
        "FALTER_OUTPUT": "output",
    }
    invocation = subprocess.run(
        ["bash", "-c", script],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert invocation.returncode == 2, invocation.stdout + invocation.stderr
    assert not (tmp_path / "output").exists()


def run_script(tmp_path, uv_source, **env):
    script = ACTION.read_text().split("      run: |\n", 1)[1]
    script = "\n".join(line[8:] for line in script.splitlines())
    binary = tmp_path / "uv"
    binary.write_text(uv_source)
    binary.chmod(0o755)
    environment = {
        **os.environ,
        "GITHUB_ACTION_PATH": str(ACTION.parent),
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "CAPTURE": str(tmp_path / "calls"),
        "GITHUB_OUTPUT": str(tmp_path / "github-output"),
        "FALTER_TARGET": "target.json",
        "FALTER_PROFILE": "",
        "FALTER_EXERCISE": "false",
        "FALTER_AUTO": "false",
        "FALTER_SETUP": "",
        "FALTER_OUTPUT": "out",
        **env,
    }
    return subprocess.run(
        ["bash", "-c", script], cwd=tmp_path, env=environment, capture_output=True, text=True
    )


# A fake uv: `falter run`/`falter auto` exits with FAKE_STATUS and leaves a manifest behind.
FAKE_UV = (
    "#!/bin/sh\n"
    'printf "%s\\n" "$@" >> "$CAPTURE"\nprintf "%s\\n" "---" >> "$CAPTURE"\n'
    'case " $* " in\n'
    '  *" falter run "*|*" falter auto "*) mkdir -p out; : > out/manifest.json;'
    ' exit "${FAKE_STATUS:-0}" ;;\n'
    '  *" falter scorecard "*) exit "${FAKE_SCORECARD_STATUS:-0}" ;;\n'
    "esac\nexit 0\n"
)


def test_auto_mode_uses_the_auto_command_with_explicit_consent_and_the_setup(tmp_path):
    result = run_script(tmp_path, FAKE_UV, FALTER_AUTO="true", FALTER_SETUP="setup file.json")
    assert result.returncode == 0, result.stderr
    calls = (tmp_path / "calls").read_text().split("---\n")
    auto = next(call.splitlines() for call in calls if "auto" in call.splitlines())
    assert "--allow-native-auto" in auto and "--setup" in auto and "setup file.json" in auto
    assert auto[-2:] == ["--", "target.json"] and "--profile" not in auto


@pytest.mark.parametrize(
    "env",
    [
        {"FALTER_AUTO": "true", "FALTER_PROFILE": "p.json", "FALTER_EXERCISE": "true"},
        {"FALTER_AUTO": "true", "FALTER_PROFILE": "p.json"},
        {"FALTER_AUTO": "false", "FALTER_SETUP": "setup.json"},
        {"FALTER_AUTO": "maybe"},
        {"FALTER_OUTPUT": "out\nexit-code=0"},
    ],
)
def test_conflicting_or_unsafe_inputs_stop_before_anything_runs(tmp_path, env):
    result = run_script(tmp_path, FAKE_UV, **env)
    assert result.returncode == 2
    assert not (tmp_path / "calls").exists()


def test_a_failing_run_still_gets_a_scorecard_and_keeps_its_exit_code(tmp_path):
    result = run_script(tmp_path, FAKE_UV, FAKE_STATUS="1")
    assert result.returncode == 1, result.stderr
    calls = (tmp_path / "calls").read_text()
    assert "scorecard" in calls and "--sarif" in calls and "--sarif-artifact=target.json" in calls
    written = (tmp_path / "github-output").read_text().splitlines()
    assert written == [
        "exit-code=1",
        "scorecard=out.scorecard.json",
        "badge=out.badge.json",
        "sarif=out.sarif",
    ]


@pytest.mark.parametrize(("scan_status", "action_status"), [(0, 2), (1, 1), (2, 2)])
def test_summary_failure_fails_the_action_and_preserves_the_scan_output(
    tmp_path, scan_status, action_status
):
    result = run_script(tmp_path, FAKE_UV, FAKE_STATUS=str(scan_status), FAKE_SCORECARD_STATUS="2")
    assert result.returncode == action_status
    assert "could not export the run summaries" in result.stderr
    assert (tmp_path / "github-output").read_text().splitlines() == [f"exit-code={scan_status}"]


def test_action_does_not_reuse_a_previous_run(tmp_path):
    previous = tmp_path / "out"
    previous.mkdir()
    (previous / "manifest.json").write_text("previous run")
    result = run_script(tmp_path, FAKE_UV)
    assert result.returncode == 2
    assert not (tmp_path / "calls").exists()
    assert (tmp_path / "github-output").read_text().splitlines() == ["exit-code=2"]
    assert (previous / "manifest.json").read_text() == "previous run"


def test_without_a_bundle_there_is_no_scorecard_and_only_the_exit_code_is_reported(tmp_path):
    never_writes = (
        "#!/bin/sh\n"
        'printf "%s\\n" "$@" >> "$CAPTURE"\n'
        'case " $* " in *" falter run "*) exit "${FAKE_STATUS:-0}" ;; esac\nexit 0\n'
    )
    result = run_script(tmp_path, never_writes, FAKE_STATUS="2")
    assert result.returncode == 2
    assert "scorecard" not in (tmp_path / "calls").read_text()
    assert (tmp_path / "github-output").read_text().splitlines() == ["exit-code=2"]


def test_a_flag_like_target_is_passed_after_a_separator_to_the_scorecard_too(tmp_path):
    result = run_script(tmp_path, FAKE_UV, FALTER_TARGET="--output=/tmp/elsewhere")
    assert result.returncode == 0, result.stderr
    calls = (tmp_path / "calls").read_text()
    assert "--sarif-artifact=--output=/tmp/elsewhere" in calls
