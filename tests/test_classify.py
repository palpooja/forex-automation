from dataclasses import replace
from datetime import date
from decimal import Decimal as D

from forex_app.config import demo_rules
from forex_app.models import Entry, Ledger, Status
from forex_app.rules.classify import classify


def fx(fc="100", ugx="367000", ccy="USD"):
    return Entry(date(2026, 1, 1), "V1", "Sales", D(ugx), D(fc), ccy)


def base(ugx="1000"):
    return Entry(date(2026, 1, 2), "V2", "Sales", D(ugx))


def led(opening_fc="10", opening_ugx="36000", entries=(), group="Sundry Debtors"):
    return Ledger("L", group, D(opening_ugx), D(opening_fc) if opening_fc is not None else None,
                  "USD" if opening_fc is not None else None, list(entries))


def test_fc_opening_and_fc_year_is_calculated():
    assert classify(led(entries=[fx()]), demo_rules()).status is Status.CALCULATE


def test_fc_opening_mixed_year_is_excluded():
    assert classify(led(entries=[fx(), base()]), demo_rules()).status is Status.EXCLUDED


def test_mixed_opening_fc_year_is_excluded():
    assert classify(led(None, "5000", [fx()]), demo_rules()).status is Status.EXCLUDED


def test_zero_opening_goes_to_review_unless_policy_says_calculate():
    lg = led(None, "0", [fx()])
    assert classify(lg, demo_rules()).status is Status.NEEDS_REVIEW
    assert classify(lg, replace(demo_rules(), zero_opening_policy="calculate")).status is Status.CALCULATE


def test_two_currencies_are_a_mix_and_not_calculated():
    assert classify(led(entries=[fx(), fx(ccy="EUR")]), demo_rules()).status is Status.EXCLUDED


def test_nil_fc_balance_is_calculated_even_with_a_ugx_only_entry():
    entries = [Entry(date(2026, 1, 1), "V1", "Payment", D("36000"), D("-10"), "USD"),
               Entry(date(2026, 1, 2), "V2", "Journal", D("-1599.62"))]
    assert classify(led(entries=entries), demo_rules()).status is Status.CALCULATE


def test_pl_ledger_excluded_and_unknown_group_reviewed():
    assert classify(led(entries=[fx()], group="Sales Accounts"), demo_rules()).status is Status.EXCLUDED
    assert classify(led(entries=[fx()], group="Loans & Advances (Asset)"), demo_rules()).status is Status.NEEDS_REVIEW


def test_fx_adjustment_entries_do_not_make_ledger_mixed():
    adj = Entry(date(2026, 1, 1), "JV1", "Journal", D("-5000"), None, None, True)
    assert classify(led(entries=[fx(), adj]), demo_rules()).status is Status.CALCULATE
