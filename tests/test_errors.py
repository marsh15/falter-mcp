"""What an error message may repeat of the input that caused it."""

import time

from pydantic import TypeAdapter, ValidationError

from falter.errors import describe


def test_input_quoted_in_a_copied_validation_error_is_left_out():
    secret = "x, input_type=str] sk-live-SECRET"  # Looks like the end of the quote.
    try:
        TypeAdapter(list[int]).validate_python([secret, 1, secret])
    except ValidationError as exc:
        copied = describe(RuntimeError(f"Invalid reply: {exc}\nsecond line"))
    assert "SECRET" not in copied and "input_type" not in copied
    assert copied.startswith("Invalid reply: 2 validation errors") and "second line" in copied
    assert "unable to parse string as an integer" in copied


def test_ordinary_messages_are_unchanged():
    for message in ("plain", "[type=x] only", ", input_type=x] [type=y", "a\n\nb\n", ""):
        assert describe(RuntimeError(message)) == message


def test_a_hostile_message_is_described_in_linear_time():
    started = time.process_time()
    for unit in ("[type=, input_type=", "[type=", ", input_type=", "[type=, input_type=x]\n"):
        describe(RuntimeError(unit * 100_000))
    assert time.process_time() - started < 2
