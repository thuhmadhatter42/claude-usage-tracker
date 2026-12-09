from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Tuple

from ju import fsutil
from ju.constants import COLS
from ju.contracts import JusageError
from ju.timeutil import parse_iso

FORMAT = "jusage-agent-export"
VERSION = 1
MAX_BYTES = 2 * 1024 * 1024
LABEL_MAX = 16
KINDS = ("judge", "probe", "responder", "handed")
ERROR_KINDS = ("missing", "unreadable", "bad_format", "version")
_TOP = ("format", "version", "source", "label", "host", "generated", "covers_from", "spans")
_SPAN = ("account", "kind", "model", "start", "end") + COLS
_SOURCE = re.compile(r"[a-z0-9-]{1,32}")


class AgentExportError(JusageError):
    def __init__(self, kind: str, text: str):
        super().__init__(text)
        self.kind = kind
        self.text = text


@dataclass(frozen=True)
class Span:
    account: str
    kind: str
    model: str
    start: datetime
    end: datetime
    input: int
    cache_5m: int
    cache_1h: int
    cache_read: int
    output: int

    def row(self) -> dict:
        return {"model": self.model, **{c: getattr(self, c) for c in COLS}}


@dataclass(frozen=True)
class AgentExport:
    source: str
    label: str
    host: str
    generated: datetime
    covers_from: datetime
    spans: Tuple[Span, ...]


def _bad(field: str, why: str) -> AgentExportError:
    return AgentExportError("bad_format", f"{field}: {why}")


def _text(field: str, v) -> str:
    if not isinstance(v, str) or not v:
        raise _bad(field, "must be text")
    return v


def _time(field: str, v) -> datetime:
    try:
        return parse_iso(v)
    except ValueError:
        raise _bad(field, "must be an ISO time with an offset") from None


def _count(field: str, v) -> int:
    if not isinstance(v, int) or isinstance(v, bool) or v < 0:
        raise _bad(field, "must be a whole number, 0 or more")
    return v


def _keys(field: str, obj: dict, expected: Tuple[str, ...]) -> None:
    for k in expected:
        if k not in obj:
            raise _bad(f"{field}{k}" if field else k, "missing")
    for k in obj:
        if k not in expected:
            raise _bad(f"{field}{k}" if field else k, "not part of the format")


def _span(i: int, raw) -> Span:
    at = f"spans[{i}]"
    if not isinstance(raw, dict):
        raise _bad(at, "must be an object")
    _keys(at + ".", raw, _SPAN)
    kind = raw["kind"]
    if kind not in KINDS:
        raise _bad(f"{at}.kind", f"must be one of {', '.join(KINDS)}")
    start, end = _time(f"{at}.start", raw["start"]), _time(f"{at}.end", raw["end"])
    if end <= start:
        raise _bad(f"{at}.end", "must be after start")
    return Span(_text(f"{at}.account", raw["account"]), kind, _text(f"{at}.model", raw["model"]), start, end,
                **{c: _count(f"{at}.{c}", raw[c]) for c in COLS})


def read(path) -> AgentExport:
    path = Path(path)
    try:
        size = path.stat().st_size
    except FileNotFoundError:
        raise AgentExportError("missing", f"{path} does not exist") from None
    except OSError as e:
        raise AgentExportError("unreadable", f"{path}: {e.strerror}") from None
    if size > MAX_BYTES:
        raise AgentExportError("unreadable", f"{path} is larger than 2 MB")
    try:
        raw = fsutil.read_json(path)
    except fsutil.CorruptFile as e:
        raise AgentExportError("unreadable", str(e)) from None
    except OSError as e:
        raise AgentExportError("unreadable", f"{path}: {e.strerror}") from None
    if raw.get("format") != FORMAT:
        raise _bad("format", f"must be {FORMAT}")
    version = raw.get("version")
    if isinstance(version, bool) or version != VERSION:
        raise AgentExportError("version", f"export version {version!r}; this jusage reads {VERSION}")
    _keys("", raw, _TOP)
    source = raw["source"]
    if not isinstance(source, str) or not _SOURCE.fullmatch(source):
        raise _bad("source", "must be 1 to 32 characters of a-z, 0-9 and -")
    label = raw["label"]
    if not isinstance(label, str) or not 1 <= len(label) <= LABEL_MAX or "\n" in label or "\r" in label:
        raise _bad("label", f"must be 1 to {LABEL_MAX} characters on one line")
    spans = raw["spans"]
    if not isinstance(spans, list):
        raise _bad("spans", "must be a list")
    return AgentExport(source, label, _text("host", raw["host"]), _time("generated", raw["generated"]),
                       _time("covers_from", raw["covers_from"]), tuple(_span(i, s) for i, s in enumerate(spans)))
