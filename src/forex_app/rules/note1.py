"""Note 1 of the SOP: the exchange rate for the closing FC balance.

Use the most recent entries on the same side as the closing balance (debit
entries for a Dr balance, credit entries for a Cr balance) until they cover the
whole FC balance, pro-rating the last entry used. If the entries run out, use
the opening balance rate after reversing last year's unrealised gain/loss.

Returns D (the UGX value at historical rates) and its build-up. Anything the
rule does not cover raises NeedsReview - the engine never guesses.
Confirm this reading of Note 1 with the SOP owner before live use."""
from __future__ import annotations

from decimal import Decimal
from typing import Iterable

from forex_app.models import ZERO, BuildUpPart, Entry


class NeedsReview(Exception):
    """A case the written rules do not cover; route it to a reviewer."""


def carrying_value(closing_fc: Decimal, entries: Iterable[Entry], opening_fc: Decimal | None,
                   opening_ugx_after_reversal: Decimal) -> tuple[Decimal, list[BuildUpPart]]:
    if closing_fc == 0:
        return ZERO, []
    side = 1 if closing_fc > 0 else -1
    left = abs(closing_fc)
    d = ZERO
    parts: list[BuildUpPart] = []
    candidates = sorted((e for e in entries if e.is_forex and not e.is_fx_adjustment),
                        key=lambda e: (e.voucher_date, e.seq), reverse=True)
    for e in candidates:
        if e.fc * side <= 0:
            continue
        if e.ugx == 0:
            raise NeedsReview(f"{e.voucher_type} {e.voucher_no} dated {e.voucher_date:%d-%b-%Y}: FC amount has no UGX "
                              "value in Tally (no rate entered)")
        if e.ugx * side <= 0:
            raise NeedsReview(f"Voucher {e.voucher_no}: FC and UGX amounts have opposite signs")
        used = min(left, abs(e.fc))
        ugx_used = e.ugx * used / abs(e.fc)
        d += ugx_used
        parts.append(BuildUpPart(f"{e.voucher_type} {e.voucher_no}".strip(), e.voucher_date, used * side, ugx_used))
        left -= used
        if left == 0:
            return d, parts
    open_fc = opening_fc or ZERO
    if open_fc * side <= 0 or abs(open_fc) < left:
        raise NeedsReview(f"Closing FC {closing_fc} is not covered by same-side entries plus the opening balance")
    if opening_ugx_after_reversal == 0:
        raise NeedsReview("Opening balance has an FC amount but no UGX value in Tally (no rate entered)")
    if opening_ugx_after_reversal * side <= 0:
        raise NeedsReview("Opening UGX (after LY reversal) has the wrong sign for the opening FC balance")
    ugx_used = opening_ugx_after_reversal * left / abs(open_fc)
    parts.append(BuildUpPart("Opening balance (after LY reversal)", None, left * side, ugx_used))
    return d + ugx_used, parts
