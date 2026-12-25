"""E20: sharing. Each install writes one report (`report_version: 3`) into a synced folder and reads
everyone else's.

File names (0.2.1): the full report is `<user>@<host>-<install id>.r3` (REPORT_SUFFIX). Beside it sits
`<user>@<host>-<install id>.json`, the same numbers converted to the 0.1.x shape (`legacy_report`),
because 0.1.x and 0.2.0 installs read every `*.json` in the folder and 0.1.x crashes on a v3 body.
This module reads both suffixes; when one install has both, the `.r3` speaks for it. From those reports this module decides who is one person, how old their numbers
are, and who spent what inside a meter's period.

The split is a share of API-rate spend, never a share of the percentage (R-117, R-110): Anthropic
meters an account, not a person, and nobody outside Anthropic knows how its percentage is weighted.
An open 5-hour window is prorated by the time it has run (its cost is what it has spent so far, so
dividing by a full five hours would discount it a second time). Every time from another Mac is
compared as an instant, never as text (R-116). Version numbers compare as numbers (R-118).

A report that cannot be trusted is skipped and named in `notes`; nothing here deletes a file that
belongs to anyone else, and a missing shared folder is an error (R-119)."""
from __future__ import annotations

import errno
import json
import math
import os
import re
import stat
import socket
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from ju import accounts as accounts_mod
from ju import fsutil, ledger_query, timeutil
from ju.config import Config, ConfigError, install_id as config_install_id, user_name as config_user_name
from ju.constants import COLS, REPO_ROOT, REPORT_VERSION, SHARE_MIN_INTERVAL_S, STALE_AFTER_S
from ju.contracts import ERROR_KINDS
from ju.timeutil import parse_iso

DAYS_KEPT = 90
BLOCKS_KEPT = 50
SPLITTABLE_FROM = (0, 1, 22)         # first version that wrote account ids (R-122)
PROJECTS_PER_DAY = 10
WEEK_DAYS = 7
_DAY = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
REPORT_SUFFIX = f".r{REPORT_VERSION}"     # the full report; older readers only glob *.json
LEGACY_SUFFIX = ".json"                   # the 0.1.x-shaped copy, and every report written before 0.2.1
_REQUIRED = ("user", "host", "install_id", "tool_version", "generated", "accounts", "live", "days",
             "blocks", "session_share")


class _Bad(ValueError):
    """A report that fails validation; the text names the field."""


# ---------------------------------------------------------------- versions

def version_tuple(s) -> Tuple[int, ...]:
    """'0.1.100' -> (0, 1, 100). Numbers, never text: "0.1.100" < "0.1.22" as a string and is
    newer as a version. Anything that is not dot-separated whole numbers is a ValueError."""
    if not isinstance(s, str) or not re.fullmatch(r"[0-9]+(\.[0-9]+)+", s):
        raise ValueError(f"not a version number: {s!r}")
    return tuple(int(p) for p in s.split("."))


# ---------------------------------------------------------------- identity of this install's report

def report_id(cfg: Config) -> Tuple[str, str, str]:
    """(your name, this Mac's short host name, the full report's file name, `.r3`). One function, so
    the writer and the feed's `share` block can never disagree about the name."""
    user, host, stem = _stem(cfg)
    return user, host, stem + REPORT_SUFFIX


def legacy_name(cfg: Config) -> str:
    """The file name of this install's 0.1.x-shaped copy: the name 0.1.21 to 0.2.0 wrote."""
    return _stem(cfg)[2] + LEGACY_SUFFIX


def _stem(cfg: Config) -> Tuple[str, str, str]:
    user = config_user_name(cfg)
    host = socket.gethostname().split(".")[0]
    if not host:
        raise ConfigError("This Mac has no host name")
    for label, v in (("user name", user), ("host name", host)):
        if "/" in v or "\x00" in v or v.startswith("."):
            raise ConfigError(f"The {label} {v!r} cannot be part of a file name")
    return user, host, f"{user}@{host}-{config_install_id(cfg)}"


def _tool_version() -> str:
    text = (REPO_ROOT / "VERSION").read_text(encoding="utf-8").strip()
    version_tuple(text)
    return text


# ---------------------------------------------------------------- building my report

def _entry(t: ledger_query.Totals) -> dict:
    return {**{c: getattr(t, c) for c in COLS}, "calls": t.calls, "usd": round(t.cost, 2), "unpriced": t.unpriced}


def _group(rows_: Iterable, key) -> Dict[str, list]:
    out: Dict[str, list] = {}
    for r in rows_:
        out.setdefault(key(r), []).append(r)
    return out


