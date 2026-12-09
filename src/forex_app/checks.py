"""Completeness and integrity checks. Any failure stops the run (fail closed)."""
from __future__ import annotations

from typing import Iterable

from forex_app.models import ZERO, CheckResult, Ledger


class ChecksFailed(RuntimeError):
    def __init__(self, results: list[CheckResult]):
        self.results = results
        failed = "; ".join(f"{r.name}: {r.details}" for r in results if not r.passed)
        super().__init__(f"Checks failed: {failed}")


def voucher_balance_check(vouchers) -> CheckResult:
    bad = [f"{v.voucher_type} {v.voucher_no} ({v.voucher_date})" for v in vouchers if v.total_ugx != 0]
    return CheckResult("Every voucher balances (Dr = Cr)", not bad,
                       f"{len(vouchers)} vouchers checked" if not bad else "Unbalanced: " + ", ".join(bad[:20]))


def closing_balance_check(ledgers: dict[str, Ledger], names: Iterable[str]) -> CheckResult:
    names = list(names)
    bad = []
    for name in names:
        lg = ledgers.get(name)
        if lg is None:
            continue
        if lg.computed_closing_ugx() != (lg.tally_closing_ugx or ZERO):
            bad.append(f"{name}: UGX {lg.computed_closing_ugx()} vs Tally {lg.tally_closing_ugx}")
        if lg.tally_closing_fc is not None and lg.computed_closing_fc() != lg.tally_closing_fc:
            bad.append(f"{name}: FC {lg.computed_closing_fc()} vs Tally {lg.tally_closing_fc}")
    return CheckResult("Opening + entries = Tally closing (UGX and FC)", not bad,
                       f"{len(names)} ledgers checked" if not bad else "; ".join(bad[:20]))


def forex_ledgers(ledgers: dict[str, Ledger]) -> list[str]:
    return sorted(n for n, lg in ledgers.items() if lg.opening_fc or any(e.is_forex for e in lg.entries))


def require_all(results: list[CheckResult]) -> None:
    if not all(r.passed for r in results):
        raise ChecksFailed(results)
