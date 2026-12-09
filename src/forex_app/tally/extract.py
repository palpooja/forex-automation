"""Runs the read-only exports (ledger and group masters, Group Summary closings, vouchers) and returns parsed data.

Vouchers are exported month by month (architecture 5.3): a full-year export of a large
company can keep Tally busy for many minutes. A month that times out is split in two,
down to a single day. Tally keeps working on a request after the app stops waiting, so
after a timeout the app waits until Tally answers again before sending the next one.
Each part is filtered to its own dates, so a voucher is never counted twice, and entries
are put in a fixed order (date, then Tally's order) so any split gives the same dataset."""
from __future__ import annotations

import time
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal

from forex_app.config import Settings
from forex_app.models import ZERO, Ledger
from forex_app.tally.client import TallyClient, TallyTimeout
from forex_app.tally.discovery import loaded_companies
from forex_app.tally.parser import TallyParser, VoucherSummary
from forex_app.tally.xml_requests import group_summary_request, masters_request, vouchers_request

BUSY_LIMIT_SECONDS = 1800
BUSY_POLL_SECONDS = 10


def make_tally(settings: Settings) -> tuple[TallyClient, TallyParser]:
    client = TallyClient(settings.tally_url, settings.tally_timeout, settings.allow_remote_tally,
                         settings.tally_encoding)
    parser = TallyParser(settings.currency_symbols, settings.rules.fx_gain_loss_ledgers,
                         settings.debit_is_negative, settings.rules.monetary_groups | settings.rules.pl_groups | settings.rules.non_monetary_groups,
                         settings.rules.base_currency)
    return client, parser


def month_ranges(from_date: date, to_date: date) -> list[tuple[date, date]]:
    ranges, start = [], from_date
    while start <= to_date:
        nxt = date(start.year + start.month // 12, start.month % 12 + 1, 1)
        ranges.append((start, min(nxt - timedelta(days=1), to_date)))
        start = nxt
    return ranges


def wait_until_free(client: TallyClient, progress=print) -> None:
    progress("    Waiting for Tally to finish the request it is still working on...")
    deadline = time.monotonic() + BUSY_LIMIT_SECONDS
    while not client.is_free():
        if time.monotonic() > deadline:
            raise TallyTimeout("Tally is still busy with an earlier export. Close and reopen Tally (it was only "
                               "reading, nothing is lost), load the company and run again.")
        time.sleep(BUSY_POLL_SECONDS)


def _fixed_order(ledgers: dict[str, Ledger]) -> None:
    keys = sorted((e.voucher_date, e.seq) for lg in ledgers.values() for e in lg.entries)
    rank = {key: n for n, key in enumerate(keys, start=1)}
    for lg in ledgers.values():
        lg.entries = sorted((replace(e, seq=rank[(e.voucher_date, e.seq)]) for e in lg.entries),
                            key=lambda e: e.seq)


def _fold_into_opening(ledgers: dict[str, Ledger], earlier: dict[str, Ledger]) -> None:
    """Master openings are at books beginning; add the vouchers dated before the period."""
    for name, lg in earlier.items():
        target = ledgers.setdefault(name, Ledger(name=name))
        target.opening_ugx += sum((e.ugx for e in lg.entries), ZERO)
        fx = [e for e in lg.entries if e.is_forex]
        if fx:
            target.opening_fc = (target.opening_fc or ZERO) + sum((e.fc for e in fx), ZERO)
            target.opening_currency = target.opening_currency or fx[0].currency


def extract_company(client: TallyClient, parser: TallyParser, company: str, from_date: date,
                    to_date: date, progress=print) -> tuple[dict[str, Ledger], list[VoucherSummary]]:
    started = time.monotonic()
    ledgers = parser.parse_ledgers(client.post(masters_request(company, "Ledgers")))
    if not ledgers:
        raise ValueError(f"No ledgers returned for {company!r}. Is the company open in Tally and the name exact?")
    groups = parser.parse_groups(client.post(masters_request(company, "Groups")))
    parents = {name: lg.group for name, lg in ledgers.items()}
    closing: dict[str, Decimal] = {}
    for group in sorted({p for p in parents.values() if p}):
        summary = parser.parse_group_summary(client.post(group_summary_request(company, group, from_date, to_date)))
        closing |= {name: amount for name, amount in summary.items() if parents.get(name) == group}
    for name, lg in ledgers.items():
        lg.group = parser.group_of(parents[name], groups)
        lg.tally_closing_ugx = closing.get(name, ZERO) if parents[name] else None
    progress(f"  Ledgers: {len(ledgers)}, groups: {len(groups)} ({time.monotonic() - started:.0f}s)")
    books_from = next((c.books_from for c in loaded_companies(client) if c.name == company), None)
    if books_from and books_from < from_date:
        progress(f"  Books begin {books_from:%d-%b-%Y}: reading earlier vouchers to roll the opening balances forward")
        earlier: dict[str, Ledger] = {}
        _vouchers(client, parser, company, books_from, from_date - timedelta(days=1), earlier, progress)
        _fold_into_opening(ledgers, earlier)
    vouchers = _vouchers(client, parser, company, from_date, to_date, ledgers, progress)
    if parser.issues:
        shown = "\n  - ".join(parser.issues[:15])
        more = f"\n  ... and {len(parser.issues) - 15} more" if len(parser.issues) > 15 else ""
        raise ValueError(f"Tally sent {len(parser.issues)} amount(s) the app cannot read safely, so nothing was "
                         f"calculated:\n  - {shown}{more}\nSend this list to the app owner.")
    _fixed_order(ledgers)
    return ledgers, vouchers


def _vouchers(client: TallyClient, parser: TallyParser, company: str, from_date: date, to_date: date,
              ledgers: dict[str, Ledger], progress) -> list[VoucherSummary]:
    vouchers: list[VoucherSummary] = []
    pending = month_ranges(from_date, to_date)
    while pending:
        start, end = pending.pop(0)
        started = time.monotonic()
        try:
            xml = client.post(vouchers_request(company, start, end))
        except TallyTimeout:
            if start == end:
                raise TallyTimeout(f"Tally could not export the vouchers of {start:%d-%b-%Y} within {client.timeout}s"
                                   " - raise tally.timeout_seconds in settings.toml") from None
            progress(f"  Vouchers {start:%d-%b-%Y} to {end:%d-%b-%Y}: too slow, splitting in two")
            wait_until_free(client, progress)
            middle = start + (end - start) // 2
            pending[:0] = [(start, middle), (middle + timedelta(days=1), end)]
            continue
        part = parser.parse_vouchers(xml, ledgers, start, end, seq_start=sum(v.line_count for v in vouchers))
        vouchers += part
        progress(f"  Vouchers {start:%d-%b-%Y} to {end:%d-%b-%Y}: {len(part)} ({time.monotonic() - started:.0f}s)")
    return vouchers
