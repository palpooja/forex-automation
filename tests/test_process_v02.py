import re
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from forex_app import wizard
from forex_app.cli import confirm_close
from forex_app.config import load_settings
from forex_app.engine import dataset_fingerprint
from forex_app.tally.client import TallyClient, TallyTimeout
from forex_app.tally import extract
from forex_app.tally.extract import extract_company, month_ranges
from forex_app.tally.parser import TallyParser

START, END = date(2025, 7, 1), date(2026, 6, 30)
LEDGERS = """<ENVELOPE><BODY><DATA><COLLECTION>
<LEDGER NAME="ABC Ltd"><PARENT>Sundry Debtors</PARENT><OPENINGBALANCE>0</OPENINGBALANCE></LEDGER>
<LEDGER NAME="Export Sales"><PARENT>Sales Accounts</PARENT><OPENINGBALANCE>0</OPENINGBALANCE></LEDGER>
</COLLECTION></DATA></BODY></ENVELOPE>"""


def _voucher(day: str, no: str, amount: str) -> str:
    return (f"<VOUCHER><DATE>{day}</DATE><VOUCHERNUMBER>{no}</VOUCHERNUMBER><VOUCHERTYPENAME>Sales</VOUCHERTYPENAME>"
            f"<ALLLEDGERENTRIES.LIST><LEDGERNAME>ABC Ltd</LEDGERNAME><AMOUNT>-{amount}</AMOUNT></ALLLEDGERENTRIES.LIST>"
            f"<ALLLEDGERENTRIES.LIST><LEDGERNAME>Export Sales</LEDGERNAME><AMOUNT>{amount}</AMOUNT>"
            "</ALLLEDGERENTRIES.LIST></VOUCHER>")


VOUCHERS = ("<ENVELOPE><BODY><DATA><COLLECTION>" + _voucher("20260320", "S3", "70.00")
            + _voucher("20250925", "S2", "250.00") + _voucher("20250910", "S1", "100.00")
            + _voucher("20250910", "S1B", "40.00") + "</COLLECTION></DATA></BODY></ENVELOPE>")


class FakeTally:
    """Returns every voucher, not in date order, whatever the dates asked (the parser filters them);
    exports longer than max_days time out."""

    timeout = 5

    def __init__(self, max_days: int | None = None):
        self.max_days, self.waits = max_days, 0

    def is_free(self) -> bool:
        self.waits += 1
        return True

    def post(self, xml: str) -> str:
        if "<ACCOUNTTYPE>Ledgers" in xml:
            return LEDGERS
        if "<ACCOUNTTYPE>Groups" in xml or "Group Summary" in xml or "FxLoadedCompanies" in xml:
            return "<ENVELOPE></ENVELOPE>"
        start, end = (datetime.strptime(re.search(f"<{tag}[^>]*>(\\d{{8}})", xml).group(1), "%Y%m%d").date()
                      for tag in ("SVFROMDATE", "SVTODATE"))
        if self.max_days is not None and (end - start).days > self.max_days:
            raise TallyTimeout("slow")
        return VOUCHERS


def test_month_ranges_cover_the_period_without_gaps():
    months = month_ranges(START, END)
    assert len(months) == 12 and months[0] == (START, date(2025, 7, 31)) and months[-1] == (date(2026, 6, 1), END)
    assert all(a[1] + timedelta(days=1) == b[0] for a, b in zip(months, months[1:]))
    assert month_ranges(date(2025, 7, 15), date(2025, 8, 10)) == [(date(2025, 7, 15), date(2025, 7, 31)),
                                                                  (date(2025, 8, 1), date(2025, 8, 10))]


def test_slow_months_are_split_and_give_the_same_dataset(monkeypatch):
    monkeypatch.setattr(extract, "BUSY_POLL_SECONDS", 0)
    messages = []
    whole, _ = extract_company(FakeTally(), TallyParser({}, set()), "X", START, END, progress=messages.append)
    slow = FakeTally(max_days=10)
    split, vouchers = extract_company(slow, TallyParser({}, set()), "X", START, END, progress=messages.append)
    assert len(vouchers) == 4 and slow.waits > 0 and any("splitting in two" in m for m in messages)
    assert dataset_fingerprint("X", START, END, split) == dataset_fingerprint("X", START, END, whole)
    assert [e.voucher_no for e in split["ABC Ltd"].entries] == ["S1", "S1B", "S2", "S3"]


