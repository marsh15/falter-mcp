"""Execution errors shared without importing transport or SDK implementations."""

from pydantic import ValidationError


class TargetError(Exception):
    """A target or its transport failed."""


class BudgetExceeded(TargetError):
    """A configured execution budget was exceeded."""


class RequestDeadlineExceeded(BudgetExceeded):
    """A request received no answer within its allotted time."""


class SandboxError(Exception):
    """Docker is missing, stopped, or could not build or run what was asked."""


def _without_input(line: str) -> str:
    """A line without the `[type=..., input_value=..., input_type=...]` Pydantic ends it with.

    The SDK copies such lines into errors of its own. The text can also be all the server's, so
    this only searches, in linear time, and takes the last `input_type`: the quoted input could
    contain that word too.
    """
    start = line.find("[type=")
    kind = line.rfind(", input_type=")
    if start < 0 or kind < start:
        return line
    end = line.find("]", kind)
    return line[:start].removesuffix(" ") + (line[end + 1 :] if end >= 0 else "")


def describe(exc: BaseException) -> str:
    """The message of an error, without the input Pydantic would quote in it.

    Pydantic shortens that input in the middle, so a secret in it no longer matches anything a
    redactor could look for, although most of it is still there.
    """
    if not isinstance(exc, ValidationError):
        return "\n".join(map(_without_input, str(exc).split("\n")))
    count = exc.error_count()
    lines = [f"{count} validation error{'' if count == 1 else 's'} for {exc.title}"]
    for error in exc.errors(include_url=False, include_context=False, include_input=False):
        place = ".".join(map(str, error["loc"]))
        lines.append(f"{place}: {error['msg']}" if place else error["msg"])
    return "\n".join(lines)
