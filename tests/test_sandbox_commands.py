import asyncio
from pathlib import Path

import pytest

from falter.sandbox.container import (
    diff_args,
    inspect_args,
    list_scan_args,
    remove_args,
    run_args,
)
from falter.sandbox.image import build_args, dockerfile, image_tag
from falter.sandbox.recipe import Recipe, Resources

DIGEST = "sha256:" + "b" * 64


def recipe(**changes):
    base = {
        "schema_version": "1",
        "id": "example",
        "source": {"npm": "@scope/server", "version": "1.2.3"},
        "base_image": f"node:22-slim@{DIGEST}",
        "command": ["mcp-server", "/work/root"],
    }
    return Recipe.model_validate({**base, **changes})


def args(**changes):
    values = dict(
        image="falter-example:0123456789abcdef",
        name="falter-scan1-a",
        scan_id="scan1",
        work_dir=Path("/var/tmp/falter work"),
        command=["mcp-server", "/work/root"],
        environment={},
    )
    return run_args(**{**values, **changes})


def after(arguments, flag):
    return arguments[arguments.index(flag) + 1]


def test_npm_and_pip_recipes_become_pinned_installs():
    assert dockerfile(recipe()) == (
        f"FROM node:22-slim@{DIGEST}\n"
        "RUN npm install -g --fetch-retries=5 --fetch-timeout=120000 @scope/server@1.2.3\n"
        "USER 65532:65532\n"
    )
    pip = recipe(source={"pip": "mcp-server-time", "version": "2026.11.4"})
    expected = "RUN pip install --no-cache-dir --default-timeout=60 --retries=5 "
    assert f"{expected}mcp-server-time==2026.11.4\n" in dockerfile(pip)


def test_system_packages_are_installed_before_the_server_and_change_the_tag():
    plain = recipe(source={"pip": "mcp-server-git", "version": "2025.12.18"})
    with_git = recipe(source={"pip": "mcp-server-git", "version": "2025.12.18"}, apt=["git"])
    text = dockerfile(with_git)
    install = "RUN apt-get update && apt-get install -y --no-install-recommends git && "
    assert install + "rm -rf /var/lib/apt/lists/*\nRUN pip install" in text
    assert "apt-get" not in dockerfile(plain)
    assert image_tag(plain) != image_tag(with_git)


def test_dependency_pins_go_in_the_same_install_as_the_package():
    pinned = recipe(
        source={"pip": "mcp-server-git", "version": "2025.11.25", "pins": ["mcp==1.22.0"]}
    )
    assert dockerfile(pinned).endswith(
        "--retries=5 mcp-server-git==2025.11.25 mcp==1.22.0\nUSER 65532:65532\n"
    )


def test_git_sources_are_refused_until_they_are_supported():
    git = recipe(source={"git": "https://example.com/org/repo", "commit": "a" * 40})
    with pytest.raises(ValueError, match="git"):
        dockerfile(git)


def test_image_tag_is_stable_and_changes_with_the_build():
    first = image_tag(recipe())
    assert first == image_tag(recipe())
    assert first.startswith("falter-example:") and len(first.split(":")[1]) == 16
    changed = [
        recipe(source={"npm": "@scope/server", "version": "1.2.4"}),
        recipe(base_image=f"node:22-slim@sha256:{'c' * 64}"),
        recipe(id="other"),
    ]
    assert len({first, *(image_tag(item) for item in changed)}) == 4


def test_image_tag_ignores_settings_that_do_not_change_the_build():
    assert image_tag(recipe()) == image_tag(recipe(fs_root="/work/root", era="2025-11-25"))


def test_build_reads_the_dockerfile_from_stdin_with_no_context():
    command = build_args(recipe())
    assert command[:2] == ["docker", "build"] and command[-1] == "-"
    assert "--tag" in command and "--volume" not in command and "-v" not in command


def test_the_container_is_unprivileged_and_has_no_network_by_default():
    command = args()
    assert after(command, "--network") == "none"
    assert after(command, "--cap-drop") == "ALL"
    assert after(command, "--user") == "65532:65532"
    assert after(command, "--security-opt") == "no-new-privileges"
    assert after(command, "--memory") == after(command, "--memory-swap") == "512m"
    assert after(command, "--pids-limit") == "256" and after(command, "--cpus") == "1.0"
    assert "--pull=never" in command
    for forbidden in ("--privileged", "--rm", "--volume", "-v", "--device"):
        assert forbidden not in command


def test_only_the_work_directory_is_mounted():
    command = args()
    mounts = [command[i + 1] for i, item in enumerate(command) if item == "--mount"]
    assert mounts == ["type=bind,source=/var/tmp/falter work,target=/work"]
    assert not any("docker.sock" in item for item in command)


def test_private_scratch_mounts_are_owned_by_the_runtime_user():
    command = args(user="1001:1002")
    mounts = [command[i + 1] for i, item in enumerate(command) if item == "--tmpfs"]
    assert len(mounts) == 2
    assert all("uid=1001,gid=1002,mode=0700" in mount for mount in mounts)


def test_the_image_and_command_come_last_and_are_not_interpreted():
    command = args(command=["tool", "; touch x", "$(id)"])
    assert command[-4:] == ["falter-example:0123456789abcdef", "tool", "; touch x", "$(id)"]


def test_recipe_resources_replace_the_defaults():
    command = args(resources=Resources(memory="1g", cpus=2, pids=512))
    assert after(command, "--memory") == "1g"
    assert after(command, "--cpus") == "2.0"
    assert after(command, "--pids-limit") == "512"


