import builtins
from datetime import date
from decimal import Decimal as D

import pytest

from forex_app.approvals.gates import LocalGates, Rejected
from forex_app.tally.discovery import Company, _product, default_period
from forex_app.tally.parser import parse_amount


def test_default_period_after_year_end():
    assert default_period(Company("X", date(2015, 7, 1), None), date(2026, 10, 28)) == (date(2025, 7, 1), date(2026, 6, 30))


def test_default_period_before_year_end():
    assert default_period(Company("X", date(2015, 7, 1), None), date(2026, 3, 1)) == (date(2024, 7, 1), date(2025, 6, 30))


def test_product_detection():
    assert _product("<RESPONSE>Tally.ERP 9 Server is Running</RESPONSE>") == "Tally.ERP 9"
    assert _product("<RESPONSE>TallyPrime Server is Running</RESPONSE>") == "TallyPrime"


def test_suffix_symbol_and_drcr_rejected():
    p = parse_amount("-1,000.00 $ @ 3,700.00 UGX/$ = -3700000.00 UGX")
    assert (p.fc, p.base, p.symbol) == (D("-1000"), D("-3700000"), "$")
    with pytest.raises(ValueError):
        parse_amount("1,000.00 Dr")


def _answers(monkeypatch, values):
    it = iter(values)
    monkeypatch.setattr(builtins, "input", lambda *_: next(it))


def test_local_gate_blocks_preparer_then_accepts_reviewer(tmp_path, monkeypatch):
    gates = LocalGates(tmp_path, {"asha"}, "typed")
    _answers(monkeypatch, ["", "asha", "yes", "ravi", "yes", "APPROVE", "ok"])
    assert gates.request("G2", "h" * 64, "summary") == "ravi"
    assert gates.approved("G2", "h" * 64) and not gates.approved("G2", "x" * 64)


def test_local_gate_rejection_needs_comment(tmp_path, monkeypatch):
    gates = LocalGates(tmp_path, {"asha"}, "typed")
    _answers(monkeypatch, ["", "ravi", "yes", "REJECT", "", "rate date wrong"])
    with pytest.raises(Rejected):
        gates.request("G1", "h" * 64, "summary")
