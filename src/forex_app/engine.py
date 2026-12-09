"""Builds the A-H forex working.

With signed amounts (Dr = +, Cr = -) a positive E or H always means "debit the
ledger" (a gain) for both debtors and creditors, so no sign flipping is needed."""
from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import replace
from datetime import date
from decimal import Decimal

from forex_app.config import RuleSettings
from forex_app.models import (ZERO, is_fx_gain_loss, norm, ClosingRate, ForexLine, Ledger, Override, PriorYear,
                              ScopeDecision, Status, Working, ledgers_to_dict)
from forex_app.rules.classify import classify, scope_ledgers, written_off
from forex_app.rules.note1 import NeedsReview, carrying_value
from forex_app.security.integrity import canonical_hash


OPENING_RATE_BAND = (Decimal("0.8"), Decimal("1.25"))   # an opening rate outside this share of the closing rate is suspect


def compute_line(ledger: Ledger, currency: str, rate: ClosingRate, prior: PriorYear | None,
                 materiality) -> ForexLine:
    ly = prior.unrealised if prior else ZERO
    reversal_posted = prior.reversal_posted if prior else True
    cleared = written_off(ledger)
    b = ZERO if cleared else ledger.computed_closing_fc()
    closing_ugx = ledger.computed_closing_ugx()
    a = closing_ugx if reversal_posted else closing_ugx - ly
    d, parts = carrying_value(b, ledger.entries, ledger.opening_fc, ledger.opening_ugx - ly)
    uses_opening = any(p.voucher_date is None for p in parts)
    implied = ledger.opening_ugx / ledger.opening_fc if uses_opening and ledger.opening_fc else None
    if implied is not None:   # the opening as it stands in Tally (before last year's reversal) must be plausible
        if not OPENING_RATE_BAND[0] <= implied / rate.rate <= OPENING_RATE_BAND[1]:
            raise NeedsReview(f"Opening balance implies {implied:,.2f} UGX per {currency} against a closing rate of "
                              f"{rate.rate:,.2f}: check the opening UGX and FC amounts in Tally")
    c = d / b if b != 0 else ZERO
    e = d - a
    g = b * rate.rate
    h = g - d
    remarks = []
    if cleared:
        remarks.append("Opening balance written off in UGX: FC treated as nil")
    if b == 0:
        remarks.append("FC balance nil: whole UGX residual is realised")
    if any(p.voucher_date is None for p in parts):
        remarks.append("Rate partly from opening balance (Note 1 fallback)")
    if prior and not reversal_posted:
        remarks.append("LY unrealised reversal not yet posted: A adjusted")
    if materiality > 0 and (abs(e) >= materiality or abs(h) >= materiality):
        remarks.append("Above materiality: reviewer attention")
    return ForexLine(ledger.name, currency, a, b, c, d, e, rate.rate, g, h, parts, remarks)


def split_posted(ledgers: dict[str, Ledger], period_end: date) -> tuple[dict[str, Ledger], dict[str, Decimal]]:
    """Separates gain/loss journals already in Tally at period end (every line an adjustment), so the working
    starts from the balances before them. Returns the ledgers without those journals, and their amounts."""
    vouchers = defaultdict(list)
    for lg in ledgers.values():
        for e in lg.entries:
            if e.voucher_date == period_end:
                vouchers[e.voucher_id or (e.voucher_type, e.voucher_no)].append(e)
    posted_ids = {id(e) for lines in vouchers.values() if all(e.is_fx_adjustment for e in lines) for e in lines}
    posted = {lg.name: sum((e.ugx for e in lg.entries if id(e) in posted_ids), ZERO) for lg in ledgers.values()
              if any(id(e) in posted_ids for e in lg.entries)}
    return ({n: replace(lg, entries=[e for e in lg.entries if id(e) not in posted_ids]) for n, lg in ledgers.items()},
            posted)


def journal_ledgers(ledgers: dict[str, Ledger], realised: str, unrealised: str, known) -> tuple[str, str]:
    """The configured gain/loss ledgers, or the client's own names from rules.fx_gain_loss_ledgers."""
    names = [n for n in sorted(ledgers) if is_fx_gain_loss(n, known)]

    def pick(wanted: str, is_unrealised: bool) -> str:
        same = [n for n in names if norm(n) == norm(wanted)]
        kind = [n for n in names if ("unreal" in n.lower()) == is_unrealised]
        named = [n for n in kind if "unreal" in n.lower() or re.search(r"reali[sz]", n.lower())]
        found = next(iter(same + named + kind + names), None)
        if found is None:
            raise ValueError(f"No exchange gain/loss ledger found in Tally (looked for {wanted!r}). Create it, or add "
                             "the client's ledger name to rules.fx_gain_loss_ledgers in settings.toml")
        return found

    return pick(realised, False), pick(unrealised, True)


