from datetime import date
from decimal import Decimal as D

import pytest

from forex_app.models import Entry
from forex_app.rules.note1 import NeedsReview, carrying_value


def e(day, fc, ugx, seq=0):
    return Entry(date(2026, 1, day), f"V{day}-{seq}", "Test", D(ugx), D(fc), "USD", False, seq)


def test_debit_balance_uses_latest_debits_and_prorates():
    entries = [e(1, "5000", "18250000", 1), e(2, "-4000", "-14720000", 2), e(3, "2000", "7440000", 3)]
    d, parts = carrying_value(D("4000"), entries, D("1000"), D("3700000"))
    assert d == D("14740000")
    assert len(parts) == 2 and parts[1].fc_used == D("2000")


def test_credit_balance_uses_latest_credits():
    d, _ = carrying_value(D("-2000"), [e(1, "-2000", "-7280000"), e(2, "3000", "11100000")],
                          D("-3000"), D("-10740000"))
    assert d == D("-7280000")


def test_falls_back_to_opening_rate():
    d, parts = carrying_value(D("11000"), [e(1, "4000", "14720000"), e(2, "-3000", "-11100000")],
                              D("10000"), D("36000000"))
    assert d == D("39920000") and parts[-1].voucher_date is None


def test_not_covered_goes_to_review():
    with pytest.raises(NeedsReview):
        carrying_value(D("5000"), [e(1, "1000", "3650000")], D("1000"), D("3600000"))


def test_zero_balance():
    assert carrying_value(D("0"), [], None, D("0")) == (D("0"), [])


def test_same_day_entries_use_sequence():
    d, _ = carrying_value(D("1000"), [e(5, "1000", "3600000", 1), e(5, "1000", "3700000", 2)], None, D("0"))
    assert d == D("3700000")