def build_report(conn, cfg: Config, live: dict, pricing, projects: bool, *,
                 session_share: Optional[dict] = None, now: Optional[datetime] = None) -> dict:
    """This install's report (v3). `live` is `{account uuid: account block}` exactly as the feed
    carries it; `session_share` is `{uuid: SessionShare.to_feed()}`. Project names are included only
    when `projects` is true (R-120). Per-account parts are keyed by account uuid; a folder whose
    identity is unknown has no uuid, so it counts in the day totals and nowhere else."""
    now = timeutil.now() if now is None else now
    generated = timeutil.iso(now)                                   # refuses a time with no offset
    if not isinstance(live, dict) or not all(isinstance(v, dict) for v in live.values()):
        raise ValueError("live must be an object of account blocks keyed by account uuid")
    shares = {} if session_share is None else session_share
    if not isinstance(shares, dict):
        raise ValueError("session_share must be an object keyed by account uuid")
    user, host, _ = report_id(cfg)
    install = config_install_id(cfg)

    idents = {k: v for k, v in cfg.identities.items()
              if isinstance(v, dict) and isinstance(v.get("uuid"), str) and isinstance(v.get("email"), str)}
    uuid_of = {k: v["uuid"] for k, v in idents.items()}
    accts = sorted(({"number": accounts_mod.number_for(cfg, k), "email": v["email"], "uuid": v["uuid"]}
                    for k, v in idents.items()), key=lambda a: (a["number"], a["uuid"]))

    since = (now.astimezone().date() - timedelta(days=DAYS_KEPT - 1)).isoformat()
    rows_ = ledger_query.rows(conn, since)

    days = {}
    for day, drows in sorted(_group(rows_, lambda r: r["day"]).items()):
        d = _entry(ledger_query.sum_rows(drows, pricing))
        models = {}
        for m, mrows in sorted(_group(drows, lambda r: r["model"]).items()):
            t = ledger_query.sum_rows(mrows, pricing)
            models[m] = {**_entry(t), "tokens": t.tokens}
        per_acct = {}
        for acct, arows in sorted(_group(drows, lambda r: r["account"]).items()):
            u = uuid_of.get(acct)
            if u is None:
                continue
            t = ledger_query.sum_rows(arows, pricing)
            prev = per_acct.setdefault(u, {"tokens": 0, "usd": 0.0})
            prev["tokens"] += t.tokens
            prev["usd"] = round(prev["usd"] + t.cost, 2)
        proj = {}
        if projects:
            ranked = sorted(((name, ledger_query.sum_rows(prows, pricing))
                             for name, prows in _group(drows, lambda r: ledger_query.project_group(r["project"])).items()),
                            key=lambda kv: (-kv[1].tokens, kv[0]))[:PROJECTS_PER_DAY]
            proj = {n: {"tokens": t.tokens, "usd": round(t.cost, 2)} for n, t in ranked}
        days[day] = {**d, "models": models, "accounts": per_acct, "projects": proj}

    blocks: Dict[str, list] = {}
    for acct, bl in ledger_query.blocks_by_account(rows_).items():
        u = uuid_of.get(acct)
        if u is None:
            continue
        for b in bl:
            t = ledger_query.sum_rows(b.rows, pricing)
            blocks.setdefault(u, []).append({"start": timeutil.iso(b.start), "end": timeutil.iso(b.end),
                                             "tokens": t.tokens, "calls": t.calls, "usd": round(t.cost, 4),
                                             "unpriced": t.unpriced})
    for u in blocks:
        blocks[u] = sorted(blocks[u], key=lambda b: parse_iso(b["start"]))[-BLOCKS_KEPT:]

    report = {"report_version": REPORT_VERSION, "user": user, "host": host, "install_id": install,
              "tool_version": _tool_version(), "generated": generated, "accounts": accts,
              "live": {u: _shareable(u, b) for u, b in live.items()}, "days": days, "blocks": blocks,
              "session_share": json.loads(json.dumps(shares))}
    _validate_v3(report)                                            # what I write is what I would accept
    return report


def _shareable(uuid: str, block: dict) -> dict:
    """An account block as it may leave this Mac: named by its account id, never by a folder path
    (a home path names the login; review-security 2, J's call). The feed keeps the real ones."""
    b = json.loads(json.dumps(block))
    b["key"], b["folders"] = "acct:" + uuid, []
    return b


def write_report(directory, report: dict, cfg: Config) -> Tuple[Path, List[str]]:
    """Write this install's full report (`.r3`) into the shared folder (temp file + rename, so a sync
    client never sees half of it) and remove only this install's older names, `.r3` or `.json`; the
    current `.json` name is left for `write_legacy`. Another person's file, and a file that will not
    parse, is never touched. Returns (path, names removed)."""
    directory = Path(directory)
    user, host, name = report_id(cfg)
    mine = config_install_id(cfg)
    try:
        _validate_v3(report)
    except _Bad as e:
        raise ValueError(f"refusing to write a bad report: {e}") from None
    if (report["user"], report["host"], report["install_id"]) != (user, host, mine):
        raise ValueError("refusing to write a report that is not this install's own")
    if not directory.is_dir():
        raise ConfigError(f"Shared folder {directory} is missing; pass --reports to create it")
    out = directory / name
    body = json.dumps(report, indent=1, sort_keys=True, ensure_ascii=False) + "\n"
    fsutil.write_private(out, body.encode("utf-8"))
    removed = []
    pre_0121 = f"{user}@{host}.json"                                # the pre-0.1.21 name of this same Mac
    keep = {name, legacy_name(cfg)}
    for p in sorted(directory.iterdir(), key=lambda q: q.name):
        if not p.name.endswith((LEGACY_SUFFIX, REPORT_SUFFIX)) or p.name in keep or ".sync-conflict" in p.name:
            continue
        try:
            raw = _read_report(p)
        except _Skip:
            continue
        if not isinstance(raw, dict):
            continue
        theirs = raw.get("install_id")
        if theirs == mine or (p.name == pre_0121 and theirs is None):
            p.unlink()
            removed.append(p.name)
    return out, removed