def rate_basis(line: ForexLine) -> str:
    """How the Ex Rate (C) was derived under Note 1, in words for the working."""
    if line.b == 0:
        return "FC balance nil: no rate needed, the whole UGX balance is realised"
    side = "debit" if line.b > 0 else "credit"
    parts = [f"{p.source} {p.voucher_date:%d-%b-%Y}" if p.voucher_date else "Opening balance (after LY reversal)"
             for p in line.build_up]
    parts = [f"{name}: {line.currency} {abs(p.fc_used):,.2f} @ {p.ugx_used / p.fc_used:,.4f}"
             for name, p in zip(parts, line.build_up)]
    if len(parts) == 1 and line.build_up[0].voucher_date:
        return f"Latest {side} entry covers the {line.currency} {abs(line.b):,.2f} balance - {parts[0]}"
    if len(parts) == 1:
        return f"No {side} entries cover the balance: opening balance rate used - {parts[0]}"
    return (f"Weighted rate of the latest {side} entries covering the {line.currency} {abs(line.b):,.2f} balance - "
            + "; ".join(parts) + f" = {line.c:,.4f}")


def reversals_in_tally(ledgers: dict[str, Ledger], period_start: date, gain_loss) -> dict[str, PriorYear]:
    """Last year's unrealised entries reversed in Tally on the first day of the year (gain/loss journals)."""
    out = {}
    for name, lg in ledgers.items():
        reversed_ugx = sum((e.ugx for e in lg.entries if e.voucher_date == period_start and e.is_fx_adjustment
                            and not e.is_forex), ZERO)
        if reversed_ugx and not is_fx_gain_loss(name, gain_loss):
            out[name] = PriorYear(name, -reversed_ugx, True)
    return out


def build_working(ledgers: dict[str, Ledger], rates: dict[str, ClosingRate], prior: dict[str, PriorYear],
                  rules: RuleSettings, dataset_hash: str, overrides: dict[str, Override] | None = None,
                  period_end: date | None = None, period_start: date | None = None) -> Working:
    overrides = overrides or {}
    ledgers, posted = split_posted(ledgers, period_end) if period_end else (ledgers, {})
    if period_start:
        prior = reversals_in_tally(ledgers, period_start, rules.fx_gain_loss_ledgers) | prior
    scope = scope_ledgers(ledgers, prior)
    unknown = set(overrides) - set(scope)
    if unknown:
        raise ValueError(f"Overrides for ledgers not in scope: {sorted(unknown)}")
    lines, decisions = [], []
    for name in scope:
        ledger = ledgers.get(name)
        if ledger is None:
            decisions.append(ScopeDecision(name, Status.NEEDS_REVIEW, "In prior-year file but not found in Tally"))
            continue
        decision = classify(ledger, rules)
        override = overrides.get(name)
        if override is not None:
            decision = ScopeDecision(name, override.decision, f"Reviewer override: {override.reason}",
                                     override.currency or decision.currency)
        if decision.status is Status.CALCULATE:
            rate = rates.get(decision.currency or "")
            if rate is None:
                decision = ScopeDecision(name, Status.NEEDS_REVIEW,
                                         f"No approved closing rate for {decision.currency}", decision.currency)
            else:
                try:
                    lines.append(compute_line(ledger, decision.currency, rate, prior.get(name),
                                              rules.materiality_ugx))
                except NeedsReview as ex:
                    decision = ScopeDecision(name, Status.NEEDS_REVIEW, str(ex), decision.currency)
        if decision.status is Status.NEEDS_REVIEW and rules.auto_decisions and override is None:
            decision = ScopeDecision(name, Status.EXCLUDED, f"Not calculated - {decision.reason}", decision.currency)
        decisions.append(decision)
    return Working(lines, decisions, rates, rules.rule_version, dataset_hash, ledgers, posted, period_end, prior)


def open_review_items(working: Working) -> list[ScopeDecision]:
    return [d for d in working.decisions if d.status is Status.NEEDS_REVIEW]


def dataset_fingerprint(company: str, from_date: date, to_date: date, ledgers: dict[str, Ledger]) -> str:
    return canonical_hash({"company": company, "from": from_date.isoformat(), "to": to_date.isoformat(),
                           **ledgers_to_dict(ledgers)})


def scope_fingerprint(working: Working) -> str:
    return canonical_hash([[d.ledger, d.status.value, d.reason, d.currency] for d in working.decisions])


def working_fingerprint(working: Working) -> str:
    return canonical_hash({
        "rule_version": working.rule_version,
        "dataset_hash": working.dataset_hash,
        "rates": {k: [str(r.rate), r.rate_date.isoformat(), r.source] for k, r in sorted(working.rates.items())},
        "lines": [[ln.ledger, ln.currency, *(str(x) for x in (ln.a, ln.b, ln.c, ln.d, ln.e, ln.f, ln.g, ln.h))]
                  for ln in working.lines],
        "decisions": [[d.ledger, d.status.value, d.reason, d.currency] for d in working.decisions],
    })
