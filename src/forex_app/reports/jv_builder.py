"""Builds the three journals: reversal of last year's unrealised entry, realised
and unrealised gain/loss. Each line is rounded to whole shillings (UGX has no
minor unit); the gain/loss ledger takes the balancing figure so every journal
balances exactly. The app never posts: after G4 it writes a Tally import file."""
from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from xml.sax.saxutils import escape

from forex_app.models import ZERO, Ledger, PriorYear, Working
from forex_app.security.integrity import canonical_hash

WHOLE = Decimal("1")


@dataclass(frozen=True)
class JournalLine:
    ledger: str
    amount: Decimal   # Dr = +, Cr = -


@dataclass(frozen=True)
class Journal:
    voucher_date: date
    narration: str
    lines: tuple[JournalLine, ...]


def round_ugx(value: Decimal) -> Decimal:
    return value.quantize(WHOLE, rounding=ROUND_HALF_UP)


def _balanced(vdate: date, narration: str, lines: list[JournalLine], counter_ledger: str) -> Journal | None:
    rounded = [JournalLine(ln.ledger, round_ugx(ln.amount)) for ln in lines]
    rounded = [ln for ln in rounded if ln.amount != 0]
    if not rounded:
        return None
    total = sum((ln.amount for ln in rounded), ZERO)
    if total != 0:
        rounded.append(JournalLine(counter_ledger, -total))
    return Journal(vdate, narration, tuple(rounded))


def build_journals(working: Working, prior: dict[str, PriorYear], from_date: date, to_date: date,
                   realised_ledger: str, unrealised_ledger: str, tag: str = "") -> list[Journal]:
    reversal = _balanced(
        from_date, f"{tag}Reversal of last year's unrealised exchange gain/loss",
        [JournalLine(p.ledger, -p.unrealised) for p in prior.values() if not p.reversal_posted],
        unrealised_ledger)
    realised = _balanced(
        to_date, f"{tag}Realised exchange gain/loss for the year ended {to_date:%d-%m-%Y}",
        [JournalLine(ln.ledger, ln.e) for ln in working.lines], realised_ledger)
    unrealised = _balanced(
        to_date, f"{tag}Unrealised exchange gain/loss at {to_date:%d-%m-%Y}",
        [JournalLine(ln.ledger, ln.h) for ln in working.lines], unrealised_ledger)
    return [j for j in (reversal, realised, unrealised) if j is not None]


def journals_fingerprint(journals: list[Journal]) -> str:
    return canonical_hash([[j.voucher_date.isoformat(), j.narration,
                            [[ln.ledger, str(ln.amount)] for ln in j.lines]] for j in journals])


def expected_balances(ledgers: dict[str, Ledger], journals: list[Journal]) -> dict[str, Decimal]:
    """Balance each touched ledger must show in Tally after the journals are imported."""
    expected: dict[str, Decimal] = {}
    for j in journals:
        for ln in j.lines:
            if ln.ledger not in expected:
                lg = ledgers.get(ln.ledger)
                expected[ln.ledger] = lg.tally_closing_ugx if lg and lg.tally_closing_ugx is not None else ZERO
            expected[ln.ledger] += ln.amount
    return expected


def write_journals_csv(journals: list[Journal], path: Path) -> None:
    with open(path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(["journal", "date", "ledger", "debit", "credit", "narration"])
        for number, j in enumerate(journals, start=1):
            for ln in j.lines:
                writer.writerow([number, j.voucher_date.isoformat(), ln.ledger,
                                 ln.amount if ln.amount > 0 else "", -ln.amount if ln.amount < 0 else "",
                                 j.narration])


def _attr(value: str) -> str:
    return escape(value, {'"': "&quot;"})


def to_tally_xml(journals: list[Journal], company: str, voucher_type: str, debit_is_negative: bool = True) -> str:
    out = ["<ENVELOPE><HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER><BODY><IMPORTDATA>",
           "<REQUESTDESC><REPORTNAME>Vouchers</REPORTNAME><STATICVARIABLES>",
           f"<SVCURRENTCOMPANY>{escape(company)}</SVCURRENTCOMPANY></STATICVARIABLES></REQUESTDESC>",
           "<REQUESTDATA>"]
    for j in journals:
        out.append('<TALLYMESSAGE xmlns:UDF="TallyUDF">')
        out.append(f'<VOUCHER VCHTYPE="{_attr(voucher_type)}" ACTION="Create">')
        out.append(f"<DATE>{j.voucher_date:%Y%m%d}</DATE>"
                   f"<VOUCHERTYPENAME>{escape(voucher_type)}</VOUCHERTYPENAME>"
                   f"<NARRATION>{escape(j.narration)}</NARRATION>")
        for ln in j.lines:
            tally_amount = -ln.amount if debit_is_negative else ln.amount
            out.append("<ALLLEDGERENTRIES.LIST>"
                       f"<LEDGERNAME>{escape(ln.ledger)}</LEDGERNAME>"
                       f"<ISDEEMEDPOSITIVE>{'Yes' if ln.amount > 0 else 'No'}</ISDEEMEDPOSITIVE>"
                       f"<AMOUNT>{tally_amount:.2f}</AMOUNT>"
                       "</ALLLEDGERENTRIES.LIST>")
        out.append("</VOUCHER></TALLYMESSAGE>")
    out.append("</REQUESTDATA></IMPORTDATA></BODY></ENVELOPE>")
    return "\n".join(out)