def write_legacy(directory, report: dict, cfg: Config) -> Path:
    """Write the 0.1.x-shaped copy of this install's report as `<user>@<host>-<id>.json`, temp file +
    rename like the full one. Called after `write_report`, so a failure here never costs the full
    report. Raises ValueError (a report this converter cannot carry) or OSError (the write)."""
    directory = Path(directory)
    user, host, _ = report_id(cfg)
    if (report.get("user"), report.get("host"), report.get("install_id")) != (user, host, config_install_id(cfg)):
        raise ValueError("refusing to write a report that is not this install's own")
    if not directory.is_dir():
        raise ConfigError(f"Shared folder {directory} is missing; pass --reports to create it")
    body = json.dumps(legacy_report(report), indent=1, sort_keys=True, ensure_ascii=False) + "\n"
    out = directory / legacy_name(cfg)
    fsutil.write_private(out, body.encode("utf-8"))
    return out


# ---------------------------------------------------------------- the 0.1.x-shaped copy

_LEGACY_METER = {"session": "five_hour", "weekly": "seven_day"}


def _legacy_meter_name(mid: str) -> str:
    """'session' -> 'five_hour', 'weekly' -> 'seven_day', 'weekly:opus' -> 'seven_day_opus': the names
    0.1.x's meters() gave the same limits, so its labels and its 5-hour/7-day split periods line up."""
    if mid in _LEGACY_METER:
        return _LEGACY_METER[mid]
    if mid.startswith("weekly:"):
        return "seven_day_" + mid[len("weekly:"):]
    return mid.replace(":", "_")


def _local(ts: Optional[str]) -> Optional[str]:
    """Any v3 instant as this Mac's local time with its offset, to the second: the one shape 0.1.x
    wrote and parses with plain `datetime.fromisoformat` on every Python it runs on."""
    return None if ts is None else parse_iso(ts).astimezone().isoformat(timespec="seconds")


def legacy_report(report: dict) -> dict:
    """A v3 report converted to the shape 0.1.22 to 0.1.39 wrote and read: accounts are labels (the
    account email), `account_ids` maps label -> uuid, days/blocks carry `cost`, live meters are keyed by
    label with 0.1.x meter names. Totals are the v3 totals unchanged. Carries no `report_version`, so
    0.2.x readers take it down their pre-v3 path. ValueError when the input is not a valid v3 report or
    the result would not read back."""
    _validate_v3(report)
    user = report["user"]
    labels: Dict[str, str] = {a["uuid"]: a["email"] for a in report["accounts"]}

    def label(u: str) -> str:
        if u in labels:
            return labels[u]
        b = report["live"].get(u) or {}
        return b.get("email") or f"{user} #{b.get('number', '?')}"

    days = {}
    for day, d in sorted(report["days"].items()):
        accts: Dict[str, dict] = {}
        for u, x in sorted(d["accounts"].items()):
            o = accts.setdefault(label(u), {"tokens": 0, "cost": 0.0})
            o["tokens"] += x["tokens"]
            o["cost"] = round(o["cost"] + x["usd"], 2)
        models = {m: {**{c: x.get(c, 0) for c in COLS}, "tokens": x.get("tokens", sum(x.get(c, 0) for c in COLS)),
                      "calls": x.get("calls", 0), "cost": x.get("usd", 0)}
                  for m, x in sorted(d["models"].items())}
        days[day] = {**{c: d[c] for c in COLS}, "calls": d["calls"], "cost": d["usd"], "unpriced": d["unpriced"],
                     "models": models, "accounts": accts,
                     "projects": {n: {"tokens": x["tokens"], "cost": x["usd"]} for n, x in d["projects"].items()}}

    blocks: Dict[str, list] = {}
    for u, bl in sorted(report["blocks"].items()):
        rows_ = [{"start": _local(b["start"]), "end": _local(b["end"]), "tokens": b.get("tokens", 0),
                  "calls": b.get("calls", 0), "cost": b["usd"]} for b in bl]
        lab = label(u)
        blocks[lab] = sorted(blocks.get(lab, []) + rows_, key=lambda b: parse_iso(b["start"]))[-BLOCKS_KEPT:]

    live = {}
    for u, b in sorted(report["live"].items()):
        ms = [{"name": _legacy_meter_name(m["id"]), "pct": float(m["pct"]), "resets_at": _local(m.get("resets_at")),
               "forecast": None} for m in b["meters"]]
        reads = [parse_iso(m["read_at"]) for m in b["meters"]]
        err = b.get("error")
        lab = label(u)
        live[lab] = {"fetched": timeutil.iso(max(reads)) if reads else None, "stale": bool(err and ms),
                     "error": err["text"] if err else None, "warning": b.get("warning"),
                     "account": {"id": u, "email": lab}, "meters": ms}

    out = {"user": user, "host": report["host"], "install_id": report["install_id"],
           "tool_version": report["tool_version"], "generated": _local(report["generated"]),
           "accounts": sorted({label(a["uuid"]) for a in report["accounts"]}),
           "account_ids": {label(a["uuid"]): a["uuid"] for a in report["accounts"]},
           "live": live, "days": days, "blocks": blocks}
    _check_legacy(out)
    return out


