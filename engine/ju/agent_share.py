from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import List, Optional, Sequence

from ju import agent_export, ledger_query, share
from ju import pricing as pricing_mod
from ju.timeutil import iso

SHARE_METERS = ("session", "weekly")
POINT_DIGITS = 2
USD_DIGITS = 2


@dataclass(frozen=True)
class AgentShare:
    source: str
    points: float
    usd: float
    total_usd: float
    as_of: datetime


def _windows(export: agent_export.AgentExport, account_uuid: str, pricing: pricing_mod.Pricing) -> List[dict]:
    return [{"start": iso(s.start), "end": iso(s.end), "measured_to": iso(s.end),
             "usd": ledger_query.sum_rows([s.row()], pricing).cost}
            for s in export.spans if s.account == account_uuid]


def meter_share(meter, account_uuid: str, export: agent_export.AgentExport,
                reporters: Sequence[share.ReporterSpend], pricing: pricing_mod.Pricing,
                now: datetime) -> Optional[AgentShare]:
    if meter.id not in SHARE_METERS:
        return None
    period = share.period_of(meter, now)
    if period is None or meter.resets_at <= now:
        return None
    start, end = period
    if export.covers_from > start:
        return None
    windows = _windows(export, account_uuid, pricing)
    spent = share.spend_in(windows, start, end)
    if spent <= 0:
        return None
    host = max((r for r in reporters if r.host == export.host), key=lambda r: r.covered_until, default=None)
    others = sum(r.usd for r in reporters if r is not host)
    if host is None:
        total = others + spent
    else:
        cut = min(max(host.covered_until, start), end)
        total = others + max(host.usd, share.spend_in(windows, start, cut)) + share.spend_in(windows, cut, end)
    return AgentShare(export.source, round(meter.pct * spent / total, POINT_DIGITS), round(spent, USD_DIGITS),
                      round(total, USD_DIGITS), export.generated)
