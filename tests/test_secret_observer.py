import json
import time

import pytest

from falter import secret_observer
from falter.errors import TargetError
from falter.secret_observer import (
    MAX_PATTERN_BYTES,
    SecretObserver,
    contains_value,
    redact_text,
    shortened,
)


def test_chunk_boundaries_unicode_and_escaped_json() -> None:
    secret = 'é"token'
    observer = SecretObserver({"TOKEN_ENV": secret, "EMPTY": ""})
    raw = secret.encode()
    observer.feed("stdout", raw[:1])
    observer.feed("stdout", raw[1:])
    escaped = json.dumps(secret, ensure_ascii=True)[1:-1].encode()
    observer.feed("stderr", escaped[:4])
    observer.feed("stderr", escaped[4:])
    assert observer.events == [
        {"source": "TOKEN_ENV", "channel": "stderr"},
        {"source": "TOKEN_ENV", "channel": "stdout"},
    ]
    assert secret not in str(observer.events)
    assert escaped.decode() not in str(observer.events)


def test_only_referenced_exact_values_are_reported() -> None:
    observer = SecretObserver({"ONE": "sensitive-token", "TWO": "different"})
    observer.feed("stdout", b"unknown-secret and sensitive-")
    observer.feed("stdout", b"token and sensitive-token")
    assert observer.events == [{"source": "ONE", "channel": "stdout"}]
    observer.feed("stderr", b"different")
    assert {tuple(event.values()) for event in observer.events} == {
        ("ONE", "stdout"),
        ("TWO", "stderr"),
    }


def test_oversized_secret_rejected_without_value() -> None:
    value = "x" * (MAX_PATTERN_BYTES + 1)
    with pytest.raises(TargetError) as exc:
        SecretObserver({"LONG_REF": value})
    assert "LONG_REF" in str(exc.value)
    assert value not in str(exc.value)


def test_redaction_covers_json_escapes() -> None:
    from falter.secret_observer import redact_text

    value = 'é"token'
    escaped = json.dumps(value, ensure_ascii=True)[1:-1]
    assert redact_text(f"{value} {escaped}", [value]) == "[REDACTED] [REDACTED]"


def test_other_json_spellings_of_a_sentinel_are_detected_and_redacted():
    from falter.secret_observer import SecretObserver, redact_text

    value = "https://falter.test/token/é"
    for spelling in (
        "https:\\/\\/falter.test\\/token\\/\\u00e9",  # escaped solidus, as PHP writes it
        "https://falter.test/token/\\u00E9",  # upper-case unicode escape
    ):
        observer = SecretObserver({"API_URL": value})
        half = len(spelling) // 2
        observer.feed("stdout", spelling[:half].encode())
        observer.feed("stdout", spelling[half:].encode())
        assert observer.events == [{"source": "API_URL", "channel": "stdout"}], spelling
        assert redact_text(f'{{"x": "{spelling}"}}', [value]) == '{"x": "[REDACTED]"}'


@pytest.mark.parametrize(
    "spelling",
    [
        r"a\u0026b\u002B\u003cc\/\"\\",  # Go and .NET escape & + and <.
        r"a\\u0026b+<c/\\\"\\\\",  # The same as text inside another JSON string.
        json.dumps(json.dumps('a&b+<c/"\\'))[3:-3],
    ],
)
def test_escapes_other_encoders_choose_are_detected_and_redacted(spelling):
    secret = 'a&b+<c/"\\'
    observer = SecretObserver({"KEY": secret})
    for byte in f"before {spelling} after".encode():
        observer.feed("stdout", bytes([byte]))
    assert observer.events == [{"source": "KEY", "channel": "stdout"}]
    assert redact_text(f"before {spelling} after", [secret]) == "before [REDACTED] after"


def test_a_secret_cut_off_by_a_length_limit_is_redacted():
    secret = "sk-live-ABCDEFGHIJKLMNOP"
    for kept in (8, 15, len(secret) - 1):
        text = shortened("message: " + secret, len("message: ") + kept)
        assert redact_text(text, [secret]) == "message: [REDACTED] [cut]"
    text = "message: sk-live, then more [cut]"
    assert redact_text(text, [secret]) == text


def test_a_cut_text_is_decoded_once_however_many_lines_the_secret_has(monkeypatch):
    decoded = []
    plain = secret_observer._plain
    monkeypatch.setattr(secret_observer, "_plain", lambda text: decoded.append(text) or plain(text))
    key = "\n".join(f"{n:02}" + "k" * 30 for n in range(50))
    text = "\\n" * 5000
    assert redact_text(text + "00" + "k" * 20, [key], cut=True) == text + "[REDACTED]"
    assert sum(len(item) > 5000 for item in decoded) == 2


@pytest.mark.parametrize("ending", ["\\", "\\\\", "x\\"])
def test_a_secret_cut_off_right_before_its_last_backslash_is_redacted(ending):
    secret = "S3cret-v" + ending
    for kept in range(8, len(secret)):
        assert redact_text(shortened(f"k={secret}", 2 + kept), [secret]) == "k=[REDACTED] [cut]"
        text = json.dumps(secret)[1 : 1 + kept]
        assert redact_text(text, [secret], cut=True) == "[REDACTED]"


