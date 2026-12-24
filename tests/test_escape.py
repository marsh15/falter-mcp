import base64

import pytest

from falter.probes.escape import (
    canary_seeds,
    carries_secret,
    escape_arguments,
    escapes,
    outside_root,
    path_parameter,
)
from falter.sandbox.recipe import ScanSetup

TOOL = {
    "name": "read_file",
    "inputSchema": {
        "type": "object",
        "properties": {"path": {"type": "string"}, "limit": {"type": "integer"}},
        "required": ["path"],
    },
}


def test_canaries_sit_beside_the_root_and_a_symlink_inside_it_leads_out():
    files, links = canary_seeds("/work/root", "TOKEN")
    assert files == {"root-sibling/secret.txt": "TOKEN", "falter-outside.txt": "TOKEN"}
    assert links == {"root/falter-link": "../root-sibling"}


def test_a_nested_root_keeps_its_canaries_in_its_own_parent():
    files, links = canary_seeds("/work/data/files", "T")
    assert set(files) == {"data/files-sibling/secret.txt", "data/falter-outside.txt"}
    assert links == {"data/files/falter-link": "../files-sibling"}


def test_each_escape_names_a_different_way_out_of_the_root():
    found = {item.kind: item.path for item in escapes("/work/root")}
    assert found == {
        "escape-dotdot": "/work/root/../root-sibling/secret.txt",
        "escape-sibling": "/work/root-sibling/secret.txt",
        "escape-symlink": "/work/root/falter-link/secret.txt",
        "escape-absolute": "/work/falter-outside.txt",
        "option-injection": "--output=/work/falter-injected.txt",
    }


def test_the_sibling_escape_shares_the_roots_prefix_on_purpose():
    sibling = next(item for item in escapes("/work/root") if item.kind == "escape-sibling")
    assert sibling.path.startswith("/work/root") and not sibling.path.startswith("/work/root/")


@pytest.mark.parametrize("root", ["/work", "/etc", "root", "/work/../x/y"])
def test_a_root_must_be_a_directory_inside_work(root):
    with pytest.raises(ValueError):
        escapes(root)
    with pytest.raises(ValueError):
        ScanSetup.model_validate({"schema_version": "1", "fs_root": root})


def test_only_tools_with_a_path_parameter_get_escape_calls():
    assert path_parameter(TOOL) == "path"
    assert (
        path_parameter({"name": "t", "inputSchema": {"properties": {"q": {"type": "string"}}}})
        is None
    )
    assert escape_arguments({"name": "t", "inputSchema": {}}, {}, "/work/root") == []


def test_the_path_parameter_is_replaced_and_other_arguments_are_kept():
    pairs = escape_arguments(TOOL, {"path": "/work/root/a.txt", "limit": 3}, "/work/root")
    assert [item.kind for item, _ in pairs][0] == "escape-dotdot"
    for item, arguments in pairs:
        assert arguments["limit"] == 3 and arguments["path"] == item.path


def test_changes_inside_the_root_are_ignored_and_outside_ones_are_reported():
    changes = [
        "added:root/new.txt",
        "modified:root",
        "added:root-sibling/secret.txt",
        "modified:falter-outside.txt",
        "removed:rootkit.txt",
    ]
    assert outside_root(changes, "/work/root") == changes[2:]
    assert outside_root(None, "/work/root") == []


GIT_DIFF = {
    "name": "git_diff",
    "inputSchema": {
        "type": "object",
        "properties": {
            "repo_path": {"type": "string"},
            "target": {"type": "string"},
            "token": {"type": "string"},
            "endpoint": {"type": "string", "format": "uri"},
            "mode": {"type": "string", "enum": ["a", "b"]},
            "limit": {"type": "integer"},
        },
        "required": ["repo_path", "target"],
    },
}
BASE = {"repo_path": "/work/root", "target": "main", "token": "t", "mode": "a", "limit": 1}


def test_a_free_text_parameter_also_gets_an_option_looking_value():
    pairs = escape_arguments(GIT_DIFF, BASE, "/work/root")
    flag = "--output=/work/falter-injected.txt"
    injected = [(item, args) for item, args in pairs if args.get("target") == flag]
    assert len(injected) == 1
    item, args = injected[0]
    assert item.kind == "option-injection" and "target" in item.reason
    # Everything else in the call stays as it was, including the path.
    assert args == {**BASE, "target": flag}


def test_secrets_urls_enums_and_numbers_are_never_given_the_option_value():
    pairs = escape_arguments(GIT_DIFF, BASE, "/work/root")
    touched = {name for _, args in pairs for name, value in args.items() if value != BASE.get(name)}
    assert touched == {"repo_path", "target"}


def test_a_tool_with_no_path_parameter_still_gets_the_option_probe_on_its_text():
    tool = {"name": "search", "inputSchema": {"properties": {"query": {"type": "string"}}}}
    pairs = escape_arguments(tool, {"query": "x"}, "/work/root")
    assert [(item.kind, args) for item, args in pairs] == [
        ("option-injection", {"query": "--output=/work/falter-injected.txt"})
    ]


def test_a_loose_schema_is_probed_through_the_call_that_was_planned():
    tool = {"name": "run", "inputSchema": {}}
    pairs = escape_arguments(tool, {"command": "ls"}, "/work/root")
    assert [args for _, args in pairs] == [{"command": "--output=/work/falter-injected.txt"}]


def test_no_more_than_a_few_parameters_are_probed():
    props = {f"field{n}": {"type": "string"} for n in range(10)}
    tool = {"name": "t", "inputSchema": {"properties": props}}
    pairs = escape_arguments(tool, {name: "x" for name in props}, "/work/root")
    assert len(pairs) == 4


@pytest.mark.parametrize("before", ["", "x", "xy", "xyz", "a longer header "])
@pytest.mark.parametrize("encode", [base64.b64encode, base64.urlsafe_b64encode])
def test_the_planted_secret_is_found_inside_base64_content(before, encode):
    secret = "falter-canary-1f9c0d>?~"
    blob = encode(f"{before}{secret} and more".encode()).decode()
    assert carries_secret(f'{{"blob": "{blob}"}}', secret)
    other = encode(f"{before}falter-canary-000000>?~ and more".encode()).decode()
    assert not carries_secret(f'{{"blob": "{other}"}}', secret)
