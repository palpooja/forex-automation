from dataclasses import replace
from datetime import date
from decimal import Decimal as D
from types import SimpleNamespace

import pytest
from openpyxl import load_workbook

from forex_app.approvals.gates import FinalGates, Rejected
from forex_app.cli import _journals
from forex_app.config import demo_rules
from forex_app.engine import build_working, journal_ledgers, split_posted
from forex_app.models import ClosingRate, Entry, Ledger
from forex_app.reports.excel_report import write_working
from forex_app.reports.jv_builder import build_journals
from forex_app.sample_data import demo_dataset

END = date(2026, 6, 30)
INFO = {"company": "X", "period": "2025-07-01 to 2026-06-30", "prepared_by": "pooja",
        "realised_ledger": "Realised Exchange Gain/Loss", "unrealised_ledger": "Unrealised Exchange Gain/Loss"}


def _with_posted_jv():
    bank = Ledger("Bank EUR", "Bank Accounts", D("400"), D("1"), "EUR", tally_closing_ugx=D("530"), entries=[
        Entry(date(2026, 1, 5), "1", "Receipt", D("100"), D("1"), "EUR", seq=1),
        Entry(END, "J9", "Journal", D("30"), None, None, True, seq=2)])
    gain = Ledger("Realised Forex  Gain/(Loss)", "Indirect Incomes", entries=[
        Entry(END, "J9", "Journal", D("-30"), None, None, True, seq=3)])
    return {bank.name: bank, gain.name: gain}


def test_period_end_gain_loss_journal_is_set_aside():
    pre, posted = split_posted(_with_posted_jv(), END)
    assert posted == {"Bank EUR": D("30"), "Realised Forex  Gain/(Loss)": D("-30")}
    assert pre["Bank EUR"].computed_closing_ugx() == 500 and not pre["Realised Forex  Gain/(Loss)"].entries


def test_working_starts_before_posted_journal_and_is_not_mixed():
    rules = replace(demo_rules(), monetary_groups=frozenset({"Bank Accounts"}))
    rates = {"EUR": ClosingRate("EUR", D("400"), END, "URA")}
    working = build_working(_with_posted_jv(), rates, {}, rules, "h", period_end=END)
    line = working.lines[0]
    assert (line.a, line.b, line.g) == (D("500"), D("2"), D("800")) and working.posted


def test_voucher_with_a_forex_line_at_period_end_is_a_real_transaction():
    ledgers = _with_posted_jv()
    ledgers["Bank EUR"].entries[1] = replace(ledgers["Bank EUR"].entries[1], fc=D("1"), currency="EUR",
                                             is_fx_adjustment=False)
    assert split_posted(ledgers, END)[1] == {}


def test_clients_own_gain_loss_ledgers_are_used():
    ledgers = _with_posted_jv() | {"Unrealised Gain/(Loss)": Ledger("Unrealised Gain/(Loss)")}
    known = {"Realised Forex  Gain/(Loss)", "Unrealised Gain/(Loss)"}
    assert journal_ledgers(ledgers, "Realised Exchange Gain/Loss", "Unrealised Exchange Gain/Loss", known) == (
        "Realised Forex  Gain/(Loss)", "Unrealised Gain/(Loss)")
    with pytest.raises(ValueError, match="gain/loss ledger"):
        journal_ledgers({}, "A", "B", known)


def test_workbook_has_the_firm_layout_and_formulas(tmp_path):
    ds = demo_dataset()
    working = build_working(ds.ledgers, ds.rates, ds.prior, demo_rules(), "h", period_end=ds.end)
    journals = build_journals(working, ds.prior, ds.start, ds.end, INFO["realised_ledger"], INFO["unrealised_ledger"])
    write_working(tmp_path / "w.xlsx", working, [], INFO, journals=journals, prior=ds.prior)
    wb = load_workbook(tmp_path / "w.xlsx")
    assert wb.sheetnames[:6] == ["Cover", "Working", "TB-2", "TB-1", "URA Rates", "Forex Vouchers"]
    ws = wb["Working"]
    assert [ws.cell(4, c).value for c in range(1, 10)] == ["Ledger ", "Ush Acc Bal", "USD Bal", "Ex Rate", "Ush Bal",
                                                           "Real Gain/(Loss)", "Standard Rate", "Ush Bal",
                                                           "Unrealised Gain/(Loss)"]
    assert ws["A6"].value == "ABC Ltd" and ws["E6"].value == "=C6*D6" and ws["F6"].value == "=E6-B6"
    assert ws["I6"].value == "=H6-E6" and "VLOOKUP(A6,'TB-1'" in ws["B6"].value and ws["G6"].value == "=$G$2"
    assert ws["G2"].value.startswith("='URA Rates'!") and ws["A6"].font.name == "Times New Roman"
    assert wb["Cover"]["B5"].value == "X" and wb["Cover"]["E5"].value == "Pooja"


