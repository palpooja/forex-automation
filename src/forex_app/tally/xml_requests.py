"""XML envelopes for TallyPrime's XML-over-HTTP interface (read-only exports).

Validate these against every TallyPrime release your clients use (README,
calibration checklist). They only export data; nothing here changes Tally."""
from __future__ import annotations

from datetime import date
from xml.sax.saxutils import escape


def _period(from_date: date, to_date: date) -> str:
    """Without TYPE="Date" TallyPrime 7.x silently ignores the dates and uses its own current period."""
    return (f'<SVFROMDATE TYPE="Date">{from_date:%Y%m%d}</SVFROMDATE>'
            f'<SVTODATE TYPE="Date">{to_date:%Y%m%d}</SVTODATE>')


def _envelope(collection_id: str, tdl: str, company: str, from_date: date, to_date: date) -> str:
    return (
        "<ENVELOPE>"
        "<HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST>"
        f"<TYPE>Collection</TYPE><ID>{collection_id}</ID></HEADER>"
        "<BODY><DESC><STATICVARIABLES>"
        f"<SVCURRENTCOMPANY>{escape(company)}</SVCURRENTCOMPANY>"
        f"{_period(from_date, to_date)}"
        "<SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>"
        "</STATICVARIABLES>"
        f"<TDL><TDLMESSAGE>{tdl}</TDLMESSAGE></TDL>"
        "</DESC></BODY></ENVELOPE>"
    )


def _report(report: str, company: str, statics: str = "") -> str:
    """Tally's built-in reports. A custom Ledger collection fetching OpeningBalance/ClosingBalance can
    keep TallyPrime 7.x busy for over half an hour; these standard exports answer in about a second."""
    return (
        "<ENVELOPE><HEADER><TALLYREQUEST>Export Data</TALLYREQUEST></HEADER><BODY><EXPORTDATA><REQUESTDESC>"
        f"<REPORTNAME>{report}</REPORTNAME><STATICVARIABLES>"
        f"<SVCURRENTCOMPANY>{escape(company)}</SVCURRENTCOMPANY>"
        f"<SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>{statics}"
        "</STATICVARIABLES></REQUESTDESC></EXPORTDATA></BODY></ENVELOPE>"
    )


def masters_request(company: str, kind: str) -> str:
    """kind: "Ledgers" (name, parent, opening balance at books beginning) or "Groups"."""
    return _report("List of Accounts", company, f"<ACCOUNTTYPE>{kind}</ACCOUNTTYPE>")


def group_summary_request(company: str, group: str, from_date: date, to_date: date) -> str:
    """Closing balance of each ledger directly under the group (nil balances are not listed)."""
    return _report("Group Summary", company, f"{_period(from_date, to_date)}<GROUPNAME>{escape(group)}</GROUPNAME>")


def vouchers_request(company: str, from_date: date, to_date: date) -> str:
    tdl = (
        '<COLLECTION NAME="FxVouchers" ISMODIFY="No">'
        "<TYPE>Voucher</TYPE>"
        "<FETCH>Date, VoucherNumber, VoucherTypeName, IsCancelled, IsOptional, "
        "AllLedgerEntries.LedgerName, AllLedgerEntries.Amount</FETCH>"
        "</COLLECTION>"
    )
    return _envelope("FxVouchers", tdl, company, from_date, to_date)