def test_the_container_can_share_only_a_named_container_network():
    assert after(args(network="container:falter-canary"), "--network") == "container:falter-canary"
    for network in ("host", "bridge", "container:", "container:a b", "none; x"):
        with pytest.raises(ValueError):
            args(network=network)


def test_environment_entries_are_checked_and_sorted():
    command = args(environment={"B_TOKEN": "two", "A_TOKEN": "one"})
    entries = [command[i + 1] for i, item in enumerate(command) if item == "--env"]
    assert entries[-2:] == ["A_TOKEN=one", "B_TOKEN=two"]
    for bad in ({"HOME": "/"}, {"FALTER_FIXTURE": "/"}, {"a b": "x"}, {"X": "a\nb"}, {"X": "a\0"}):
        with pytest.raises(ValueError):
            args(environment=bad)


@pytest.mark.parametrize(
    "changes",
    [
        {"name": "bad name"},
        {"name": "-flag"},
        {"scan_id": "../x"},
        {"image": "-flag"},
        {"image": "Has Space"},
        {"command": []},
        {"command": ["a\0b"]},
        {"work_dir": Path("relative")},
        {"work_dir": Path("/tmp/a,b")},
        {"work_dir": Path("/tmp/a=b")},
    ],
)
def test_unsafe_container_settings_are_rejected(changes):
    with pytest.raises(ValueError):
        args(**changes)


def test_cleanup_commands_use_a_checked_name_or_label():
    assert remove_args("falter-scan1-a") == [
        "docker",
        "rm",
        "--force",
        "--volumes",
        "falter-scan1-a",
    ]
    assert remove_args("falter-scan1-a", force=False)[2] == "--volumes"
    assert diff_args("falter-scan1-a") == ["docker", "diff", "falter-scan1-a"]
    assert inspect_args("falter-scan1-a")[-1] == "falter-scan1-a"
    assert list_scan_args("scan1")[-1] == "label=falter.scan=scan1"
    for bad in ("--all", "a b", ""):
        with pytest.raises(ValueError):
            remove_args(bad)
    with pytest.raises(ValueError):
        list_scan_args("a b")


def test_sandbox_cleanup_failure_is_reported_to_the_caller(tmp_path, monkeypatch):
    from falter.errors import TargetError
    from falter.sandbox.runtime import Sandbox

    async def docker(arguments):
        if arguments[1] == "inspect":
            return 0, '{"ExitCode": 0, "OOMKilled": false}'
        if arguments[1] == "diff":
            return 0, ""
        return 1, "daemon unavailable"

    monkeypatch.setattr("falter.sandbox.runtime.docker", docker)
    sandbox = Sandbox("falter-example:latest", ["server"], docker_path="/usr/bin/docker")
    session = sandbox.session(sandbox.target("test", "2025-11-25"), tmp_path)
    with pytest.raises(TargetError, match="could not remove sandbox container"):
        asyncio.run(session.__aexit__(None, None, None))
    assert session.evidence["container"]["removed"] is False


def test_the_operators_docker_proxy_settings_never_reach_the_container():
    from falter.sandbox.container import PROXY_VARIABLES

    command = args(environment={"A_TOKEN": "one"})
    entries = [command[i + 1] for i, item in enumerate(command) if item == "--env"]
    for name in ("HTTP_PROXY", "https_proxy", "NO_PROXY", "all_proxy"):
        assert f"{name}=" in entries
    assert len(PROXY_VARIABLES) == 10 and entries[-1] == "A_TOKEN=one"
    for name in PROXY_VARIABLES:
        with pytest.raises(ValueError):
            args(environment={name: "http://user:secret@proxy:3128"})


def test_docker_helper_output_is_bounded_and_says_when_it_was_cut():
    import sys

    from falter.sandbox.runtime import docker

    loud = [sys.executable, "-c", "import sys\nfor i in range(200000): print('A /line', i)"]
    code, text = asyncio.run(docker(loud, limit=4096))
    first, *rest = text.splitlines()
    assert code == 0 and first == "[earlier output dropped after 4096 bytes]"
    assert len(text) < 4096 + 100 and rest[-1] == "A /line 199999"
    assert all(line.startswith("A /line ") for line in rest)
    echo = [sys.executable, "-c", "import sys; sys.stdout.write(sys.stdin.read().upper())"]
    assert asyncio.run(docker(echo, stdin="from stdin")) == (0, "FROM STDIN")
    slow = [sys.executable, "-c", "import time; time.sleep(30)"]
    assert asyncio.run(docker(slow, timeout=0.5))[0] == 124


@pytest.mark.parametrize("starting", [True, False])
def test_a_container_docker_was_still_creating_is_removed(monkeypatch, starting):
    from falter.sandbox.runtime import remove_container

    answers = [(1, "Error response from daemon: No such container: falter-x-1"), (0, "falter-x-1")]
    asked = []

    async def docker(arguments):
        asked.append(arguments)
        return answers[len(asked) - 1]

    monkeypatch.setattr("falter.sandbox.runtime.docker", docker)
    assert asyncio.run(remove_container("falter-x-1", starting=starting))
    # Once a container has run, a missing one is already removed and needs no second look.
    assert len(asked) == (2 if starting else 1)


def test_a_container_that_never_appears_counts_as_removed(monkeypatch):
    from falter.sandbox.runtime import remove_container

    async def docker(arguments):
        return 1, "Error response from daemon: No such container: falter-x-1"

    monkeypatch.setattr("falter.sandbox.runtime.docker", docker)
    monkeypatch.setattr("falter.sandbox.runtime.CREATION_SETTLE_SECONDS", 0.6)
    assert asyncio.run(remove_container("falter-x-1", starting=True))