def test_only_entries_missing_from_tally_are_drafted():
    ledgers = _with_posted_jv() | {
        "Great Lakes": Ledger("Great Lakes", "Bank Accounts", D("-400"), D("-2"), "EUR", tally_closing_ugx=D("-400")),
        "Unrealised Exchange Gain/Loss": Ledger("Unrealised Exchange Gain/Loss")}
    rules = replace(demo_rules(), monetary_groups=frozenset({"Bank Accounts"}))
    working = build_working(ledgers, {"EUR": ClosingRate("EUR", D("240"), END, "URA")}, {}, rules, "h", period_end=END)
    settings = SimpleNamespace(realised_ledger="Realised Forex  Gain/(Loss)", rules=rules,
                               unrealised_ledger="Unrealised Exchange Gain/Loss")
    run = {"from": "2025-07-01", "to": "2026-06-30"}
    journals = _journals(run, settings, working, {})
    assert [[(ln.ledger, ln.amount) for ln in j.lines] for j in journals] == [
        [("Great Lakes", D("-80")), ("Unrealised Exchange Gain/Loss", D("80"))]]


def test_single_sign_off_records_steps_and_asks_once(tmp_path, monkeypatch):
    asked = []
    monkeypatch.setattr("builtins.input", lambda q: asked.append(q) or "y" if "correct" in q else "n")
    gates = FinalGates(tmp_path, "pooja")
    gates.request("G1", "a" * 64, "rates")
    gates.request("G2", "b" * 64, "scope")
    gates.request("G3", "c" * 64, "working")
    gates.request("G4", "d" * 64, "journals", [tmp_path / "w.xlsx"])
    assert sum("correct" in q for q in asked) == 1 and gates.approved("G4", "d" * 64)
    asked.clear()
    FinalGates(tmp_path, "pooja").request("G4", "d" * 64, "journals")
    assert not asked


def test_answering_no_stops_before_import(tmp_path, monkeypatch):
    monkeypatch.setattr("builtins.input", lambda q: "n")
    with pytest.raises(Rejected):
        FinalGates(tmp_path, "pooja").request("G4", "d" * 64, "journals")

def test_rate_basis_names_the_vouchers_used():
    from forex_app.engine import rate_basis
    ds = demo_dataset()
    working = build_working(ds.ledgers, ds.rates, ds.prior, demo_rules(), "h", period_end=ds.end)
    basis = {ln.ledger: rate_basis(ln) for ln in working.lines}
    assert basis["ABC Ltd"] == ("Weighted rate of the latest debit entries covering the USD 4,000.00 balance - "
                                "Sales SAL-004 20-Mar-2026: USD 2,000.00 @ 3,720.0000; "
                                "Sales SAL-001 10-Sep-2025: USD 2,000.00 @ 3,650.0000 = 3,685.0000")
    assert basis["Stanbic USD A/c"].endswith("Opening balance (after LY reversal): USD 7,000.00 @ 3,600.0000 = 3,629.0909")


def test_blank_numbered_journals_are_told_apart_by_tally_id():
    from forex_app.models import is_fx_gain_loss
    jv = lambda name, ugx, vid, adj: Entry(END, "", "Journal", D(ugx), None, None, adj, voucher_id=vid)
    ledgers = {"Debtor": Ledger("Debtor", "Sundry Debtors", entries=[jv("Debtor", "-500", "A", False),
                                                                      jv("Debtor", "75", "B", True)]),
               "Bad Debts": Ledger("Bad Debts", entries=[jv("Bad Debts", "500", "A", False)]),
               "Realised Exchange Gain/loss": Ledger("Realised Exchange Gain/loss",
                                                     entries=[jv("x", "-75", "B", True)])}
    assert split_posted(ledgers, END)[1] == {"Debtor": D("75"), "Realised Exchange Gain/loss": D("-75")}
    assert all(is_fx_gain_loss(n, {"Realised Exchange Gain/Loss"}) for n in (
        "Realised Exchange Gain/loss", "Foreign Exchange Gain / Loss", "Unrealised Forex Gain/Loss"))
    assert not is_fx_gain_loss("Bad Debts", {"Realised Exchange Gain/Loss"})
    assert journal_ledgers(ledgers | {"Unrealised Forex Gain/Loss": Ledger("Unrealised Forex Gain/Loss"),
                                      "Foreign Exchange Gain / Loss": Ledger("Foreign Exchange Gain / Loss")},
                           "Realised Exchange Gain/Loss", "Unrealised Exchange Gain/Loss", set()) == (
        "Realised Exchange Gain/loss", "Unrealised Forex Gain/Loss")


def test_group_names_match_in_any_capitals_and_fixed_assets_are_skipped():
    from forex_app.rules.classify import classify
    from forex_app.tally.parser import TallyParser
    p = TallyParser({}, set(), known_groups={"Cash-in-Hand", "Fixed Assets"})
    groups = {"Building": "Fixed Assets", "Cash-in-hand": "Current Assets"}
    assert (p.group_of("Cash-in-hand", groups), p.group_of("Building", groups)) == ("Cash-in-Hand", "Fixed Assets")
    rules = replace(demo_rules(), non_monetary_groups=frozenset({"Fixed Assets"}))
    shop = Ledger("Shop", "Fixed Assets", D("100"), D("1"), "USD")
    assert classify(shop, rules).reason.startswith("Non-monetary item")
    mixed = Ledger("APA", "Sundry Debtors", D("100"), D("1"), "USD", entries=[
        Entry(date(2026, 1, 5), "1", "Payment", D("50"), D("1"), "USD"), Entry(END, "", "Journal", D("-9357952.75"))])
    assert classify(mixed, demo_rules()).reason.endswith("UGX-only entry Journal 30-Jun-2026 UGX -9,357,952.75")


