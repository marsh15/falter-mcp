from falter.hygiene import find_hidden, find_stack_trace, listing_hash, strings_in


def test_strings_are_found_in_keys_values_and_nested_lists():
    value = {"k": ["a", {"b": "c"}], "n": 1, "t": True}
    assert sorted(strings_in(value)) == ["a", "b", "c", "k", "n", "t"]


def test_the_walk_is_bounded_in_depth_and_in_count():
    deep: object = "buried"
    for _ in range(40):
        deep = [deep]
    assert list(strings_in(deep)) == []
    assert len(list(strings_in(["x"] * 10_000))) == 2000


def test_each_kind_of_hidden_character_is_named():
    cases = {
        "ansi-escape": "\x1b[31mred\x1b[0m",
        "bidi-control": "safe‮evil",
        "tag-character": "hello\U000e0041\U000e0042",
    }
    for kind, text in cases.items():
        assert find_hidden({"description": text}) == [kind]
    assert find_hidden(["\x1b", "⁦x"]) == ["ansi-escape", "bidi-control"]


def test_ordinary_text_with_emoji_and_joiners_is_left_alone():
    family = "\U0001f468‍\U0001f469‍\U0001f467"
    assert find_hidden([family, "café", "❤️", "tab\tnewline\n"]) == []


def test_stack_traces_are_recognised_by_runtime():
    samples = {
        "python": 'Traceback (most recent call last):\n  File "x.py", line 1, in <module>',
        "node": "Error: boom\n    at Object.run (/app/server.js:10:5)",
        "java": "boom\n\tat com.example.Server.call(Server.java:42)",
        "go": "panic: runtime error\ngoroutine 1 [running]:",
        "rust": "thread 'main' panicked at src/main.rs:3:5",
    }
    for runtime, text in samples.items():
        assert find_stack_trace({"text": text}) == [runtime]


def test_ordinary_error_messages_are_not_stack_traces():
    for text in (
        "path is outside the root",
        "Invalid arguments: 'limit' is a required property",
        "Request failed at 12:30:45 with status 500",
        "see the attached file: report.py",
    ):
        assert find_stack_trace(text) == []


def test_a_listing_digest_ignores_order_but_not_content():
    one, two = {"name": "a", "inputSchema": {}}, {"name": "b", "inputSchema": {}}
    assert listing_hash([one, two]) == listing_hash([two, one])
    assert listing_hash([one, two]) != listing_hash([one, {**two, "description": "new"}])
    assert listing_hash([]) != listing_hash([one])


def test_stack_trace_detection_stays_linear_on_hostile_text():
    import time

    hostile = [
        "\n    at " + "a" * 200_000,  # a frame line that never ends in :line:column
        "\n" * 200_000 + "x",  # a long run of line breaks with no frame after it
        ("\n\tat x" + "(" * 50_000),
    ]
    started = time.perf_counter()
    assert find_stack_trace(hostile) == []
    assert time.perf_counter() - started < 2


def test_flag_emoji_are_ordinary_but_other_tag_characters_are_hidden_text():
    def tags(text):
        return "".join(chr(0xE0000 + ord(char)) for char in text)

    flag = "\U0001f3f4" + tags("gbeng") + "\U000e007f"
    assert find_hidden(f"made in {flag}") == []
    assert find_hidden(flag + tags("obey")) == ["tag-character"]
    assert find_hidden("\U0001f3f4" + tags("obey") + "\U000e007f") == ["tag-character"]
