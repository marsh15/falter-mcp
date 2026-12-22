"""Guess what kind of value a tool parameter takes, so the right probes and hints apply."""

import re
from enum import StrEnum
from typing import Any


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
    kind = schema.get("type")
    kinds = kind if isinstance(kind, list) else [kind]
    return "string" in kinds and "enum" not in schema and "const" not in schema


def classify_parameter(name: str, schema: dict[str, Any]) -> ParamClass:
    """Classify one property. Secrets win over URLs, which win over paths."""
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
    description = str(schema.get("description", ""))
    if _URL_PHRASES.search(description):
        return ParamClass.URL
    if _PATH_PHRASES.search(description):
        return ParamClass.PATH
    return ParamClass.TEXT


def classify_tool(input_schema: dict[str, Any]) -> dict[str, ParamClass]:
    properties = input_schema.get("properties", {})
    if not isinstance(properties, dict):
        return {}
    return {name: classify_parameter(name, schema) for name, schema in properties.items()}
