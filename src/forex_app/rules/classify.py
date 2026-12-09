"""Inclusion chart from the firm's forex SOP.

    Opening FC    + all year entries FC    -> CALCULATE
    Opening mixed or year entries mixed    -> EXCLUDED (don't calculate)
    More than one foreign currency         -> EXCLUDED (mix of currency)
    Opening FC, FC balance now nil         -> CALCULATE (the UGX left over is realised)

Cases the chart does not cover are routed to a reviewer (NEEDS_REVIEW)."""
from __future__ import annotations

from decimal import Decimal

from forex_app.config import RuleSettings
from forex_app.models import ZERO, Ledger, PriorYear, ScopeDecision, Status


def scope_ledgers(ledgers: dict[str, Ledger], prior: dict[str, PriorYear]) -> list[str]:
    """Ledgers with any FC opening or entry, plus last year's unrealised ledgers, de-duplicated."""
    names = {n for n, lg in ledgers.items() if lg.opening_fc or any(e.is_forex for e in lg.entries)}
    return sorted(names | set(prior))


def written_off(ledger: Ledger):
    """A UGX-only entry that reverses the whole opening balance (e.g. a bad-debt write-off): the foreign-currency
    balance is then treated as nil and the UGX left on the ledger is realised."""
    if ledger.opening_ugx == 0 or not ledger.opening_fc:
        return None
    return next((e for e in ledger.entries if not e.is_forex and not e.is_fx_adjustment
                 and abs(e.ugx + ledger.opening_ugx) < Decimal("0.5")), None)


def classify(ledger: Ledger, rules: RuleSettings) -> ScopeDecision:
    name = ledger.name
    entries = [e for e in ledger.entries if not e.is_fx_adjustment]
    currencies = {e.currency for e in entries if e.is_forex}
    if ledger.opening_currency and ledger.opening_fc:
        currencies.add(ledger.opening_currency)
    if not currencies:
        return ScopeDecision(name, Status.EXCLUDED, "No foreign-currency activity in the year")
    if ledger.group in rules.pl_groups:
        return ScopeDecision(name, Status.EXCLUDED, f"Income/expense ledger ({ledger.group}): not retranslated")
    if ledger.group in rules.non_monetary_groups:
        return ScopeDecision(name, Status.EXCLUDED, f"Non-monetary item ({ledger.group}): not retranslated (IAS 21)")
    if len(currencies) > 1:
        return ScopeDecision(name, Status.EXCLUDED, "Mix of currency: " + ", ".join(sorted(currencies)))
    currency = next(iter(currencies))
    cleared = written_off(ledger)
    if cleared is not None:
        return ScopeDecision(name, Status.CALCULATE, f"Opening balance written off by {cleared.voucher_type} "
                             f"{cleared.voucher_no} {cleared.voucher_date:%d-%b-%Y} (UGX {cleared.ugx:,.2f}): "
                             f"{currency} balance treated as nil, UGX balance realised".replace("  ", " "), currency)
    nil_balance = bool(ledger.opening_fc) and ledger.computed_closing_fc() == 0
    ugx_only = [e for e in entries if not e.is_forex]
    if not nil_balance and ugx_only:
        e = ugx_only[0]
        example = f"{e.voucher_type} {e.voucher_no} {e.voucher_date:%d-%b-%Y} UGX {e.ugx:,.2f}".replace("  ", " ")
        more = f" and {len(ugx_only) - 1} more" if len(ugx_only) > 1 else ""
        return ScopeDecision(name, Status.EXCLUDED, f"Mixed transactions during the year (chart: don't calculate): "
                             f"UGX-only entry {example}{more}", currency)
    opening_fc = ledger.opening_fc or ZERO
    if opening_fc == 0 and ledger.opening_ugx == 0:
        if rules.zero_opening_policy != "calculate" and not rules.auto_decisions:
            return ScopeDecision(name, Status.NEEDS_REVIEW,
                                 "Zero opening balance with all entries in FC: not covered by the chart",
                                 currency)
    elif ledger.opening_fc is None:
        return ScopeDecision(name, Status.EXCLUDED, "Opening balance not in foreign currency (chart: don't calculate)",
                             currency)
    elif opening_fc == 0:
        return ScopeDecision(name, Status.NEEDS_REVIEW, "Opening FC is nil but opening UGX is not (residual or mixed)",
                             currency)
    basis = (f"Zero opening balance; all year entries in {currency}" if opening_fc == 0
             else f"Opening and all year entries in {currency}")
    if ledger.group not in rules.monetary_groups and rules.auto_decisions:
        return ScopeDecision(name, Status.CALCULATE, f"{basis}; balance-sheet group '{ledger.group}' treated as "
                             "monetary", currency)
    if ledger.group not in rules.monetary_groups:
        return ScopeDecision(name, Status.NEEDS_REVIEW,
                             f"Group '{ledger.group}' is not configured as monetary (IAS 21)", currency)
    return ScopeDecision(name, Status.CALCULATE, f"{basis}; calculated automatically" if opening_fc == 0 else basis,
                         currency)
