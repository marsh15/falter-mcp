"""Parameters keep their meaning however a schema generator spells their type."""

import asyncio
import sys
import time

import pytest

from falter import auto
from falter.models import TargetConfig
from falter.probes.chain import derive_hints
from falter.probes.classify import ParamClass, classify_tool
from falter.probes.escape import escape_arguments
from falter.probes.plan import plan_probes
from falter.probes.shapes import local_reference, parameters, unwrapped
from falter.probes.ssrf import url_parameter
from falter.probes.synth import CannotSynthesize, synthesize

TEXT = {"type": "string"}
SHAPES = [
    TEXT,
    {"type": ["string", "null"]},
    {"anyOf": [TEXT, {"type": "null"}], "default": None},
    {"oneOf": [{"type": "null"}, TEXT]},
    {"allOf": [TEXT]},
    {"$ref": "#/$defs/Text"},
    {"anyOf": [{"$ref": "#/$defs/Text"}, {"type": "null"}], "title": "Path"},
]


def tool(shape, name="path", **extra):
    schema = {"type": "object", "properties": {name: shape}, "$defs": {"Text": TEXT}, **extra}
    return {"name": "t", "inputSchema": schema}


@pytest.mark.parametrize("shape", SHAPES)
def test_an_optional_or_referenced_parameter_is_classified_and_hinted(shape):
    assert classify_tool(tool(shape)["inputSchema"]) == {"path": ParamClass.PATH}
    assert url_parameter(tool(shape, "url")) == "url"
    assert plan_probes(tool(shape), [{}], {"path": "root/a.txt"})[0].arguments == {
        "path": "/work/root/a.txt"
    }


@pytest.mark.parametrize("shape", SHAPES)
def test_a_referenced_parameter_gets_a_wrong_type_probe(shape):
    kinds = {probe.kind for probe in plan_probes(tool(shape), [{"path": "a"}], {})}
    assert "wrong-type" in kinds


def test_a_choice_between_real_types_is_not_guessed_at():
    either = {"anyOf": [TEXT, {"type": "integer"}]}
    assert parameters(tool(either)["inputSchema"]) == {"path": either}


def test_what_is_written_beside_a_wrapper_is_kept():
    shape = {"$ref": "#/$defs/Text", "description": "path to the report"}
    assert unwrapped(shape, tool(shape)["inputSchema"])["description"] == "path to the report"


@pytest.mark.parametrize(
    "schema",
    [{"$ref": "#/$defs/a", "$defs": {"a": {"$ref": "#/$defs/a"}}}, {"$ref": 5}, True, None, []],
)
def test_circular_and_unusable_schemas_have_no_parameters(schema):
    assert parameters(schema) == {}


@pytest.mark.parametrize(
    "number",
    [
        {"minimum": float("inf")},
        {"minimum": float("nan")},
        {"exclusiveMinimum": int("9" * 4300)},
        {"multipleOf": float("inf")},
    ],
)
@pytest.mark.parametrize("kind", ["integer", "number"])
def test_a_bound_no_argument_could_meet_is_refused(kind, number):
    with pytest.raises(CannotSynthesize):
        synthesize({"type": kind, **number})


@pytest.mark.parametrize("shape", [TEXT, {"anyOf": [TEXT, {"type": "null"}]}])
def test_a_listed_id_does_not_fill_an_optional_identifier(shape):
    schema = {
        "type": "object",
        "properties": {"id": TEXT, "operation_id": shape},
        "required": ["id"],
    }
    planned = plan_probes({"name": "t", "inputSchema": schema}, [{"id": "a"}], {"id": "zz"})
    assert planned[0].arguments == {"id": "zz"}
    named = {"id": "zz", "operation_id": "op"}
    planned = plan_probes({"name": "t", "inputSchema": schema}, [{"id": "a"}], named)
    assert planned[0].arguments == named


@pytest.mark.parametrize("reference", ["#/properties/a/anyOf/0", "#/%24defs/Text"])
def test_a_reference_can_step_into_a_list_or_be_percent_encoded(reference):
    first = {"a": {"anyOf": [TEXT, {"type": "null"}]}, "path": {"$ref": reference}}
    schema = {"type": "object", "properties": first, "$defs": {"Text": TEXT}}
    assert classify_tool(schema)["path"] == ParamClass.PATH


@pytest.mark.parametrize("index", ["2", "-1", "x", "9" * 5000, "\u00b2"])
def test_a_reference_to_a_missing_list_item_names_nothing(index):
    assert local_reference(f"#/anyOf/{index}", {"anyOf": [TEXT, TEXT]}) is None


