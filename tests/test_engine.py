from decimal import Decimal as D

from forex_app.config import demo_rules
from forex_app.engine import build_working
from forex_app.models import Override, Status
from forex_app.reports.jv_builder import build_journals
from forex_app.sample_data import demo_dataset


def _working(overrides=None):
    ds = demo_dataset()
    return ds, build_working(ds.ledgers, ds.rates, ds.prior, demo_rules(), "test", overrides)


def test_worked_example_values():
    _, w = _working()
    lines = {ln.ledger: ln for ln in w.lines}
    abc, xyz, bank = lines["ABC Ltd"], lines["XYZ Inc"], lines["Stanbic USD A/c"]
    assert (abc.a, abc.b, abc.c, abc.d, abc.e, abc.g, abc.h) == (
        D("14670000"), D("4000"), D("3685"), D("14740000"), D("70000"), D("14680000"), D("-60000"))
    assert (xyz.a, xyz.d, xyz.e, xyz.h) == (D("-6920000"), D("-7280000"), D("-360000"), D("-60000"))
    assert (bank.d, bank.e, bank.h) == (D("39920000"), D("300000"), D("450000"))


def test_a_plus_e_plus_h_equals_g():
    _, w = _working()
    for ln in w.lines:
        assert ln.a + ln.e + ln.h == ln.g


def test_scope_decisions():
    _, w = _working()
    status = {d.ledger: d.status for d in w.decisions}
    assert status["ABC Ltd"] is Status.CALCULATE
    assert status["Mixed Traders Ltd"] is Status.EXCLUDED
    assert status["New Supplier Ltd"] is Status.NEEDS_REVIEW
    assert status["Export Sales"] is Status.EXCLUDED


def test_override_calculates_reviewed_item():
    _, w = _working({"New Supplier Ltd": Override("New Supplier Ltd", Status.CALCULATE, "USD", "policy agreed")})
    ln = next(x for x in w.lines if x.ledger == "New Supplier Ltd")
    assert ln.e == 0 and ln.h == D("30000")


def test_journals_balance():
    ds, w = _working()
    journals = build_journals(w, ds.prior, ds.start, ds.end, "Realised Exchange Gain/Loss",
                              "Unrealised Exchange Gain/Loss")
    assert len(journals) == 3
    for j in journals:
        assert sum(ln.amount for ln in j.lines) == 0
    realised = {ln.ledger: ln.amount for ln in journals[1].lines}
    assert realised["Realised Exchange Gain/Loss"] == D("-10000")
