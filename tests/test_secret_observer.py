import json

import pytest

from falter.errors import TargetError
from falter.secret_observer import MAX_PATTERN_BYTES, SecretObserver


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