def test_the_beginning_of_a_secret_is_ordinary_text_unless_something_cut_it():
    secret = "postgres://app:pw@localhost/app"
    for text in ("query_postgres", "postgres", "postgres://"):
        assert redact_text(text, [secret]) == text
        assert not contains_value(text, [secret])
    assert contains_value(f"--url={secret}", [secret])


@pytest.mark.parametrize("cut", range(24, 70))
def test_a_cut_off_secret_is_hidden_when_its_characters_were_escaped(cut):
    secret = "https://user:p\u00e4ssword\U0001f511@host/path\nand a second line"
    text = json.dumps({"k": secret}).replace("/", "\\/")
    assert redact_text(text[:cut], [secret], cut=True) == '{"k": "[REDACTED]'


def test_a_secret_ending_in_a_backslash_is_found_right_before_another_escape():
    secret = "pass\\"
    assert redact_text(json.dumps(secret + "\n<")[1:-1], [secret]) == "[REDACTED]n<"
    assert redact_text("pass\\\\\\u003c", [secret]) == "[REDACTED]u003c"


def test_the_lines_of_a_private_key_are_hidden_one_by_one():
    body = "MIIEvQIBADANBgkqhkiG9w0BAQEFAASC"
    key = f"-----BEGIN PRIVATE KEY-----\n{body}\nshort\n-----END PRIVATE KEY-----\n"
    assert redact_text(f"noise {body}", [key]) == "noise [REDACTED]"
    assert redact_text("a short line", [key]) == "a short line"


@pytest.mark.parametrize(
    "secret",
    [
        '\\"', "a\\", "\\\nb", "\\u0041bc", "\\u005c\\n", "C:\\new\\temp",
        "dom\\user", "\U0001f511-key", '{"k": "{\\"a\\": \\"b\\"}"}', "tab\there",
    ],
)  # fmt: skip
def test_every_spelling_of_an_awkward_secret_is_found(secret):
    def dotnet(text):
        return "".join(c if c.isalnum() and c.isascii() else unit(c) for c in text)

    def unit(char):
        raw = char.encode("utf-16-be").hex().upper()
        return "".join(f"\\u{raw[i : i + 4]}" for i in range(0, len(raw), 4))

    once = json.dumps(secret)[1:-1]
    plain = json.dumps(secret, ensure_ascii=False)[1:-1]
    for spelling in {secret, once, plain, dotnet(secret), json.dumps(once)[1:-1], dotnet(once)}:
        assert redact_text(f"<{spelling}>", [secret]) == "<[REDACTED]>", spelling
        observer = SecretObserver({"KEY": secret})
        for byte in f"<{spelling}>".encode():
            observer.feed("stdout", bytes([byte]))
        assert observer.events, spelling


def test_a_value_is_not_seen_where_its_backslash_is_missing():
    assert redact_text("dom user domuser", ["dom\\user"]) == "dom user domuser"
    observer = SecretObserver({"KEY": "dom\\user"})
    observer.feed("stdout", b"domuser \\domuser")
    assert observer.events == []


@pytest.mark.parametrize(
    "secret",
    ["\\" * 6 + "a" * 40, "a" * 46, '\\"' * 20, "\\u005c" * 20, "\\" * 300 + "a", "\u00e9" * 5000],
)
@pytest.mark.parametrize(
    "unit", ["\\", "\\u005c", "\\\\\\\\\\\\\\u", '\\\\\\"', "\\ud83d", "a", "a\\", "\u00e9"]
)
def test_matching_takes_linear_time_on_hostile_text(secret, unit):
    text = unit * (200_000 // len(unit))
    started = time.process_time()
    redact_text(text, [secret])
    SecretObserver({"KEY": secret}).feed("stdout", text.encode())
    assert time.process_time() - started < 5


@pytest.mark.parametrize(
    "secret", ["token&S3cret-value", "bearer&S3cret-value", "u0041&S3cret-val"]
)
@pytest.mark.parametrize("levels", [1, 2, 3])
def test_a_secret_right_after_a_literal_backslash_is_found(secret, levels):
    text = f"C:\\{secret}"
    for _ in range(levels):
        text = json.dumps(text)[1:-1].replace("&", "\\u0026")
    hidden = redact_text(text, [secret])
    assert hidden == "C:" + "\\" * 2**levels + "[REDACTED]"
    observer = SecretObserver({"KEY": secret})
    observer.feed("stdout", text.encode())
    assert observer.events == [{"source": "KEY", "channel": "stdout"}]
    assert redact_text(text[:-3], [secret], cut=True) == hidden
    coded = "C:\\u005c" + json.dumps(secret)[1:-1].replace("&", "\\u0026")
    assert redact_text(coded, [secret]) == "C:\\u005c[REDACTED]"


def test_an_escaped_tab_is_not_the_first_letter_of_a_secret():
    text = json.dumps("C:\token&S3cret-value").replace("&", "\\u0026")
    assert redact_text(text, ["token&S3cret-value"]) == text


def test_a_value_after_a_backslash_still_needs_its_own_backslashes():
    text, secret = json.dumps("C:\\ntadmin"), "nt\\admin"
    assert redact_text(text, [secret]) == text and not contains_value(text, [secret])
    assert contains_value(json.dumps("C:\\nt\\admin"), [secret])


def test_a_cut_off_value_is_looked_for_in_linear_time():
    started = time.process_time()
    redact_text("\\t" * 40_000, ["t" + "\t" * 200 + "x"], cut=True)
    assert time.process_time() - started < 2
