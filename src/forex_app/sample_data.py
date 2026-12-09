"""Worked example used by `demo` and the tests.
FY 1 Jul 2025 - 30 Jun 2026, USD closing rate 3,670. Amounts: Dr = +, Cr = -."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from forex_app.models import ClosingRate, Entry, Ledger, PriorYear
from forex_app.tally.parser import VoucherSummary

D = Decimal

_LEDGERS = [  # name, group, opening UGX, opening FC (None = UGX opening)
    ("ABC Ltd", "Sundry Debtors", "3700000", "1000"),
    ("XYZ Inc", "Sundry Creditors", "-10800000", "-3000"),
    ("Stanbic USD A/c", "Bank Accounts", "36000000", "10000"),
    ("Mixed Traders Ltd", "Sundry Debtors", "0", None),
    ("New Supplier Ltd", "Sundry Creditors", "0", None),
    ("Export Sales", "Sales Accounts", "0", None),
    ("Import Purchases", "Purchase Accounts", "0", None),
    ("Realised Exchange Gain/Loss", "Indirect Incomes", "0", None),
    ("Unrealised Exchange Gain/Loss", "Indirect Incomes", "0", None),
]

_VOUCHERS = [  # date, number, type, [(ledger, UGX, FC or None)]
    ("2025-08-05", "PUR-001", "Purchase", [("XYZ Inc", "-7280000", "-2000"), ("Import Purchases", "7280000", "2000")]),
    ("2025-09-10", "SAL-001", "Sales", [("ABC Ltd", "18250000", "5000"), ("Export Sales", "-18250000", "-5000")]),
    ("2025-10-02", "SAL-002", "Sales", [("Mixed Traders Ltd", "3650000", "1000"), ("Export Sales", "-3650000", "-1000")]),
    ("2025-10-20", "SAL-003", "Sales", [("Mixed Traders Ltd", "500000", None), ("Export Sales", "-500000", None)]),
    ("2025-11-15", "RCT-001", "Receipt", [("Stanbic USD A/c", "14720000", "4000"), ("ABC Ltd", "-14720000", "-4000")]),
    ("2025-12-01", "PMT-001", "Payment", [("XYZ Inc", "11100000", "3000"), ("Stanbic USD A/c", "-11100000", "-3000")]),
    ("2026-02-14", "PUR-002", "Purchase", [("New Supplier Ltd", "-5535000", "-1500"), ("Import Purchases", "5535000", "1500")]),
    ("2026-03-20", "SAL-004", "Sales", [("ABC Ltd", "7440000", "2000"), ("Export Sales", "-7440000", "-2000")]),
]


@dataclass
class DemoDataset:
    company: str
    start: date
    end: date
    ledgers: dict[str, Ledger]
    vouchers: list[VoucherSummary]
    rates: dict[str, ClosingRate]
    prior: dict[str, PriorYear]


def demo_dataset() -> DemoDataset:
    ledgers: dict[str, Ledger] = {}
    for name, group, op_ugx, op_fc in _LEDGERS:
        ledgers[name] = Ledger(name=name, group=group, opening_ugx=D(op_ugx),
                               opening_fc=D(op_fc) if op_fc is not None else None,
                               opening_currency="USD" if op_fc is not None else None)
    vouchers, seq = [], 0
    for vdate, vno, vtype, lines in _VOUCHERS:
        day, total = date.fromisoformat(vdate), D("0")
        for ledger, ugx, fc in lines:
            seq += 1
            ledgers[ledger].entries.append(Entry(day, vno, vtype, D(ugx), D(fc) if fc is not None else None,
                                                 "USD" if fc is not None else None, False, seq))
            total += D(ugx)
        vouchers.append(VoucherSummary(day, vno, vtype, total, len(lines)))
    for lg in ledgers.values():
        lg.tally_closing_ugx = lg.computed_closing_ugx()
        if lg.opening_currency or (lg.entries and all(e.is_forex for e in lg.entries)):
            lg.tally_closing_fc = lg.computed_closing_fc()
    rates = {"USD": ClosingRate("USD", D("3670"), date(2026, 6, 30), "URA published rate - DEMO value")}
    prior = {"XYZ Inc": PriorYear("XYZ Inc", D("-60000"), False)}
    return DemoDataset("Demo Exports (U) Ltd", date(2025, 7, 1), date(2026, 6, 30), ledgers, vouchers, rates, prior)