def test_implausible_opening_rate_goes_to_review():
    from forex_app.models import Status
    odd = Ledger("Directors Fees Payable", "Sundry Creditors", D("-1728187479"), D("-38500"), "USD")
    ok = Ledger("Swinkels", "Sundry Creditors", D("-104613008.11"), D("-25326.36"), "USD")
    rates = {"USD": ClosingRate("USD", D("3732.86"), END, "URA")}
    working = build_working({odd.name: odd, ok.name: ok}, rates, {}, demo_rules(), "h", period_end=END)
    status = {d.ledger: d for d in working.decisions}
    assert status["Swinkels"].status is Status.CALCULATE
    assert status["Directors Fees Payable"].status is Status.NEEDS_REVIEW
    assert "implies 44,887.99 UGX per USD" in status["Directors Fees Payable"].reason


def test_automatic_decisions_need_no_questions():
    from forex_app.models import Status
    rules = replace(demo_rules(), auto_decisions=True)
    jan = date(2026, 1, 5)
    ledgers = {
        "Loan Devis": Ledger("Loan Devis", "Loans & Advances (Asset)", D("37000"), D("10"), "USD"),
        "Hem Associates": Ledger("Hem Associates", "Sundry Creditors", entries=[
            Entry(jan, "1", "Purchase", D("-3700"), D("-1"), "USD")]),
        "Directors Fees": Ledger("Directors Fees", "Sundry Creditors", D("-1728187479"), D("-38500"), "USD")}
    working = build_working(ledgers, {"USD": ClosingRate("USD", D("3732.86"), END, "URA")}, {}, rules, "h",
                            period_end=END)
    d = {x.ledger: x for x in working.decisions}
    assert not [x for x in working.decisions if x.status is Status.NEEDS_REVIEW]
    assert d["Loan Devis"].reason.endswith("group 'Loans & Advances (Asset)' treated as monetary")
    assert d["Hem Associates"].reason.startswith("Zero opening balance") and d["Hem Associates"].status is Status.CALCULATE
    assert d["Directors Fees"].status is Status.EXCLUDED and d["Directors Fees"].reason.startswith("Not calculated - ")


def test_last_years_reversal_found_in_tally_sets_the_opening_rate():
    start = date(2025, 5, 1)
    reversal = Entry(start, "", "Journal", D("-335323483.73"), None, None, True, voucher_id="R1")
    kenya = Ledger("Nitro Chemicals Kenya Current Account", "Sundry Debtors", D("1254560090.60"), D("345526.98"),
                   "USD", entries=[reversal])
    working = build_working({kenya.name: kenya}, {"USD": ClosingRate("USD", D("3732.86"), END, "URA")}, {},
                            demo_rules(), "h", period_end=END, period_start=start)
    line = working.lines[0]
    assert working.prior[kenya.name].reversal_posted and working.prior[kenya.name].unrealised == D("335323483.73")
    assert line.e == 0 and abs(line.c - D("919236606.87") / D("345526.98")) < D("0.0001")


def test_opening_written_off_in_ugx_makes_the_fc_balance_nil():
    from forex_app.models import Status
    write_off = Entry(END, "", "Journal", D("108286768.64"), voucher_id="W1")
    payment = Entry(date(2026, 1, 3), "7", "Receipt", D("34323248.68"), voucher_id="P1")
    mechem = Ledger("Mechem Proprietary Ltd", "Sundry Debtors", D("-108286768.64"), D("-29824"), "USD",
                    entries=[payment, write_off])
    working = build_working({mechem.name: mechem}, {"USD": ClosingRate("USD", D("3732.86"), END, "URA")}, {},
                            demo_rules(), "h", period_end=END)
    decision, line = working.decisions[0], working.lines[0]
    assert decision.status is Status.CALCULATE and "written off" in decision.reason
    assert (line.b, line.e, line.h) == (D("0"), D("-34323248.68"), D("0"))


def test_trial_balances_carry_opening_stock_like_tally(tmp_path):
    shop = Ledger("Cash", "Cash-in-Hand", D("500"), D("1"), "USD")
    working = build_working({"Cash": shop}, {"USD": ClosingRate("USD", D("500"), END, "URA")}, {}, demo_rules(), "h",
                            period_end=END)
    write_working(tmp_path / "w.xlsx", working, [], INFO)
    rows = {r[0]: r for r in load_workbook(tmp_path / "w.xlsx")["TB-1"].iter_rows(min_row=8, values_only=True)}
    assert rows["Opening Stock"][2] == 500 and rows["Cash"][1] == 500
