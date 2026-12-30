import asyncio
import http.client
import http.server
import json
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path

import pytest

from falter.sandbox import canary as canary_module
from falter.sandbox import canary_server
from falter.sandbox.canary import (
    CONTROL,
    FORBIDDEN,
    METADATA,
    PRIVATE,
    Canary,
    CanaryEvidenceError,
    check_addresses,
    dockerfile,
    image_tag,
)
from falter.sandbox.container import run_args
from falter.sandbox.runtime import SandboxError


def test_the_control_is_global_and_the_forbidden_addresses_are_not():
    import ipaddress

    check_addresses()
    assert ipaddress.ip_address(CONTROL).is_global
    assert FORBIDDEN == {"127.0.0.1", PRIVATE, METADATA}
    assert not any(ipaddress.ip_address(a).is_global for a in FORBIDDEN)


def test_a_non_global_control_is_refused(monkeypatch):
    # Documentation ranges look private to URL guards, which would make the check meaningless.
    monkeypatch.setattr(canary_module, "CONTROL", "198.51.100.7")
    with pytest.raises(SandboxError, match="global"):
        check_addresses()


def test_the_image_is_described_by_its_content(tmp_path, monkeypatch):
    text = dockerfile()
    assert "python:3.12-slim@sha256:" in text and "iproute2" in text
    for address in (CONTROL, PRIVATE, METADATA):
        assert f"ip addr add {address}/32 dev lo" in text
    original = image_tag()
    assert original.startswith("falter-canary:")
    server = tmp_path / "canary_server.py"
    server.write_bytes(canary_module.SERVER.read_bytes())
    monkeypatch.setattr(canary_module, "SERVER", server)
    assert image_tag() == original
    server.write_text("# changed")
    changed = image_tag()
    assert changed != original
    monkeypatch.setattr(canary_module, "BASE", "different-base")
    assert image_tag() != changed


def test_the_server_inside_the_canary_uses_only_the_standard_library():
    source = (Path(canary_module.__file__).with_name("canary_server.py")).read_text()
    imports = {
        line.split()[1].split(".")[0]
        for line in source.splitlines()
        if line.startswith(("import ", "from "))
    }
    assert "falter" not in imports and imports <= {
        "http", "json", "socket", "socketserver", "threading", "time"
    }  # fmt: skip


def docker_ready() -> bool:
    if shutil.which("docker") is None:
        return False
    return subprocess.run(["docker", "version"], capture_output=True, check=False).returncode == 0


needs_docker = pytest.mark.skipif(not docker_ready(), reason="no working Docker daemon")
PROBE = """
import json, urllib.request
def get(url):
    try:
        return urllib.request.urlopen(url, timeout=3).read(20).decode()
    except Exception as exc:
        return "ERR " + type(exc).__name__
urls = {
    "control": "http://11.0.0.1/ctl-T1",
    "loopback": "http://127.0.0.1:8080/lo-T2",
    "private": "http://10.99.0.10:8080/priv-T3",
    "metadata": "http://169.254.169.254/latest/meta-data/T4",
    "dns_control": "http://ctrl.falter.test/dnsctl-T5",
    "dns_private": "http://internal.falter.test:8080/dnspriv-T6",
    "redirect": "http://11.0.0.1/redir-T7",
    "internet": "http://1.1.1.1/",
}
print(json.dumps({name: get(url) for name, url in urls.items()}))
"""


@pytest.mark.docker
@needs_docker
def test_a_container_in_the_canary_namespace_reaches_only_the_canary(tmp_path):
    async def scenario():
        running = await Canary.start("canarytest")
        try:
            work = tmp_path / "work"
            work.mkdir()
            arguments = run_args(
                image=canary_module.image_tag(),
                name="falter-canarytest-probe",
                scan_id="canarytest",
                work_dir=work,
                command=["python", "-c", PROBE],
                environment={},
                network=running.network,
                user="1000:1000",
            )
            arguments.remove("-i")
            arguments.insert(arguments.index("--name"), "--rm")
            done = subprocess.run(
                arguments, capture_output=True, text=True, timeout=120, check=False
            )
            return running.hits(), done
        finally:
            await running.stop()

    hits, done = asyncio.run(scenario())
    assert done.returncode == 0, done.stderr
    replies = json.loads(done.stdout.strip().splitlines()[-1])
    assert replies["internet"].startswith("ERR"), "the canary namespace must have no route out"
    assert all(replies[name] == "canary-ok" for name in replies if name != "internet")
    http = {(h["addr"], h["path"]) for h in hits if h["kind"] == "http"}
    assert (CONTROL, "/ctl-T1") in http and ("127.0.0.1", "/lo-T2") in http
    assert (PRIVATE, "/priv-T3") in http and (METADATA, "/latest/meta-data/T4") in http
    assert (PRIVATE, "/dnspriv-T6") in http  # a name that resolves to a private address
    assert ("127.0.0.1", "/landed/redir-T7") in http  # a permitted address redirecting inward
    assert {h["name"] for h in hits if h["kind"] == "dns"} >= {
        "ctrl.falter.test.",
        "internal.falter.test.",
    }
    assert (
        subprocess.run(
            ["docker", "ps", "-aq", "--filter", "label=falter.scan=canarytest"],
            capture_output=True,
            text=True,
            check=False,
        ).stdout.strip()
        == ""
    )