class EarlierBooksTally(FakeTally):
    def post(self, xml: str) -> str:
        if "FxLoadedCompanies" in xml:
            return '<ENVELOPE><COMPANY NAME="X"><BOOKSFROM>20240701</BOOKSFROM></COMPANY></ENVELOPE>'
        if "Group Summary" in xml and "Sundry Debtors" in xml:
            return ("<ENVELOPE><DSPACCNAME><DSPDISPNAME>ABC Ltd</DSPDISPNAME></DSPACCNAME><DSPACCINFO><DSPCLDRAMT>"
                    "<DSPCLDRAMTA>-460.00</DSPCLDRAMTA></DSPCLDRAMT></DSPACCINFO></ENVELOPE>")
        return super().post(xml)


def test_books_starting_before_the_period_roll_the_opening_forward():
    ledgers, vouchers = extract_company(EarlierBooksTally(), TallyParser({}, set()), "X", date(2025, 9, 15), END,
                                        progress=lambda m: None)
    abc = ledgers["ABC Ltd"]
    assert abc.opening_ugx == 100 + 40 and [e.voucher_no for e in abc.entries] == ["S2", "S3"]
    assert abc.computed_closing_ugx() == abc.tally_closing_ugx == 460 and len(vouchers) == 2


def test_a_single_day_that_still_times_out_stops_the_run():
    with pytest.raises(TallyTimeout, match="01-Jul-2025"):
        extract_company(FakeTally(max_days=-1), TallyParser({}, set()), "X", START, END, progress=lambda m: None)


def test_busy_tally_is_reported_as_busy_not_as_missing(monkeypatch):
    settings = SimpleNamespace(tally_url="http://127.0.0.1:9000")
    monkeypatch.setattr(wizard, "find_tally", lambda url: [])
    monkeypatch.setattr(wizard, "silent_tally_ports", lambda: [9000])
    with pytest.raises(ValueError, match="listening on port 9000 but is not answering"):
        wizard._connect(settings)
    monkeypatch.setattr(wizard, "silent_tally_ports", lambda: [])
    with pytest.raises(ValueError, match="No Tally XML server found"):
        wizard._connect(settings)


def test_close_needs_clean_import_and_nil_forex_line():
    assert all(confirm_close(lambda q: True).values())
    with pytest.raises(ValueError, match="import showed errors"):
        confirm_close(lambda q: "import" not in q)
    with pytest.raises(ValueError, match="must be nil"):
        confirm_close(lambda q: "Unadjusted" not in q)


def test_utf16_requests(monkeypatch):
    sent = {}

    class Resp:
        content = b"<ENVELOPE/>"

        def raise_for_status(self):
            pass

    def fake_post(url, data, headers, timeout):
        sent.update(data=data, headers=headers)
        return Resp()

    monkeypatch.setattr("forex_app.tally.client.requests.post", fake_post)
    TallyClient("http://127.0.0.1:9000", encoding="utf-16").post("<ENVELOPE>Société</ENVELOPE>")
    assert sent["data"].decode("utf-16") == "<ENVELOPE>Société</ENVELOPE>"
    assert sent["headers"]["Content-Type"].endswith("utf-16")


def test_unknown_request_encoding_rejected(tmp_path):
    example = (Path(__file__).parents[1] / "config" / "settings.example.toml").read_text(encoding="utf-8")
    bad = tmp_path / "settings.toml"
    bad.write_text(example.replace('request_encoding = "utf-8"', 'request_encoding = "latin-1"'), encoding="utf-8")
    with pytest.raises(ValueError, match="request_encoding"):
        load_settings(bad)


class OddAmountsTally(FakeTally):
    def post(self, xml: str) -> str:
        return super().post(xml).replace("<AMOUNT>-100.00</AMOUNT>", "<AMOUNT>-100.00 Dr</AMOUNT>").replace(
            "<AMOUNT>250.00</AMOUNT>", "<AMOUNT>usd 250.00</AMOUNT>")


def test_every_unreadable_amount_is_listed_in_one_stop():
    with pytest.raises(ValueError) as ex:
        extract_company(OddAmountsTally(), TallyParser({}, set()), "X", START, END, progress=lambda m: None)
    text = str(ex.value)
    assert "Dr/Cr" in text and "without a UGX value" in text and "S1 dated 10-Sep-2025" in text
