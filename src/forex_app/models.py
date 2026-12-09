"""Core data structures. All amounts are Decimal and signed: Dr = +, Cr = -."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from enum import Enum

ZERO = Decimal("0")


def norm(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().casefold()


def is_fx_gain_loss(name: str, configured) -> bool:
    """A configured gain/loss ledger (any capitals or spacing), or one named like 'Foreign Exchange Gain / Loss'."""
    n = norm(name)
    return (n in {norm(c) for c in configured}
            or bool(re.search(r"\b(exchange|forex|fx)\b", n) and re.search(r"gain|loss|fluctuation|difference", n)))


class Status(str, Enum):
    CALCULATE = "CALCULATE"
    EXCLUDED = "EXCLUDED"
    NEEDS_REVIEW = "NEEDS_REVIEW"


@dataclass(frozen=True)
class Entry:
    """One ledger line of a voucher."""
    voucher_date: date
    voucher_no: str
    voucher_type: str
    ugx: Decimal
    fc: Decimal | None = None
    currency: str | None = None
    is_fx_adjustment: bool = False   # gain/loss journals, e.g. last year's reversal
    seq: int = 0                     # extract order, keeps same-day ordering stable
    voucher_id: str = ""             # Tally's own id: journals may share a blank voucher number

    @property
    def is_forex(self) -> bool:
        return self.fc is not None and self.currency is not None


@dataclass
class Ledger:
    name: str
    group: str = ""
    opening_ugx: Decimal = ZERO
    opening_fc: Decimal | None = None
    opening_currency: str | None = None
    entries: list[Entry] = field(default_factory=list)
    tally_closing_ugx: Decimal | None = None
    tally_closing_fc: Decimal | None = None

    def computed_closing_ugx(self) -> Decimal:
        return self.opening_ugx + sum((e.ugx for e in self.entries), ZERO)

    def computed_closing_fc(self) -> Decimal:
        return (self.opening_fc or ZERO) + sum((e.fc for e in self.entries if e.is_forex), ZERO)


@dataclass(frozen=True)
class PriorYear:
    ledger: str
    unrealised: Decimal        # last year's unrealised entry on this ledger (Dr = +)
    reversal_posted: bool


@dataclass(frozen=True)
class ClosingRate:
    currency: str
    rate: Decimal
    rate_date: date
    source: str


@dataclass(frozen=True)
class Override:
    ledger: str
    decision: Status
    currency: str | None
    reason: str


@dataclass(frozen=True)
class BuildUpPart:
    source: str
    voucher_date: date | None
    fc_used: Decimal
    ugx_used: Decimal


@dataclass
class ForexLine:
    ledger: str
    currency: str
    a: Decimal
    b: Decimal
    c: Decimal
    d: Decimal
    e: Decimal
    f: Decimal
    g: Decimal
    h: Decimal
    build_up: list[BuildUpPart] = field(default_factory=list)
    remarks: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class ScopeDecision:
    ledger: str
    status: Status
    reason: str
    currency: str | None = None


@dataclass(frozen=True)
class CheckResult:
    name: str
    passed: bool
    details: str = ""


@dataclass
class Working:
    lines: list[ForexLine]
    decisions: list[ScopeDecision]
    rates: dict[str, ClosingRate]
    rule_version: str
    dataset_hash: str
    ledgers: dict[str, Ledger] = field(default_factory=dict)    # before any gain/loss journal already in Tally
    posted: dict[str, Decimal] = field(default_factory=dict)    # ledger -> amount of those journals
    period_end: date | None = None
    prior: dict[str, "PriorYear"] = field(default_factory=dict)  # last year's unrealised: file + reversals found in Tally


def _s(value: Decimal | None) -> str | None:
    return None if value is None else str(value)


def _dec(value: str | None) -> Decimal | None:
    return None if value is None else Decimal(value)


def ledgers_to_dict(ledgers: dict[str, Ledger]) -> dict:
    return {"ledgers": [
        {
            "name": lg.name, "group": lg.group,
            "opening_ugx": str(lg.opening_ugx), "opening_fc": _s(lg.opening_fc),
            "opening_currency": lg.opening_currency,
            "tally_closing_ugx": _s(lg.tally_closing_ugx), "tally_closing_fc": _s(lg.tally_closing_fc),
            "entries": [
                {"date": e.voucher_date.isoformat(), "no": e.voucher_no, "type": e.voucher_type,
                 "ugx": str(e.ugx), "fc": _s(e.fc), "currency": e.currency,
                 "fx_adj": e.is_fx_adjustment, "seq": e.seq, "vid": e.voucher_id}
                for e in lg.entries
            ],
        }
        for lg in sorted(ledgers.values(), key=lambda x: x.name)
    ]}


def ledgers_from_dict(data: dict) -> dict[str, Ledger]:
    out: dict[str, Ledger] = {}
    for d in data["ledgers"]:
        out[d["name"]] = Ledger(
            name=d["name"], group=d["group"],
            opening_ugx=Decimal(d["opening_ugx"]), opening_fc=_dec(d["opening_fc"]),
            opening_currency=d["opening_currency"],
            tally_closing_ugx=_dec(d["tally_closing_ugx"]), tally_closing_fc=_dec(d["tally_closing_fc"]),
            entries=[Entry(date.fromisoformat(e["date"]), e["no"], e["type"], Decimal(e["ugx"]),
                           _dec(e["fc"]), e["currency"], e["fx_adj"], e["seq"], e.get("vid", "")) for e in d["entries"]],
        )
    return out