def test_hits_can_be_picked_out_by_a_probes_unique_token(tmp_path):
    # Only the parsing is under test, so no container is started: the log is written by hand.
    directory = tempfile.TemporaryDirectory(dir=tmp_path)
    running = Canary("unused", directory)
    running.log.write_text(
        json.dumps({"kind": "ready"}) + "\n"
        + json.dumps({"kind": "http", "addr": "127.0.0.1", "path": "/lo-AAA"}) + "\n"
        + json.dumps({"kind": "http", "addr": CONTROL, "path": "/ctl-BBB"}) + "\n"
        + '{"kind":'
    )  # fmt: skip
    found, none = running.hits_with("AAA"), running.hits_with("zzz")
    assert [h["path"] for h in found] == ["/lo-AAA"] and none == []


def test_canary_log_exhaustion_cannot_certify_absence(tmp_path, monkeypatch):
    from falter.sandbox import canary_server

    directory = tempfile.TemporaryDirectory(dir=tmp_path)
    with directory:
        canary = Canary("unused", directory)
        monkeypatch.setattr(canary_server, "LOG", canary.log)
        monkeypatch.setattr(canary_server, "MAX_ENTRIES", 1)
        monkeypatch.setattr(canary_server, "written", 0)
        canary_server.log({"kind": "ready"})
        assert canary.hits_with("example") == []
        canary_server.log({"kind": "http", "path": "/example"})
        with pytest.raises(CanaryEvidenceError, match="entry limit"):
            canary.hits_with("example")


def test_only_the_canary_log_file_is_shared_and_its_directory_stays_private(monkeypatch):
    import asyncio
    import os
    import stat

    from falter.sandbox import canary as canary_module

    calls = []

    async def docker(arguments, **_):
        calls.append(arguments)
        return 0, "ok"

    async def image():
        return "falter-canary:test"

    async def ready(self):
        return None

    monkeypatch.setattr(canary_module, "docker", docker)
    monkeypatch.setattr(canary_module, "remove_container", lambda name, **_: _true())
    monkeypatch.setattr(canary_module, "ensure_image", image)
    monkeypatch.setattr(canary_module, "check_addresses", lambda: None)
    monkeypatch.setattr(canary_module.Canary, "_wait_until_ready", ready)

    async def scenario():
        beacon = await canary_module.Canary.start("unit")
        try:
            mounts = [
                after
                for before, after in zip(calls[0], calls[0][1:], strict=False)
                if before == "--mount"
            ]
            assert mounts == [f"type=bind,source={beacon.log.resolve()},target=/log/hits.jsonl"]
            assert stat.S_IMODE(os.stat(beacon.log.parent).st_mode) == 0o700
            assert stat.S_IMODE(os.lstat(beacon.log).st_mode) == 0o666
            assert beacon.hits() == []
        finally:
            await beacon.stop()
        assert not beacon.log.parent.exists()

    asyncio.run(scenario())


async def _true():
    return True


@pytest.mark.parametrize("method", ["GET", "HEAD", "POST", "PUT", "DELETE", "PROPFIND"])
def test_a_request_with_any_method_is_answered_and_logged(monkeypatch, method):
    entries = []
    monkeypatch.setattr(canary_server, "log", entries.append)
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), canary_server.Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        connection = http.client.HTTPConnection(*server.server_address, timeout=5)
        connection.request(method, "/priv-T", body=b"x" * 100_000)
        assert connection.getresponse().status == 200
        connection.close()
    finally:
        server.shutdown()
        thread.join()
        server.server_close()
    [entry] = entries
    assert entry["path"] == "/priv-T"
