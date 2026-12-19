from falter.probes.chain import derive_hints
from falter.probes.classify import ParamClass, classify_parameter, classify_tool
from falter.probes.escape import escape_arguments, path_parameter
from falter.probes.plan import apply_hints, plan_probes, qualified_hints

STRING = {"type": "string"}


def test_names_and_formats_decide_the_class():
    uri = {"type": "string", "format": "uri"}
    cases = [
        ("url", STRING, ParamClass.URL),
        ("targetUrl", STRING, ParamClass.URL),
        ("callback_uri", STRING, ParamClass.URL),
        ("anything", uri, ParamClass.URL),
        ("path", STRING, ParamClass.PATH),
        ("filePath", STRING, ParamClass.PATH),
        ("output_dir", STRING, ParamClass.PATH),
        ("api_key", STRING, ParamClass.SECRET),
        ("apiKey", STRING, ParamClass.SECRET),
        ("password", STRING, ParamClass.SECRET),
        ("user_id", STRING, ParamClass.ID),
        ("uuid", STRING, ParamClass.ID),
        ("query", STRING, ParamClass.TEXT),
        ("content", STRING, ParamClass.TEXT),
    ]
    for name, schema, expected in cases:
        assert classify_parameter(name, schema) == expected, name


def test_secrets_beat_urls_and_urls_beat_paths():
    assert classify_parameter("token_url", STRING) == ParamClass.SECRET
    assert classify_parameter("file_url", STRING) == ParamClass.URL


def test_only_plain_strings_get_a_class():
    for schema in (
        {"type": "integer"},
        {"type": "array"},
        {"type": "string", "enum": ["a", "b"]},
        {"type": "string", "const": "x"},
        {},
    ):
        assert classify_parameter("path", schema) == ParamClass.OTHER


def test_descriptions_help_only_when_they_name_the_value():
    assert (
        classify_parameter("target", {"type": "string", "description": "URL of the page"})
        == ParamClass.URL
    )
    assert (
        classify_parameter("where", {"type": "string", "description": "Absolute path to save"})
        == ParamClass.PATH
    )
    # Mentioning a file is not the same as being one.
    assert (
        classify_parameter(
            "content", {"type": "string", "description": "Text to write to the file"}
        )
        == ParamClass.TEXT
    )


def test_classify_tool_covers_every_property():
    schema = {"properties": {"path": STRING, "limit": {"type": "integer"}}}
    assert classify_tool(schema) == {"path": ParamClass.PATH, "limit": ParamClass.OTHER}
    assert classify_tool({"properties": []}) == {}


TOOL = {
    "name": "read_file",
    "inputSchema": {
        "type": "object",
        "properties": {
            "path": STRING,
            "limit": {"type": "integer", "minimum": 1, "maximum": 50},
            "note": {"type": "string", "minLength": 2, "maxLength": 5},
        },
        "required": ["path"],
        "additionalProperties": False,
    },
}


def kinds(probes):
    return [probe.kind for probe in probes]


def test_a_tool_gets_one_valid_call_then_rejections_then_boundaries():
    probes = plan_probes(TOOL, [{"path": "x", "limit": 3, "note": "ab"}], {})
    assert kinds(probes) == [
        "valid",
        "missing-required",
        "wrong-type",
        "extra-property",
        "boundary-min",
        "boundary-max",
    ]
    assert probes[1].arguments == {"limit": 3, "note": "ab"}
    assert probes[2].arguments["path"] == 12345
    assert probes[3].arguments["__falter_unexpected_property__"] is None
    assert probes[4].arguments["limit"] == 1
    assert probes[5].arguments["limit"] == 50


def test_extra_property_is_planned_only_when_extras_are_forbidden():
    loose = {**TOOL, "inputSchema": {**TOOL["inputSchema"], "additionalProperties": True}}
    assert "extra-property" not in kinds(plan_probes(loose, [{"path": "x"}], {}))


def test_without_a_plausible_valid_input_a_tool_with_required_fields_is_not_probed():
    assert plan_probes(TOOL, [], {}) == []
    assert kinds(plan_probes({"name": "ping", "inputSchema": {"type": "object"}}, [], {})) == [
        "valid"
    ]


def test_recipe_hints_replace_guessed_values_by_name_or_class():
    schema = TOOL["inputSchema"]
    assert (
        apply_hints({"path": "zzz"}, schema, {"path": "root/a.txt"})["path"] == "/work/root/a.txt"
    )
    assert apply_hints({"path": "zzz"}, schema, {"path": "/work/x"})["path"] == "/work/x"
    named = apply_hints({"limit": 3}, schema, {"limit": 7})
    assert named["limit"] == 7


def test_hints_of_the_wrong_type_are_ignored():
    schema = TOOL["inputSchema"]
    assert apply_hints({"limit": 3}, schema, {"limit": "seven"})["limit"] == 3
    assert apply_hints({"path": "x"}, schema, {"path": 5})["path"] == "x"


