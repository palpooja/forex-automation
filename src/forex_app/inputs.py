"""Loads the CSV inputs (closing rates, prior-year unrealised, reviewer overrides)
with strict validation - a bad file stops the run."""
from __future__ import annotations

import csv
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

from forex_app.models import ClosingRate, Override, PriorYear, Status


def _rows(path: Path, required: set[str]) -> list[dict[str, str]]:
    with open(path, newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        missing = required - set(reader.fieldnames or [])
        if missing:
            raise ValueError(f"{path.name}: missing columns {sorted(missing)}")
        rows = []
        for row in reader:
            clean = {k: (v or "").strip() for k, v in row.items() if k is not None and not isinstance(v, list)}
            if any(clean.values()):
                rows.append(clean)
        return rows


def _dec(value: str, where: str) -> Decimal:
    try:
        return Decimal(value.replace(",", ""))
    except InvalidOperation:
        raise ValueError(f"{where}: {value!r} is not a number") from None


def _bool(value: str, where: str) -> bool:
    v = value.lower()
    if v in ("yes", "y", "true", "1"):
        return True
    if v in ("no", "n", "false", "0"):
        return False
    raise ValueError(f"{where}: expected yes/no, got {value!r}")


def load_rates(path: Path | None) -> dict[str, ClosingRate]:
    if path is None:
        raise ValueError("A closing rates file is required")
    rates: dict[str, ClosingRate] = {}
    for i, r in enumerate(_rows(path, {"currency", "rate", "rate_date", "source"}), start=2):
        where = f"{path.name} line {i}"
        ccy = r["currency"].upper()
        if len(ccy) != 3 or not ccy.isalpha():
            raise ValueError(f"{where}: bad currency code {ccy!r}")
        if ccy in rates:
            raise ValueError(f"{where}: duplicate rate for {ccy}")
        rate = _dec(r["rate"], where)
        if rate <= 0:
            raise ValueError(f"{where}: rate must be positive")
        if not r["source"]:
            raise ValueError(f"{where}: source is required (where the rate came from)")
        try:
            rate_date = date.fromisoformat(r["rate_date"])
        except ValueError:
            raise ValueError(f"{where}: rate_date {r['rate_date']!r} must be YYYY-MM-DD") from None
        rates[ccy] = ClosingRate(ccy, rate, rate_date, r["source"])
    if not rates:
        raise ValueError(f"{path.name}: no rates found")
    return rates


def load_prior(path: Path | None) -> dict[str, PriorYear]:
    if path is None:
        return {}
    prior: dict[str, PriorYear] = {}
    for i, r in enumerate(_rows(path, {"ledger", "ly_unrealised", "reversal_posted"}), start=2):
        where = f"{path.name} line {i}"
        if r["ledger"] in prior:
            raise ValueError(f"{where}: duplicate ledger {r['ledger']!r}")
        prior[r["ledger"]] = PriorYear(r["ledger"], _dec(r["ly_unrealised"], where),
                                       _bool(r["reversal_posted"], where))
    return prior


def load_overrides(path: Path | None) -> dict[str, Override]:
    if path is None:
        return {}
    choices = {"CALCULATE": Status.CALCULATE, "EXCLUDE": Status.EXCLUDED, "EXCLUDED": Status.EXCLUDED}
    overrides: dict[str, Override] = {}
    for i, r in enumerate(_rows(path, {"ledger", "decision", "currency", "reason"}), start=2):
        where = f"{path.name} line {i}"
        if r["ledger"] in overrides:
            raise ValueError(f"{where}: duplicate ledger {r['ledger']!r}")
        decision = choices.get(r["decision"].upper())
        if decision is None:
            raise ValueError(f"{where}: decision must be CALCULATE or EXCLUDE")
        if not r["reason"]:
            raise ValueError(f"{where}: a reason is required for every override")
        overrides[r["ledger"]] = Override(r["ledger"], decision, r["currency"].upper() or None, r["reason"])
    return overrides