def _check_legacy(out: dict) -> None:
    """What 0.1.x's dashboard and menu bar index without a guard, checked before the file is written,
    and the copy must read back through this module's own pre-v3 path."""
    if "report_version" in out:
        raise _Bad("legacy copy must not carry report_version")
    if not all(isinstance(a, str) for a in out["accounts"]):
        raise _Bad("legacy copy: accounts must be labels")
    for lab, lv in out["live"].items():
        if not (isinstance(lab, str) and isinstance(lv, dict) and isinstance(lv.get("meters"), list)):
            raise _Bad("legacy copy: live must be label -> {meters: [...]}")
        for m in lv["meters"]:
            if not (isinstance(m.get("name"), str) and _is_real(m.get("pct"))):
                raise _Bad("legacy copy: a meter needs a name and a pct")
    for day, d in out["days"].items():
        if not _is_num(d.get("cost")):
            raise _Bad(f"legacy copy: {day} cost must be a number")
    _parse_report("legacy copy", json.loads(json.dumps(out)))


def should_rewrite(last_written: Optional[datetime], changed: bool, now: datetime) -> bool:
    """Rewrite my report when its data changed and at least 300 s have passed since the last write,
    so a running peer's numbers stay under 15 minutes old on other Macs (R-114)."""
    timeutil.iso(now)
    if not changed:
        return False
    if last_written is None:
        return True
    return (now - last_written).total_seconds() >= SHARE_MIN_INTERVAL_S


# ---------------------------------------------------------------- reading everyone's reports

@dataclass
class Report:
    user: str
    host: str
    install_id: Optional[str]            # None only for a pre-0.1.21 file
    tool_version: str
    generated: datetime
    accounts: List[dict]
    live: dict
    days: Dict[str, dict]
    blocks: Dict[str, List[dict]]
    session_share: dict
    legacy: bool                          # written before report_version 3: no account ids, never split
    name: str

    @property
    def key(self) -> str:
        return self.install_id or f"{self.user}@{self.host}"

    @property
    def uuids(self) -> frozenset:
        return frozenset(a["uuid"] for a in self.accounts)


def _is_num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v >= 0


def _is_int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v >= 0


def _need_str(raw: dict, k: str) -> str:
    v = raw.get(k)
    if not isinstance(v, str) or not v.strip():
        raise _Bad(f"{k} must be text")
    return v


def _check_time(label: str, v) -> datetime:
    try:
        return parse_iso(v)
    except ValueError as e:
        raise _Bad(f"{label}: {e}") from None


def _check_day(day: str, d) -> None:
    if not _DAY.match(day) or not isinstance(d, dict):
        raise _Bad(f"days: {day!r} is not a day entry")
    try:
        date.fromisoformat(day)
    except ValueError:
        raise _Bad(f"days: {day!r} is not a date") from None
    for c in COLS + ("calls", "unpriced"):
        if not _is_int(d.get(c)):
            raise _Bad(f"days: {day} {c} must be a whole number")
    if not _is_num(d.get("usd")):
        raise _Bad(f"days: {day} usd must be a number")
    for k in ("models", "accounts", "projects"):
        if not isinstance(d.get(k), dict):
            raise _Bad(f"days: {day} {k} must be an object")
    for mid, x in d["models"].items():
        if not (isinstance(x, dict) and all(_is_int(x.get(c, 0)) for c in COLS + ("tokens", "calls"))
                and _is_num(x.get("usd", 0))):
            raise _Bad(f"days: {day} model {mid!r} is not a model entry")
    for k in ("accounts", "projects"):
        for name, x in d[k].items():
            if not (isinstance(x, dict) and _is_int(x.get("tokens")) and _is_num(x.get("usd"))):
                raise _Bad(f"days: {day} {k} {name!r} needs whole-number tokens and a usd number")


def _check_block(u: str, b) -> None:
    if not isinstance(b, dict):
        raise _Bad(f"blocks: {u} holds something that is not a window")
    start = _check_time("blocks start", b.get("start"))
    end = _check_time("blocks end", b.get("end"))
    if end <= start:
        raise _Bad("blocks: a window ends before it starts")
    if not _is_num(b.get("usd")):
        raise _Bad("blocks: usd must be a number")


PACE_STATES = frozenset({"green", "amber", "red"})
PCT_MAX = 101.0


