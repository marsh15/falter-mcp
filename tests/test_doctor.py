import pytest
from typer.testing import CliRunner

from falter.cli import app
from falter.doctor import diagnose, reap


def runner(responses):
    """A fake command runner: `responses` maps a command's start to (exit code, output)."""
    calls = []

    def run(command):
        calls.append(command)
        for prefix, answer in responses.items():
            if " ".join(command).startswith(prefix):
                return answer
        return 1, "unexpected command"

    run.calls = calls
    return run


HEALTHY = {
    "docker version": (0, "29.8.2 linux"),
    "docker context show": (0, "orbstack"),
    "test -e": (0, ""),
    "docker ps": (0, ""),
}


def states(findings):
    return {item.name: item.status for item in findings}


def diagnose_with(responses, **kwargs):
    kwargs.setdefault("which", lambda name: "/usr/bin/docker")
    kwargs.setdefault("system", "Linux")
    kwargs.setdefault("version", (3, 12))
    return diagnose(run=runner(responses), **kwargs)


@pytest.mark.parametrize("version", [(3, 12), (3, 13)])
def test_a_healthy_machine_reports_everything_ok(version):
    found = diagnose_with(HEALTHY, version=version)
    assert set(states(found).values()) == {"ok"}
    assert {item.name for item in found} >= {"python", "platform", "docker", "cgroup v2"}


def test_missing_docker_is_a_warning_for_native_use_and_a_failure_when_required():
    none = lambda name: None  # noqa: E731
    assert states(diagnose_with({}, which=none))["docker"] == "warn"
    assert states(diagnose_with({}, which=none, require_docker=True))["docker"] == "fail"


def test_a_stopped_daemon_is_named_with_its_first_error_line():
    down = {"docker version": (1, "Cannot connect to the Docker daemon\nmore detail")}
    found = diagnose_with(down)
    docker = next(item for item in found if item.name == "docker")
    assert docker.status == "warn" and "Cannot connect" in docker.detail
    assert "more detail" not in docker.detail
    assert states(diagnose_with(down, require_docker=True))["docker"] == "fail"
    assert [item.name for item in found][-1] == "docker"  # nothing else is tried without a daemon


def test_the_wrong_python_and_an_unsupported_platform_are_failures():
    found = diagnose_with(HEALTHY, version=(3, 11), system="Windows")
    assert states(found)["python"] == "fail" and states(found)["platform"] == "fail"
    assert "3.12" in next(item.detail for item in found if item.name == "python")


def test_cgroup_v2_is_checked_only_on_linux_and_only_warns():
    mac = diagnose_with(HEALTHY, system="Darwin")
    assert "cgroup v2" not in states(mac)
    no_cgroup = diagnose_with({**HEALTHY, "test -e": (1, "")})
    assert states(no_cgroup)["cgroup v2"] == "warn"


def test_containers_left_by_earlier_scans_are_counted_and_suggest_a_cleanup():
    found = diagnose_with({**HEALTHY, "docker ps": (0, "abc123\ndef456")})
    leftover = next(item for item in found if item.name == "leftover containers")
    assert (
        leftover.status == "warn" and "2 stopped" in leftover.detail and "--reap" in leftover.detail
    )


def test_reap_preserves_live_containers_even_if_one_starts_after_listing():
    remaining = {"abc123": "exited", "def456": "exited", "live789": "running"}

    def run(command):
        if command[1] == "ps":
            listed = [name for name, status in remaining.items() if f"status={status}" in command]
            remaining["def456"] = "running"
            return 0, " ".join(listed)
        name = command[-1]
        if remaining[name] == "running" and "--force" not in command:
            return 1, "container is running"
        del remaining[name]
        return 0, ""

    assert reap(run) == (2, 1)
    assert remaining == {"def456": "running", "live789": "running"}


def test_reap_counts_failures_and_refuses_ids_that_are_not_plain_identifiers():
    run = runner({"docker ps": (0, "good1 bad;id"), "docker rm": (1, "no such container")})
    assert reap(run) == (2, 0)
    assert all(";" not in " ".join(call) for call in run.calls)
    with pytest.raises(ValueError, match="could not list"):
        reap(runner({"docker ps": (1, "daemon down")}))


def test_the_command_exits_two_only_on_a_failure():
    outcome = CliRunner().invoke(app, ["doctor"])
    assert outcome.exit_code in (0, 2)
    assert "python" in outcome.output and "platform" in outcome.output


def test_failed_removal_is_reported_as_a_doctor_error(monkeypatch):
    monkeypatch.setattr("falter.doctor.reap", lambda: (2, 1))
    outcome = CliRunner().invoke(app, ["doctor", "--reap"])
    assert outcome.exit_code == 2
    assert "Removed 1 of 2" in outcome.output and "could not be removed" in outcome.output