def test_parameters_sharing_one_large_definition_do_not_multiply_its_size():
    large = {"anyOf": [{"type": "null"}] * 20_000 + [TEXT], **{f"k{n}": n for n in range(5000)}}
    shared = {f"p{n}": {"$ref": "#/$defs/Large"} for n in range(4000)}
    started = time.process_time()
    found = parameters({"type": "object", "properties": shared, "$defs": {"Large": large}})
    assert found["p3999"]["type"] == "string"
    assert time.process_time() - started < 2


def test_a_chain_of_references_is_followed_only_so_far_in_any_order():
    chain = {f"d{n}": {"$ref": f"#/$defs/d{n + 1}"} for n in range(40)} | {"d40": TEXT}
    near, far = {"$ref": "#/$defs/d20"}, {"$ref": "#/$defs/d0"}
    for properties in ({"near": near, "far": far}, {"far": far, "near": near}):
        found = parameters({"properties": properties, "$defs": chain})
        assert found["near"] == TEXT and found["far"] == {}


def test_titles_beside_a_shared_reference_do_not_copy_the_whole_definition():
    large = {**TEXT, "maxLength": 9, **{f"k{n}": n for n in range(10_000)}}
    shared = {f"p{n}": {"$ref": "#/$defs/L", "description": f"d{n}"} for n in range(4000)}
    found = parameters({"type": "object", "properties": shared, "$defs": {"L": large}})
    assert found["p7"] == {**TEXT, "maxLength": 9, "description": "d7"}


# Each fits the schema budget. Read once per parameter, it took from seconds to minutes.
SHARED = {
    "description": {**TEXT, "description": "x " * 60_000},
    "description-list": {**TEXT, "description": [1] * 40_000},
    "types": {"type": ["null"] * 14_000 + ["string"]},
    "reference": {"anyOf": [{"$ref": "#/" + "%61" * 40_000}, TEXT]},
    "default": {**TEXT, "default": "x" * 120_000},
    "default-list": {"type": "array", "default": [1] * 40_000},
    "default-numbers": {"type": "array", "default": [int("9" * 4000)] * 30},
    "default-empty-lists": {"type": "array", "default": [[]] * 30_000},
}


def make_target(**budgets):
    return TargetConfig(
        schema_version="1",
        id="t",
        command=[sys.executable],
        maintainer_owned=True,
        protocol_revision="auto",
        transport="stdio",
        execution="native",
        identity="t@1",
        budgets=budgets,
    )


@pytest.mark.parametrize("shape", SHARED)
def test_planning_reads_what_parameters_share_in_bounded_time(shape, monkeypatch):
    async def unproven(tool, target, kind, reason, arguments, *_):
        return auto.ProbeRecord(kind, reason, arguments, "unproven")

    monkeypatch.setattr(auto, "_checked", unproven)
    names = [f"p{n}" for n in range(2600)]
    schema = {
        "type": "object",
        "properties": {name: {"$ref": "#/$defs/L"} for name in names},
        "required": names,
        "$defs": {"L": SHARED[shape]},
    }
    listed = {"name": "t", "inputSchema": schema}
    started = time.process_time()
    records, note = asyncio.run(auto._plan(listed, make_target(), {}, {}, 0, "/work/root", "s"))
    escape_arguments(listed, {}, "/work/root")
    assert time.process_time() - started < 3
    assert note and "not read" not in note
    # What is planned is recorded, so it must not add up to gigabytes either.
    assert len(records) < 10 and (not records or "default" not in shape)


def test_a_long_chain_of_references_is_looked_up_once():
    # Every name is 1300 letters, spelled as percent codes: 3900 characters to decode for each hop.
    names = [f"{n:02}" + "a" * 1300 for n in range(32)]
    spelled = ["#/$defs/" + "".join(f"%{ord(char):02x}" for char in name) for name in names]
    defs = {name: {"$ref": after} for name, after in zip(names, spelled[1:], strict=False)}
    properties = {f"p{n}": {"$ref": spelled[0]} for n in range(1000)}
    schema = {
        "type": "object",
        "properties": properties,
        "required": [*properties, *["p0"] * 9000],
        "$defs": defs | {names[-1]: TEXT},
    }
    started = time.process_time()
    assert synthesize(schema) == dict.fromkeys(properties, "a")
    assert time.process_time() - started < 3


def test_a_branch_with_an_unusable_reference_is_passed_over():
    assert synthesize({"anyOf": [{"$ref": ["#/x"]}, {"$ref": "#/none"}, TEXT]}) == "a"


