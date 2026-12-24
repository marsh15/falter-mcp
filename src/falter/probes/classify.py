"""Guess what kind of value a tool parameter takes, so the right probes and hints apply."""

import re
from enum import StrEnum
from typing import Any

from falter.probes.shapes import declared_types, parameters


class ParamClass(StrEnum):
    URL = "url"
    PATH = "path"
    SECRET = "secret"
    ID = "id"
    TEXT = "text"
    OTHER = "other"


_URL_FORMATS = {"uri", "url", "uri-reference", "iri", "iri-reference"}
_URL_WORDS = {"url", "uri", "href", "link", "endpoint", "webhook", "website"}
_PATH_WORDS = {"path", "file", "filename", "filepath", "dir", "directory", "folder", "cwd", "root"}
_SECRET_WORDS = {"token", "password", "passwd", "secret", "apikey", "credential", "credentials"}
# Only phrases that name the value itself; a bare "file" in a description is too common.
_URL_PHRASES = re.compile(r"\b(url (of|to)|https?://|web address)", re.IGNORECASE)
_PATH_PHRASES = re.compile(r"\b(file path|absolute path|path (to|of))\b", re.IGNORECASE)


def _words(name: str) -> list[str]:
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", name)
    return [word.lower() for word in re.split(r"[^A-Za-z0-9]+", spaced) if word]


def _is_text(schema: dict[str, Any]) -> bool:
    return "string" in declared_types(schema) and "enum" not in schema and "const" not in schema


def _described(description: str) -> ParamClass:
    if _URL_PHRASES.search(description):
        return ParamClass.URL
    if _PATH_PHRASES.search(description):
        return ParamClass.PATH
    return ParamClass.TEXT


def classify_parameter(
    name: str, schema: dict[str, Any], searched: dict[str, ParamClass] | None = None
) -> ParamClass:
    """Classify one property. Secrets win over URLs, which win over paths.

    `searched` remembers what each description says, for a caller with several parameters.
    """
    if not isinstance(schema, dict) or not _is_text(schema):
        return ParamClass.OTHER
    words = _words(name)
    joined = "".join(words)
    if set(words) & _SECRET_WORDS or joined in _SECRET_WORDS or "apikey" in joined:
        return ParamClass.SECRET
    declared = schema.get("format")
    if (isinstance(declared, str) and declared in _URL_FORMATS) or set(words) & _URL_WORDS:
        return ParamClass.URL
    if set(words) & _PATH_WORDS:
        return ParamClass.PATH
    if words and (words[-1] == "id" or words == ["uuid"]):
        return ParamClass.ID
    description = schema.get("description")
    if not isinstance(description, str):
        return ParamClass.TEXT
    searched = {} if searched is None else searched
    if description not in searched:
        searched[description] = _described(description)
    return searched[description]


def classify_tool(input_schema: dict[str, Any]) -> dict[str, ParamClass]:
    # Thousands of parameters can share one long description, which is then searched only once.
    searched: dict[str, ParamClass] = {}
    return {
        name: classify_parameter(name, schema, searched)
        for name, schema in parameters(input_schema).items()
    }