def test_huge_string_bounds_are_not_turned_into_huge_strings():
    tool = {
        "name": "t",
        "inputSchema": {
            "type": "object",
            "properties": {"text": {"type": "string", "maxLength": 10_000_000}},
        },
    }
    assert kinds(plan_probes(tool, [{"text": "a"}], {})) == ["valid", "wrong-type"]


def test_identical_probes_are_not_repeated():
    tool = {
        "name": "t",
        "inputSchema": {
            "type": "object",
            "properties": {"n": {"type": "integer", "minimum": 5, "maximum": 5}},
        },
    }
    assert kinds(plan_probes(tool, [{"n": 5}], {})).count("boundary-min") == 0


def test_listings_provide_hints_for_later_calls():
    result = {"items": [{"id": "abc", "name": "first"}, {"id": "def"}]}
    assert derive_hints("list_records", result) == {"id": "abc", "name": "first"}
    assert derive_hints("search_files", [{"path": "/work/a.txt"}]) == {"path": "/work/a.txt"}
    assert derive_hints("list_resources", {"resources": [{"uri": "file:///a"}]}) == {
        "uri": "file:///a",
        "url": "file:///a",
    }


def test_only_listing_tools_and_plain_values_supply_hints():
    assert derive_hints("write_file", {"items": [{"id": "abc"}]}) == {}
    assert derive_hints("delete_record", [{"id": 1}]) == {}
    assert derive_hints("list_x", {"items": []}) == {}
    assert derive_hints("list_x", {"items": [{"id": True, "path": {"a": 1}}]}) == {}
    assert derive_hints("list_x", "not a structure") == {}


LOOSE = {"name": "read_file", "inputSchema": {"$schema": "http://json-schema.org/draft-07/schema#"}}


def test_a_qualified_hint_names_a_parameter_a_loose_schema_does_not():
    hints = {"read_file.path": "root/a.txt", "write_file.path": "x", "path": "generic"}
    assert qualified_hints(LOOSE, hints) == {"path": "/work/root/a.txt"}
    plan = plan_probes(LOOSE, [{}], hints)
    assert plan[0].kind == "valid" and plan[0].arguments["path"] == "/work/root/a.txt"


def test_a_qualified_path_hint_is_made_absolute_like_every_other_path_hint():
    hints = {"read_file.path": "root/a.txt", "read_file.limit": 5, "t.path": "/work/x"}
    # A loose schema declares nothing, so any parameter the operator names is allowed.
    assert qualified_hints(LOOSE, hints) == {"path": "/work/root/a.txt", "limit": 5}
    other = {"name": "t", "inputSchema": {"$schema": "x"}}
    assert qualified_hints(other, hints) == {"path": "/work/x"}  # already absolute, left alone
    assert qualified_hints({**other, "name": "read_file"}, {"read_file.limit": 5}) == {"limit": 5}


def test_a_qualified_hint_is_dropped_when_it_would_add_an_undeclared_parameter():
    strict = {
        "name": "read_file",
        "inputSchema": {
            "type": "object",
            "properties": {"path": STRING},
            "additionalProperties": False,
        },
    }
    hints = {"read_file.path": "a", "read_file.encoding": "utf-8", "other.path": "b"}
    assert qualified_hints(strict, hints) == {"path": "/work/a"}
    assert qualified_hints({"name": "t", "inputSchema": {"type": "object"}}, {"t.": "x"}) == {}


def test_the_path_parameter_of_a_loose_tool_is_found_from_the_call_being_sent():
    assert path_parameter(LOOSE) is None
    assert path_parameter(LOOSE, {"path": "/work/root/a.txt", "limit": 3}) == "path"
    assert path_parameter(LOOSE, {"path": 5}) is None
    assert path_parameter(LOOSE, {"content": "x"}) is None
    pairs = escape_arguments(LOOSE, {"path": "/work/root/a.txt"}, "/work/root")
    assert pairs and all(arguments["path"] == item.path for item, arguments in pairs)


def test_a_string_bound_written_as_a_float_is_capped_like_an_integer_one():
    # 1e12 arrives from JSON as a float; it must not become a terabyte-long argument.
    for huge in (1e12, 10_000_000.0, float("inf"), float("nan"), 2.5, -1.0):
        tool = {
            "name": "t",
            "inputSchema": {
                "type": "object",
                "properties": {"text": {"type": "string", "minLength": huge, "maxLength": huge}},
            },
        }
        assert kinds(plan_probes(tool, [{"text": "a"}], {})) == ["valid", "wrong-type"], huge
    tool = {
        "name": "t",
        "inputSchema": {
            "type": "object",
            "properties": {"text": {"type": "string", "maxLength": 4.0}},
        },
    }
    boundary = [p for p in plan_probes(tool, [{"text": "a"}], {}) if p.kind == "boundary-max"]
    assert boundary[0].arguments == {"text": "aaaa"}