def _is_real(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _opt_time(label: str, v) -> None:
    if v is not None:
        _check_time(label, v)


def _str_list(label: str, v) -> None:
    if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
        raise _Bad(f"{label} must be a list of text")


def _check_share_feed(label: str, ss) -> None:
    """SessionShare.to_feed(): {current, last, median7: number|null, list [{start, pct}], as_of}."""
    if not isinstance(ss, dict):
        raise _Bad(f"{label} must be an object")
    for k in ("current", "last", "median7"):
        if ss.get(k) is not None and not _is_real(ss[k]):
            raise _Bad(f"{label} {k} must be a number")
    if not isinstance(ss.get("list"), list):
        raise _Bad(f"{label} list must be a list")
    for item in ss["list"]:
        if not isinstance(item, dict) or (item.get("pct") is not None and not _is_real(item["pct"])):
            raise _Bad(f"{label} list holds something that is not a session")
        _check_time(f"{label} start", item.get("start"))
    _check_time(f"{label} as_of", ss.get("as_of"))


def _check_meter_block(label: str, m) -> None:
    """One feed §1.7 meter. Everything the page and the app read from it has its type checked, and
    pace.state is one of the closed set: a report is someone else's file."""
    if not isinstance(m, dict):
        raise _Bad(f"{label} holds something that is not a meter")
    for k in ("id", "name", "source"):
        if not isinstance(m.get(k), str):
            raise _Bad(f"{label} {k} must be text")
    if not (_is_num(m.get("pct")) and m["pct"] <= PCT_MAX):
        raise _Bad(f"{label} pct must be a number from 0 to {PCT_MAX:g}")
    _check_time(f"{label} read_at", m.get("read_at"))
    _opt_time(f"{label} resets_at", m.get("resets_at"))
    if not _is_int(m.get("period_s")) or not isinstance(m.get("disagree"), bool):
        raise _Bad(f"{label} period_s or disagree is the wrong type")
    p = m.get("pace")
    if not isinstance(p, dict):
        raise _Bad(f"{label} pace must be an object")
    if not _is_real(p.get("e")) or (p.get("landing") is not None and not _is_real(p["landing"])):
        raise _Bad(f"{label} pace e and landing must be numbers")
    if p.get("state") is not None and p["state"] not in PACE_STATES:
        raise _Bad(f"{label} pace state must be green, amber, red or null")
    if not isinstance(p.get("forecast"), bool) or not isinstance(p.get("reset_due"), bool) \
            or not isinstance(p.get("words"), str):
        raise _Bad(f"{label} pace forecast, reset_due or words is the wrong type")
    _opt_time(f"{label} pace runs_out", p.get("runs_out"))
    sp = m.get("split")
    if sp is not None:
        if not isinstance(sp, dict) or not isinstance(sp.get("parts"), list):
            raise _Bad(f"{label} split must be an object with parts")
        _check_time(f"{label} split period_start", sp.get("period_start"))
        for part in sp["parts"]:
            if not (isinstance(part, dict) and isinstance(part.get("user"), str)
                    and isinstance(part.get("install_id"), str) and _is_num(part.get("usd"))
                    and _is_num(part.get("share"))):
                raise _Bad(f"{label} split holds something that is not a part")


def _check_live_block(u: str, b) -> None:
    """One account block of `live` (the feed §1.7 account shape), keyed by its own uuid."""
    label = f"live {u}"
    if not isinstance(b, dict):
        raise _Bad(f"{label} must be an object")
    if b.get("uuid") != u:
        raise _Bad(f"{label} uuid does not match its key")
    if not isinstance(b.get("key"), str) or not _is_int(b.get("number")):
        raise _Bad(f"{label} key or number is the wrong type")
    for k in ("email", "warning"):
        if b.get(k) is not None and not isinstance(b[k], str):
            raise _Bad(f"{label} {k} must be text")
    _str_list(f"{label} folders", b.get("folders"))
    _str_list(f"{label} flags", b.get("flags"))
    _str_list(f"{label} missing_people", b.get("missing_people"))
    _opt_time(f"{label} weekly_reset", b.get("weekly_reset"))
    if not isinstance(b.get("no_session_meter"), bool):
        raise _Bad(f"{label} no_session_meter must be true or false")
    err = b.get("error")
    if err is not None:
        if not (isinstance(err, dict) and err.get("kind") in ERROR_KINDS and isinstance(err.get("text"), str)):
            raise _Bad(f"{label} error must name a known kind and carry text")
        _opt_time(f"{label} error until", err.get("until"))
    if not isinstance(b.get("meters"), list):
        raise _Bad(f"{label} meters must be a list")
    for m in b["meters"]:
        _check_meter_block(f"{label} meter", m)
    if b.get("session_share") is not None:
        _check_share_feed(f"{label} session_share", b["session_share"])


def _validate_v3(raw) -> None:
    if not isinstance(raw, dict):
        raise _Bad("not a report object")
    v = raw.get("report_version")
    if not _is_int(v):
        raise _Bad("report_version must be a whole number")
    if v != REPORT_VERSION:
        raise _Bad(f"report_version {v} is {'newer' if v > REPORT_VERSION else 'older'} than this jusage reads ({REPORT_VERSION})")
    missing = [k for k in _REQUIRED if k not in raw]
    if missing:
        raise _Bad(f"missing {', '.join(missing)}")
    for k in ("user", "host", "install_id"):
        _need_str(raw, k)
    try:
        version_tuple(raw["tool_version"])
    except ValueError as e:
        raise _Bad(f"tool_version: {e}") from None
    _check_time("generated", raw["generated"])
    if not isinstance(raw["accounts"], list):
        raise _Bad("accounts must be a list")
    for a in raw["accounts"]:
        if not (isinstance(a, dict) and all(isinstance(a.get(k), str) and a[k] for k in ("email", "uuid"))
                and _is_int(a.get("number"))):
            raise _Bad("accounts: each needs number, email and uuid")
    if not isinstance(raw["live"], dict):
        raise _Bad("live must be an object of account blocks")
    for u, b in raw["live"].items():
        _check_live_block(u, b)
    if not isinstance(raw["days"], dict):
        raise _Bad("days must be an object keyed by day")
    for day, d in raw["days"].items():
        _check_day(day, d)
    if not isinstance(raw["blocks"], dict):
        raise _Bad("blocks must be an object keyed by account id")
    for u, bl in raw["blocks"].items():
        if not isinstance(bl, list):
            raise _Bad(f"blocks: {u} must be a list")
        for b in bl:
            _check_block(u, b)
    if not isinstance(raw["session_share"], dict):
        raise _Bad("session_share must be an object")
    for u, ss in raw["session_share"].items():
        _check_share_feed(f"session_share {u}", ss)


def _legacy_days(days) -> Dict[str, dict]:
    if not isinstance(days, dict):
        raise _Bad("days must be an object keyed by day")
    out = {}
    for day, a in days.items():
        if not _DAY.match(day) or not isinstance(a, dict):
            raise _Bad(f"days: {day!r} is not a day entry")
        for c in COLS + ("calls",):
            if not _is_int(a.get(c, 0)):
                raise _Bad(f"days: {day} {c} must be a whole number")
        if not _is_num(a.get("cost", 0)):
            raise _Bad(f"days: {day} cost must be a number")
        out[day] = {**{c: a.get(c, 0) for c in COLS}, "calls": a.get("calls", 0), "usd": a.get("cost", 0),
                    "unpriced": a["unpriced"] if _is_int(a.get("unpriced")) else 0,
                    "models": {}, "accounts": {}, "projects": {}}
    return out


def _parse_report(name: str, raw) -> Report:
    if not isinstance(raw, dict):
        raise _Bad("not a report object")
    if "report_version" in raw:
        _validate_v3(raw)
        return Report(raw["user"], raw["host"], raw["install_id"], raw["tool_version"],
                      parse_iso(raw["generated"]), raw["accounts"], raw["live"], raw["days"], raw["blocks"],
                      raw["session_share"], False, name)
    # a report from before report_version existed: no account ids, so it can be counted but never split
    missing = [k for k in ("user", "host", "days") if k not in raw]
    if missing:
        raise _Bad(f"not a jusage report (missing {', '.join(missing)})")
    _need_str(raw, "user")
    _need_str(raw, "host")
    try:
        version_tuple(raw.get("tool_version"))
    except ValueError:
        raise _Bad("not a jusage report (no readable tool_version)") from None
    gen = _check_time("generated", raw.get("generated"))
    inst = raw.get("install_id")
    inst = inst if isinstance(inst, str) and inst else None
    days = _legacy_days(raw["days"])
    accounts, blocks = _label_accounts(raw) if version_tuple(raw["tool_version"]) >= SPLITTABLE_FROM else ([], {})
    return Report(raw["user"], raw["host"], inst, raw["tool_version"], gen, accounts, {}, days, blocks, {},
                  not accounts, name)


def _label_accounts(raw: dict) -> Tuple[List[dict], Dict[str, List[dict]]]:
    """A 0.1.22+ report before report_version: its blocks are keyed by account label (the email,
    else '<user> #n') and `account_ids` maps label -> claude.ai uuid. A label with a uuid is mapped
    onto the v3 shape (uuid-keyed blocks, `cost` -> `usd`); a label without one cannot be matched to
    anyone's account and is dropped. No label mapped at all -> ([], {}): the report stays legacy."""
    ids = raw.get("account_ids")
    ids = {k: v for k, v in ids.items() if isinstance(k, str) and isinstance(v, str) and v} if isinstance(ids, dict) else {}
    raw_blocks = raw.get("blocks", {})
    if not isinstance(raw_blocks, dict):
        raise _Bad("blocks must be an object keyed by account label")
    blocks: Dict[str, List[dict]] = {}
    for label, bl in raw_blocks.items():
        if not isinstance(bl, list):
            raise _Bad(f"blocks: {label} must be a list")
        mapped = []
        for b in bl:
            if not isinstance(b, dict):
                raise _Bad(f"blocks: {label} holds something that is not a window")
            start, end = _check_time("blocks start", b.get("start")), _check_time("blocks end", b.get("end"))
            if end <= start or not _is_num(b.get("cost", 0)):
                raise _Bad("blocks: a window is out of order or its cost is not a number")
            mapped.append({"start": b["start"], "end": b["end"], "tokens": b.get("tokens", 0) if _is_int(b.get("tokens", 0)) else 0,
                           "calls": b.get("calls", 0) if _is_int(b.get("calls", 0)) else 0, "usd": b.get("cost", 0)})
        if label in ids:
            blocks.setdefault(ids[label], []).extend(mapped)
    accounts = [{"number": i + 1, "email": label if "@" in label else "", "uuid": u}
                for i, (label, u) in enumerate(sorted(ids.items()))]
    return accounts, blocks


REPORT_MAX_BYTES = 2_000_000        # a real report is tens of kB; anything this big is not one


class _Skip(Exception):
    """A file in the shared folder that is not read; the text says why."""


def _read_report(p: Path):
    """One shared-folder file's JSON. Never follows a symlink (a synced link can point at any local
    file), never reads more than REPORT_MAX_BYTES, and treats every parse failure, RecursionError
    included, as this one file's problem."""
    try:
        fd = os.open(p, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as e:
        raise _Skip("not a regular file" if e.errno == errno.ELOOP else f"unreadable ({type(e).__name__})") from None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise _Skip("not a regular file")
        if st.st_size > REPORT_MAX_BYTES:
            raise _Skip(f"larger than {REPORT_MAX_BYTES} bytes")
        with os.fdopen(fd, "rb", closefd=False) as f:
            data = f.read(REPORT_MAX_BYTES + 1)
    except OSError as e:
        raise _Skip(f"unreadable ({type(e).__name__})") from None
    finally:
        os.close(fd)
    if len(data) > REPORT_MAX_BYTES:
        raise _Skip(f"larger than {REPORT_MAX_BYTES} bytes")
    try:
        return json.loads(data.decode("utf-8"))
    except (ValueError, RecursionError) as e:
        raise _Skip(f"unreadable ({type(e).__name__})") from None


def load_reports(directory, own_install: Optional[str]) -> Tuple[List[Report], List[str]]:
    """Every usable report in the shared folder except this install's own (its data comes from the
    ledger; own_install=None keeps it, for the dashboard, which shows everyone), and a note for each
    file skipped. Half-synced `.tmp` files, `.sync-conflict` copies,
    unreadable files, other versions and bad shapes are skipped with the file named (R-115, R-129).
    Two files for one install (a rename, a reinstall) keep the newer `generated` instant, compared
    as instants (R-116); the older is ignored, never deleted: it is theirs. A full v3 report always
    beats a pre-v3 body for the same install, whatever their instants: that is the `.r3` + `.json`
    pair a 0.2.1 install writes, one person counted once, and it is not worth a note."""
    directory = Path(directory)
    if not directory.is_dir():
        raise ConfigError(f"Shared folder {directory} is missing; pass --reports to create it")
    notes: List[str] = []
    best: Dict[str, Report] = {}
    full: Dict[str, bool] = {}
    for p in sorted(directory.iterdir(), key=lambda q: q.name):
        name = p.name
        if name.endswith(".tmp"):
            notes.append(f"skipped {name}: half-synced temp file")
            continue
        if ".sync-conflict" in name:
            notes.append(f"skipped {name}: sync-conflict copy")
            continue
        if not name.endswith((LEGACY_SUFFIX, REPORT_SUFFIX)):
            continue
        try:
            raw = _read_report(p)
        except _Skip as e:
            notes.append(f"skipped {name}: {e}")
            continue
        try:
            rep = _parse_report(name, raw)
        except _Bad as e:
            notes.append(f"skipped {name}: {e}")
            continue
        if rep.install_id == own_install:
            continue
        prev = best.get(rep.key)
        is_full = "report_version" in raw
        if prev is None:
            best[rep.key], full[rep.key] = rep, is_full
        elif is_full != full[rep.key]:
            if is_full:
                best[rep.key], full[rep.key] = rep, is_full
        elif rep.generated > prev.generated:
            notes.append(f"ignoring {prev.name}: {rep.name} is newer for the same install")
            best[rep.key] = rep
        else:
            notes.append(f"ignoring {rep.name}: {prev.name} is newer for the same install")
    return sorted(best.values(), key=lambda r: r.name), notes


# ---------------------------------------------------------------- people

@dataclass
class Person:
    user: str
    reports: List[Report]                 # newest first; the newest speaks for the person
    legacy: bool
    uuids: frozenset
    today: dict
    week: dict
    accounts: List[dict]                  # account blocks, `runs_out` removed: a forecast is mine to make

    @property
    def install_ids(self) -> List[str]:
        return sorted(r.key for r in self.reports)

    @property
    def install_id(self) -> str:
        return self.reports[0].key

    @property
    def host(self) -> str:
        return self.reports[0].host

    @property
    def generated(self) -> datetime:
        return self.reports[0].generated

    def is_stale(self, now: datetime) -> bool:
        """Greys 15 minutes after the report's `generated` instant (R-121): the one staleness rule."""
        return (now - self.generated).total_seconds() >= STALE_AFTER_S

    def to_feed(self) -> dict:
        return {"install_id": self.install_id, "user": self.user, "host": self.host,
                "generated": timeutil.iso(self.generated), "today": self.today, "week": self.week,
                "accounts": self.accounts}


RUNS_OUT_PEER_TEXT = "At this pace you hit the limit before the reset."


def _strip_runs_out(block: dict) -> dict:
    """A peer's forecast is theirs to time (the runs-out clock is never shown for someone else's
    meter), so `runs_out` goes, and words that held its `{runs_out}` placeholder say it without one."""
    b = json.loads(json.dumps(block))
    for m in b.get("meters") or []:
        if isinstance(m, dict) and isinstance(m.get("pace"), dict):
            m["pace"].pop("runs_out", None)
            if "{runs_out}" in str(m["pace"].get("words", "")):
                m["pace"]["words"] = RUNS_OUT_PEER_TEXT
    return b


def _span(reports: Sequence[Report], lo: str, hi: str) -> dict:
    tokens = calls = unpriced = 0
    usd = 0.0
    for r in reports:
        for day, a in r.days.items():
            if lo <= day <= hi:
                tokens += sum(a[c] for c in COLS)
                calls += a["calls"]
                unpriced += a["unpriced"]
                usd += a["usd"]
    return {"tokens": tokens, "usd": round(usd, 2), "calls": calls, "unpriced": unpriced}


def people(reports: Sequence[Report], now: datetime) -> List[Person]:
    """Group reports into people. The same user name AND a shared account uuid is one person across
    Macs (R-123); a name alone never merges, and a legacy report (no uuid) stands alone. Sorted by
    name, then newest report."""
    timeutil.iso(now)
    parent = list(range(len(reports)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i, a in enumerate(reports):
        for j in range(i):
            b = reports[j]
            if not a.legacy and not b.legacy and a.user == b.user and a.uuids & b.uuids:
                parent[find(i)] = find(j)
    groups: Dict[int, List[Report]] = {}
    for i, r in enumerate(reports):
        groups.setdefault(find(i), []).append(r)

    today = now.astimezone().date()
    hi = today.isoformat()
    lo = (today - timedelta(days=WEEK_DAYS - 1)).isoformat()
    out = []
    for members in groups.values():
        members = sorted(members, key=lambda r: (-r.generated.timestamp(), r.name))
        merged: Dict[str, dict] = {}
        for r in members:                                   # newest report first: it wins an account
            for u, block in r.live.items():
                merged.setdefault(u, _strip_runs_out(block))
        accts = [merged[u] for u in sorted(merged, key=lambda u: (
            merged[u]["number"] if _is_int(merged[u].get("number")) else 10 ** 9, u))]
        out.append(Person(members[0].user, members, all(r.legacy for r in members),
                          frozenset().union(*(r.uuids for r in members)), _span(members, hi, hi),
                          _span(members, lo, hi), accts))
    return sorted(out, key=lambda p: (p.user.casefold(), -p.generated.timestamp(), p.install_id))


# ---------------------------------------------------------------- the split

@dataclass(frozen=True)
class Part:
    user: str
    install_id: str
    usd: float
    share: float


@dataclass(frozen=True)
class Split:
    period_start: datetime
    parts: List[Part]                     # biggest spend first
    missing: List[str]
    silent: Dict[str, datetime] = field(default_factory=dict)

    def to_feed(self) -> dict:
        return {"period_start": timeutil.iso(self.period_start),
                "parts": [{"user": p.user, "install_id": p.install_id, "usd": p.usd, "share": p.share}
                          for p in self.parts]}


@dataclass(frozen=True)
class ReporterSpend:
    user: str
    install_id: str
    host: str
    covered_until: datetime
    usd: float


def spend_in(blocks: Iterable[dict], start: datetime, end: datetime) -> float:
    cost = 0.0
    for b in blocks:
        b0, b1 = parse_iso(b["start"]), parse_iso(b["end"])
        measured = parse_iso(b["measured_to"]) if "measured_to" in b else end
        overlap = (min(end, b1) - max(start, b0)).total_seconds()
        span = (min(measured, b1) - b0).total_seconds()
        if overlap > 0 and span > 0:
            cost += b["usd"] * overlap / span
    return cost


def period_of(meter, now: datetime) -> Optional[Tuple[datetime, datetime]]:
    timeutil.iso(now)
    if meter.resets_at is None:
        return None
    return meter.resets_at - timedelta(seconds=meter.period_s), min(now, meter.resets_at)


def period_spend(meter, account_uuid: str, own_windows: Sequence[dict], reports: Sequence[Report],
                 now: datetime, *, me: Tuple[str, str]) -> List[ReporterSpend]:
    period = period_of(meter, now)
    if period is None:
        return []
    start, end = period
    own_user, own_install = me
    out = [ReporterSpend(own_user, own_install, socket.gethostname().split(".")[0], now,
                         spend_in(own_windows, start, end))]
    for r in sorted(reports, key=lambda r: (-r.generated.timestamp(), r.name)):
        if r.legacy or account_uuid not in r.blocks:
            continue
        out.append(ReporterSpend(r.user, r.key, r.host, r.generated, spend_in(r.blocks[account_uuid], start, end)))
    return out


def meter_split(meter, account_uuid: str, own_windows: Sequence[dict], reports: Sequence[Report],
                now: datetime, *, me: Tuple[str, str]) -> Optional[Split]:
    period = period_of(meter, now)
    if period is None:
        return None
    start = period[0]
    spend: Dict[str, float] = {}
    install: Dict[str, str] = {}
    for r in period_spend(meter, account_uuid, own_windows, reports, now, me=me):
        spend[r.user] = spend.get(r.user, 0.0) + r.usd
        install.setdefault(r.user, r.install_id)
    missing = {r.user for r in reports if r.legacy}
    newest: Dict[str, datetime] = {}
    for r in reports:
        if not r.legacy and r.user != me[0]:
            newest[r.user] = max(newest.get(r.user, r.generated), r.generated)
    on_account = {r.user for r in reports if account_uuid in r.uuids}
    silent = {u: at for u, at in newest.items() if u in on_account and at < start}
    spend = {u: c for u, c in spend.items() if c > 0}
    total = sum(spend.values())
    parts = [Part(u, install[u], round(c, 2), round(c / total, 4)) for u, c in spend.items()]
    parts.sort(key=lambda p: (-p.usd, p.user))
    if not parts and not missing and not silent:
        return None
    return Split(start, parts, sorted(missing), silent)
