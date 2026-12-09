from datetime import date
from decimal import Decimal as D

import pytest

from forex_app.tally.parser import TallyParser, parse_amount

XML = """<ENVELOPE><BODY><DESC><CMPINFO><LEDGER>0</LEDGER><VOUCHER>0</VOUCHER></CMPINFO></DESC><DATA><COLLECTION>
<VOUCHER><DATE>20251115</DATE><VOUCHERNUMBER>RCT-001</VOUCHERNUMBER><VOUCHERTYPENAME>Receipt</VOUCHERTYPENAME>
<ALLLEDGERENTRIES.LIST><LEDGERNAME>Stanbic USD A/c</LEDGERNAME>
<AMOUNT>-$ 4,000.00 @ UGX 3680.00/$ = -UGX 14720000.00</AMOUNT></ALLLEDGERENTRIES.LIST>
<ALLLEDGERENTRIES.LIST><LEDGERNAME>ABC Ltd</LEDGERNAME>
<AMOUNT>$ 4,000.00 @ UGX 3680.00/$ = UGX 14720000.00</AMOUNT></ALLLEDGERENTRIES.LIST>
</VOUCHER></COLLECTION></DATA></BODY></ENVELOPE>"""


def test_plain_amount():
    p = parse_amount("-1,250.50")
    assert p.base == D("-1250.50") and p.fc is None


def test_forex_amount():
    p = parse_amount("-$ 1,000.00 @ UGX 3,700.00/$ = -UGX 3700000.00")
    assert (p.fc, p.base, p.symbol, p.rate) == (D("-1000"), D("-3700000"), "$", D("3700"))


def test_forex_amount_without_spaces():
    p = parse_amount("$1000@3700/$=UGX3700000")
    assert p.fc == D("1000") and p.base == D("3700000")


def test_unknown_format_fails_closed():
    with pytest.raises(ValueError):
        parse_amount("abc")


def test_parse_vouchers_converts_tally_sign():
    ledgers = {}
    vouchers = TallyParser({"$": "USD"}, set()).parse_vouchers(XML, ledgers, date(2025, 7, 1), date(2026, 6, 30))
    bank = ledgers["Stanbic USD A/c"].entries[0]
    assert (bank.ugx, bank.fc, bank.currency) == (D("14720000"), D("4000"), "USD")
    assert vouchers[0].total_ugx == 0


def test_fc_line_in_voucher_with_exchange_difference_is_not_an_adjustment():
    xml = XML.replace("<AMOUNT>$ 4,000.00 @ UGX 3680.00/$ = UGX 14720000.00</AMOUNT>",
                      "<AMOUNT>$ 4,000.00 @ UGX 3700.00/$ = UGX 14800000.00</AMOUNT></ALLLEDGERENTRIES.LIST>"
                      "<ALLLEDGERENTRIES.LIST><LEDGERNAME>Realised Exchange Gain/Loss</LEDGERNAME>"
                      "<AMOUNT>-80000.00</AMOUNT>")
    ledgers = {}
    TallyParser({"$": "USD"}, {"Realised Exchange Gain/Loss"}).parse_vouchers(
        xml, ledgers, date(2025, 7, 1), date(2026, 6, 30))
    assert not ledgers["Stanbic USD A/c"].entries[0].is_fx_adjustment
    assert not ledgers["ABC Ltd"].entries[0].is_fx_adjustment
    assert ledgers["Realised Exchange Gain/Loss"].entries[0].is_fx_adjustment


def test_group_resolves_to_nearest_configured_ancestor():
    p = TallyParser({}, set(), known_groups={"Sundry Creditors", "Bank Accounts"})
    groups = p.parse_groups('<ENVELOPE><GROUP NAME="Foreign Creditors"><PARENT>Sundry Creditors</PARENT></GROUP>'
                            '<GROUP NAME="Sundry Creditors"><PARENT>Current Liabilities</PARENT></GROUP>'
                            '<GROUP NAME="Current Liabilities"></GROUP></ENVELOPE>')
    assert p.group_of("Foreign Creditors", groups) == "Sundry Creditors"
    assert p.group_of("Current Liabilities", groups) == "Current Liabilities"


def test_group_summary_closing_signs():
    xml = ("<ENVELOPE><DSPACCNAME><DSPDISPNAME>Creditor &amp; Co</DSPDISPNAME></DSPACCNAME><DSPACCINFO>"
           "<DSPCLDRAMT><DSPCLDRAMTA></DSPCLDRAMTA></DSPCLDRAMT><DSPCLCRAMT><DSPCLCRAMTA>160073494.00</DSPCLCRAMTA>"
           "</DSPCLCRAMT></DSPACCINFO><DSPACCNAME><DSPDISPNAME>Debtor</DSPDISPNAME></DSPACCNAME><DSPACCINFO>"
           "<DSPCLDRAMT><DSPCLDRAMTA>-5368365.42</DSPCLDRAMTA></DSPCLDRAMT><DSPCLCRAMT><DSPCLCRAMTA></DSPCLCRAMTA>"
           "</DSPCLCRAMT></DSPACCINFO></ENVELOPE>")
    assert TallyParser({}, set()).parse_group_summary(xml) == {"Creditor & Co": D("-160073494"),
                                                               "Debtor": D("5368365.42")}


def test_iso_codes_are_recognised_in_any_case():
    p = TallyParser({"$": "USD"}, set())
    assert [p._currency(s) for s in ("usd", "USD", "eur", "Gbp", "kes")] == ["USD", "USD", "EUR", "GBP", "KES"]
    with pytest.raises(ValueError):
        p._currency("Rs.")


def test_unmapped_currency_symbol_is_reported():
    parser = TallyParser({}, set())
    parser.parse_vouchers(XML, {}, date(2025, 7, 1), date(2026, 6, 30))
    assert len(parser.issues) == 2 and "Receipt RCT-001 dated 15-Nov-2025, ledger 'Stanbic USD A/c'" in parser.issues[0]


def test_tally_erp9_amount_without_rate():
    p = parse_amount("usd 132.160 @ ? /usd  = ? 0.00")
    assert (p.fc, p.base, p.symbol, p.rate) == (D("132.160"), D("0"), "usd", None)
    assert parse_amount("-usd 50.00 @ ? 3,700.00/usd = -? 185000.00").base == D("-185000")


def test_foreign_amount_without_ugx_value_is_not_read_as_ugx():
    parser = TallyParser({"$": "USD"}, set())
    assert parser._amount("usd 132.16", "x") is None and "without a UGX value" in parser.issues[0]
    assert [parser._amount(t, "y").base for t in ("Ush 1,000.00", "Shs 5", "? 0.00", "-250.50")] == [
        D("1000"), D("5"), D("0"), D("-250.50")]
    assert len(parser.issues) == 1