def test_null_branches_passed_over_count_towards_the_synthesis_budget():
    assert synthesize({"anyOf": [{"type": "null"}] * 1000 + [TEXT]}) == "a"
    with pytest.raises(CannotSynthesize):
        synthesize({"anyOf": [{"type": "null"}] * 5000 + [TEXT]})


def test_a_listed_value_too_large_to_repeat_costs_only_itself(monkeypatch):
    async def proven(tool, target, kind, reason, arguments, *_):
        return auto.ProbeRecord(kind, reason, arguments, "established")

    monkeypatch.setattr(auto, "_checked", proven)
    schema = {"type": "object", "properties": {"path": TEXT}, "required": ["path"]}
    listed = {"path": "x" * 3_000_000}
    records, note = asyncio.run(
        auto._plan({"name": "t", "inputSchema": schema}, make_target(), {}, listed, 0)
    )
    assert note is None and records[0].arguments == {"path": "a"}


def test_a_huge_listed_path_is_not_copied_for_every_path_parameter():
    listed = {"files": [{"path": "a/" * 1_000_000, "id": "x" * 4097, "name": "n" * 4096}]}
    assert derive_hints("list_files", listed) == {"name": "n" * 4096}


def test_a_refused_hint_is_not_forgotten_when_the_next_attempt_is_too_large(monkeypatch):
    async def refused(tool, target, kind, reason, arguments, *_):
        return auto.ProbeRecord(kind, reason, arguments, "unproven")

    monkeypatch.setattr(auto, "_checked", refused)
    names = [f"path_{n}" for n in range(12)]
    schema = {
        "type": "object",
        "properties": {name: {"$ref": "#/$defs/L"} for name in names},
        "required": names,
        "$defs": {"L": {**TEXT, "default": "x" * 200_000, "maxLength": 3}},
    }
    records, note = asyncio.run(
        auto._plan({"name": "t", "inputSchema": schema}, make_target(), {"path": "/w"}, {}, 0)
    )
    assert records[0].arguments == dict.fromkeys(names, "/w")
    assert note == "the plausible valid input could not be established"


@pytest.mark.parametrize(
    "schema",
    [
        {"type": "object", "properties": {"url": TEXT}},
        {"type": "object", "required": ["url"]},
        {"anyOf": [{"type": "object", "properties": {"url": TEXT}, "required": ["url"]}]},
        {"type": "object", "default": {"url": "http://example.com/"}},
        {"type": "object", "properties": {"id": TEXT}, "required": ["id"]},
        {"type": "object", "properties": {"url": TEXT, "id": {"pattern": "x"}}, "required": ["id"]},
        {"type": "string", "default": "url"},
        {},
        None,
    ],
)
def test_the_canary_network_is_started_exactly_for_tools_that_get_url_probes(schema, monkeypatch):
    async def proven(tool, target, kind, reason, arguments, deadline, token=None):
        return auto.ProbeRecord(kind, reason, arguments, "established", token=token)

    monkeypatch.setattr(auto, "_checked", proven)
    target, listed = make_target(), {"name": "t", "inputSchema": schema}
    records, _ = asyncio.run(auto._plan(listed, target, {}, {}, 0, None, "token"))
    assert auto._takes_url(listed, {}, target.budgets) == any(record.token for record in records)


def test_malformed_required_entries_are_reported_without_starting_a_canary():
    schema = {"type": "object", "properties": {"url": TEXT}, "required": [[]]}
    target, listed = make_target(), {"name": "t", "inputSchema": schema}
    assert not auto._takes_url(listed, {}, target.budgets)
    setup = auto.ScanSetup(schema_version="1")
    trace, calls, *_ = asyncio.run(auto._probe_tool(target, listed, setup, {}, 0))
    assert "malformed" in trace.note
    assert not trace.probes and calls == 0


def test_a_schema_over_its_byte_budget_does_not_start_the_canary_network():
    wanted = tool({**TEXT, "description": "x" * 200}, "url")
    assert auto._takes_url(wanted, {}, make_target().budgets)
    assert not auto._takes_url(wanted, {}, make_target(schema_bytes=200).budgets)


def test_a_schema_over_its_byte_budget_is_not_read_for_planning(monkeypatch):
    target = make_target(schema_bytes=200)
    monkeypatch.setattr(auto, "plan_probes", lambda *_: pytest.fail("the schema was read"))
    listed = tool({**TEXT, "description": "x" * 200})
    records, note = asyncio.run(auto._plan(listed, target, {}, {}, time.monotonic() + 30))
    assert records == [] and note == "the input schema was not read: Schema byte budget exceeded"
