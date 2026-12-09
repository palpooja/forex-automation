#!/usr/bin/env python3
"""part4_final.py - guided run that auto-detects the open Tally (ERP 9 / Prime), does the forex
working and stops for human approval at G1-G5. Run from the forex_automation folder."""
from pathlib import Path

FILES: dict[str, str] = {}


def add(path: str, content: str) -> None:
    FILES[path] = content.lstrip("\n")


add("src/forex_app/__main__.py", r'''
import sys

if __name__ == "__main__":
    if len(sys.argv) == 1 or sys.argv[1] in ("run", "wizard"):
        from forex_app.wizard import main
        raise SystemExit(main(sys.argv[2:]))
    from forex_app.cli import main
    raise SystemExit(main())
''')

add("pyproject.toml", r'''
[build-system]
requires = ["setuptools>=68"]
build-backend = "setuptools.build_meta"

[project]
name = "forex-app"
version = "0.3.3"
description = "Forex gain/loss automation for Tally.ERP 9 and TallyPrime (UGX)"
requires-python = ">=3.11"
dependencies = [
  "requests>=2.32", "defusedxml>=0.7.1", "openpyxl>=3.1", "msal>=1.28",
  "msal-extensions>=1.2", "keyring>=25.0", "cryptography>=42.0",
]

[project.scripts]
forex-app = "forex_app.cli:main"
forex-wizard = "forex_app.wizard:main"

[tool.setuptools.packages.find]
where = ["src"]

[tool.pytest.ini_options]
pythonpath = ["src"]
testpaths = ["tests"]
''')

add("config/settings.example.toml", r'''
# Copy to config/settings.toml (or %APPDATA%\ForexAutomation\settings.toml) and edit. No secrets here.

[tally]
url = "http://127.0.0.1:9000"     # tried first; the guided run also finds Tally on other ports
allow_remote = false
timeout_seconds = 300             # per request; vouchers are read by month and a slower month is split in two
debit_is_negative = true          # confirm in calibration
request_encoding = "utf-8"        # "utf-16" if non-English company or ledger names fail in calibration

[currency_symbols]                # Tally currency symbol -> ISO code
"$" = "USD"
"€" = "EUR"
"£" = "GBP"
"KSh" = "KES"

[rules]
rule_version = "2026.1"
base_currency = "UGX"
zero_opening_policy = "review"
materiality_ugx = 5000000
fx_gain_loss_ledgers = ["Realised Exchange Gain/Loss", "Unrealised Exchange Gain/Loss", "Exchange Fluctuation Gain/Loss"]
monetary_groups = ["Sundry Debtors", "Sundry Creditors", "Bank Accounts", "Bank OD A/c", "Cash-in-Hand", "Loans (Liability)", "Secured Loans", "Unsecured Loans", "Deposits (Asset)"]
pl_groups = ["Sales Accounts", "Purchase Accounts", "Direct Expenses", "Indirect Expenses", "Direct Incomes", "Indirect Incomes"]

[journal]
realised_ledger = "Realised Exchange Gain/Loss"
unrealised_ledger = "Unrealised Exchange Gain/Loss"
voucher_type = "Journal"
import_format_validated = false   # set true only after a clean test import (Appendix A)

[approvals]
mode = "local"                    # "local" = approvers sign off on this PC; "server" = central approval service
identity = "typed"                # local only: "typed" (pilot) or "windows" (approver signs in with own Windows account)

[runs]
folder = "runs"                   # keep client workings where firm policy says, not personal OneDrive

[server]
base_url = "https://forex-approvals.yourfirm.example"
verify_tls = true

[auth]
tenant_id = "00000000-0000-0000-0000-000000000000"
client_id = "00000000-0000-0000-0000-000000000000"
api_scope = "api://forex-approvals/access_as_user"
''')

add("src/forex_app/tally/parser.py", r'''
"""Parses Tally XML responses (Tally.ERP 9 and TallyPrime) into Ledger / Entry objects.

Tally XML shows debits as negative (configurable); everything is converted to Dr = +, Cr = -.
Currency symbols may sit before or after the amount (ERP 9 currency-master option).
Unknown formats, Dr/Cr suffixes or unmapped symbols raise ValueError - the run stops."""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

import defusedxml.ElementTree as ET

from forex_app.models import Entry, Ledger

_NUM = r"[\d,]*\.?\d+"
_SYM = r"[^\d\s@=/.,()-][^\d\s@=/()-]*"
_FX = re.compile(
    r"^\s*(?P<fsign>-)?\s*(?P<fsym>" + _SYM + r")?\s*(?P<fsign2>-)?\s*(?P<fc>" + _NUM + r")\s*(?P<fsym2>" + _SYM + r")?"
    r"\s*@\s*(?P<rsym>" + _SYM + r")?\s*(?P<rate>" + _NUM + r")\s*(?P<rsym2>" + _SYM + r")?\s*/\s*(?P<per>[^\s=]+)\s*=\s*"
    r"(?P<bsign>-)?\s*(?P<bsym>" + _SYM + r")?\s*(?P<bsign2>-)?\s*(?P<base>" + _NUM + r")\s*(?P<bsym2>" + _SYM + r")?\s*$"
)
_PLAIN = re.compile(
    r"^\s*(?P<sign>-)?\s*(?:" + _SYM + r"\s*)?(?P<sign2>-)?\s*(?P<num>" + _NUM + r")\s*(?:" + _SYM + r")?\s*$"
)
_DRCR = re.compile(r"\b(Dr|Cr)\.?\s*$", re.IGNORECASE)
_XML_DECL = re.compile(r"^\s*<\?xml[^>]*\?>")
_BAD_REFS = re.compile(r"&#(?:0*(?:[0-8]|1[124-9]|2\d|3[01])|x0*(?:[0-8bcef]|1[0-9a-f]));", re.IGNORECASE)
_BAD_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


@dataclass(frozen=True)
class ParsedAmount:
    base: Decimal
    fc: Decimal | None = None
    symbol: str | None = None
    rate: Decimal | None = None


@dataclass(frozen=True)
class VoucherSummary:
    voucher_date: date
    voucher_no: str
    voucher_type: str
    total_ugx: Decimal
    line_count: int


def _num(text: str) -> Decimal:
    return Decimal(text.replace(",", ""))


def parse_amount(text: str | None) -> ParsedAmount | None:
    if text is None or not text.strip():
        return None
    if _DRCR.search(text):
        raise ValueError(f"Dr/Cr amount text is not supported (sign would be guessed): {text!r}")
    m = _FX.match(text)
    if m:
        fc, base = _num(m["fc"]), _num(m["base"])
        if m["fsign"] or m["fsign2"]:
            fc = -fc
        if m["bsign"] or m["bsign2"]:
            base = -base
        symbol = (m["fsym"] or m["fsym2"] or m["per"]).strip()
        return ParsedAmount(base=base, fc=fc, symbol=symbol, rate=_num(m["rate"]))
    m = _PLAIN.match(text)
    if m:
        value = _num(m["num"])
        return ParsedAmount(base=-value if (m["sign"] or m["sign2"]) else value)
    raise ValueError(f"Unrecognised Tally amount format: {text!r}")


def _clean(xml_text: str) -> str:
    text = _XML_DECL.sub("", xml_text.lstrip("\ufeff"), count=1)
    return _BAD_CHARS.sub("", _BAD_REFS.sub("", text))


def _text(el, tag: str) -> str | None:
    child = el.find(tag)
    if child is None or child.text is None:
        return None
    return child.text.strip() or None


def _yes(value: str | None) -> bool:
    return (value or "").strip().lower() == "yes"


class TallyParser:
    def __init__(self, currency_symbols: dict[str, str], fx_gain_loss_ledgers, debit_is_negative: bool = True):
        self.currency_symbols = dict(currency_symbols)
        self.fx_gain_loss_ledgers = set(fx_gain_loss_ledgers)
        self.debit_is_negative = debit_is_negative

    def _signed(self, value: Decimal) -> Decimal:
        return -value if self.debit_is_negative else value

    def _currency(self, symbol: str | None) -> str:
        if symbol in self.currency_symbols:
            return self.currency_symbols[symbol]
        if symbol in self.currency_symbols.values():
            return symbol
        raise ValueError(f"Currency symbol {symbol!r} is not mapped - add it under [currency_symbols] in settings.toml")

    def parse_ledgers(self, xml_text: str) -> dict[str, Ledger]:
        root = ET.fromstring(_clean(xml_text))
        ledgers: dict[str, Ledger] = {}
        for el in root.iter("LEDGER"):
            name = el.get("NAME") or _text(el, "NAME")
            if not name:
                continue
            ledger = Ledger(name=name, group=_text(el, "PRIMARYGROUP") or _text(el, "PARENT") or "")
            opening = parse_amount(_text(el, "OPENINGBALANCE"))
            if opening is not None:
                ledger.opening_ugx = self._signed(opening.base)
                if opening.fc is not None:
                    ledger.opening_fc = self._signed(opening.fc)
                    ledger.opening_currency = self._currency(opening.symbol)
            closing = parse_amount(_text(el, "CLOSINGBALANCE"))
            if closing is not None:
                ledger.tally_closing_ugx = self._signed(closing.base)
                if closing.fc is not None:
                    ledger.tally_closing_fc = self._signed(closing.fc)
            ledgers[name] = ledger
        return ledgers

    def parse_vouchers(self, xml_text: str, ledgers: dict[str, Ledger],
                       from_date: date, to_date: date, seq_start: int = 0) -> list[VoucherSummary]:
        root = ET.fromstring(_clean(xml_text))
        summaries: list[VoucherSummary] = []
        seq = seq_start
        for v in root.iter("VOUCHER"):
            if _yes(_text(v, "ISCANCELLED")) or _yes(_text(v, "ISOPTIONAL")):
                continue
            raw_date = _text(v, "DATE")
            if raw_date is None:
                raise ValueError("Voucher without DATE in the Tally export")
            vdate = datetime.strptime(raw_date, "%Y%m%d").date()
            if not from_date <= vdate <= to_date:
                continue
            vno, vtype = _text(v, "VOUCHERNUMBER") or "", _text(v, "VOUCHERTYPENAME") or ""
            lines = []
            for le in v.findall("ALLLEDGERENTRIES.LIST"):
                name, amount = _text(le, "LEDGERNAME"), parse_amount(_text(le, "AMOUNT"))
                if name and amount is not None:
                    lines.append((name, amount))
            adjustment_voucher = any(n in self.fx_gain_loss_ledgers for n, _ in lines)
            total = Decimal("0")
            for name, amount in lines:
                seq += 1
                fc = self._signed(amount.fc) if amount.fc is not None else None
                currency = self._currency(amount.symbol) if amount.fc is not None else None
                ugx = self._signed(amount.base)
                total += ugx
                ledgers.setdefault(name, Ledger(name=name)).entries.append(Entry(
                    voucher_date=vdate, voucher_no=vno, voucher_type=vtype, ugx=ugx, fc=fc, currency=currency,
                    is_fx_adjustment=adjustment_voucher or (fc is not None and fc == 0), seq=seq))
            summaries.append(VoucherSummary(vdate, vno, vtype, total, len(lines)))
        return summaries
''')

add("src/forex_app/tally/discovery.py", r'''
"""Finds the Tally running on this PC (Tally.ERP 9 or TallyPrime), the companies loaded
in it, and a default financial year. Read-only and localhost only."""
from __future__ import annotations

import csv
import io
import re
import subprocess
from dataclasses import dataclass
from datetime import date, datetime, timedelta

import defusedxml.ElementTree as ET
import requests

from forex_app.tally.client import TallyClient
from forex_app.tally.parser import _clean, _text

COMMON_PORTS = (9000, 9999, 9001, 9002, 9090)
COMPANIES_REQUEST = (
    "<ENVELOPE><HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST><TYPE>Collection</TYPE>"
    "<ID>FxLoadedCompanies</ID></HEADER><BODY><DESC><STATICVARIABLES>"
    "<SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT></STATICVARIABLES><TDL><TDLMESSAGE>"
    '<COLLECTION NAME="FxLoadedCompanies" ISMODIFY="No"><TYPE>Company</TYPE>'
    "<FETCH>Name, StartingFrom, BooksFrom</FETCH></COLLECTION>"
    "</TDLMESSAGE></TDL></DESC></BODY></ENVELOPE>"
)


@dataclass(frozen=True)
class TallyInstance:
    url: str
    port: int
    product: str
    banner: str
    exposed: bool


@dataclass(frozen=True)
class Company:
    name: str
    starting_from: date | None
    books_from: date | None


def _listening() -> dict[int, bool]:
    """Ports a running tally*.exe listens on -> True if reachable from the network."""
    try:
        tasks = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, text=True, timeout=15).stdout
        pids = {row[1] for row in csv.reader(io.StringIO(tasks)) if len(row) > 1 and row[0].lower().startswith("tally")}
        if not pids:
            return {}
        netstat = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True, text=True, timeout=15).stdout
    except (OSError, subprocess.SubprocessError):
        return {}
    ports: dict[int, bool] = {}
    for line in netstat.splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[0].upper() == "TCP" and parts[-1] in pids and parts[2].endswith((":0", ":*")):
            address, _, port = parts[1].rpartition(":")
            if port.isdigit():
                ports[int(port)] = ports.get(int(port), False) or address not in ("127.0.0.1", "[::1]")
    return ports


def _product(text: str) -> str:
    low = text.lower()
    if "erp 9" in low or "erp9" in low:
        return "Tally.ERP 9"
    if "prime" in low:
        return "TallyPrime"
    return "Tally"


def probe(port: int, exposed: bool = False) -> TallyInstance | None:
    url = f"http://127.0.0.1:{port}"
    try:
        text = requests.get(url, timeout=10).text or ""
    except requests.RequestException:
        return None
    if "running" not in text.lower():
        try:
            if "<ENVELOPE" not in TallyClient(url, timeout=10).post(COMPANIES_REQUEST).upper():
                return None
        except Exception:
            return None
    banner = re.sub(r"<[^>]+>", " ", text).strip()[:80] or "Tally XML server"
    return TallyInstance(url, port, _product(text), banner, exposed)


def find_tally(configured_url: str | None = None) -> list[TallyInstance]:
    listening = _listening()
    candidates: list[int] = []
    if configured_url:
        m = re.search(r":(\d+)", configured_url.split("//", 1)[-1])
        if m:
            candidates.append(int(m.group(1)))
    candidates += sorted(listening) + list(COMMON_PORTS)
    found, seen = [], set()
    for port in candidates:
        if port not in seen:
            seen.add(port)
            instance = probe(port, listening.get(port, False))
            if instance:
                found.append(instance)
    return found


def silent_tally_ports() -> list[int]:
    """Ports a running Tally listens on; after find_tally found nothing, these did not answer (Tally busy)."""
    return sorted(_listening())


def _date(value: str | None) -> date | None:
    for fmt in ("%Y%m%d", "%d-%b-%Y", "%d-%b-%y"):
        try:
            return datetime.strptime((value or "").strip(), fmt).date()
        except ValueError:
            continue
    return None


def loaded_companies(client: TallyClient) -> list[Company]:
    root = ET.fromstring(_clean(client.post(COMPANIES_REQUEST)))
    companies: list[Company] = []
    for el in root.iter("COMPANY"):
        name = el.get("NAME") or _text(el, "NAME")
        if name and all(c.name != name for c in companies):
            companies.append(Company(name, _date(_text(el, "STARTINGFROM")), _date(_text(el, "BOOKSFROM"))))
    return companies


def default_period(company: Company | None, today: date) -> tuple[date, date]:
    """Last completed financial year, using the company's year-start day and month."""
    start = company.starting_from if company and company.starting_from else date(today.year, 7, 1)

    def anniversary(year: int) -> date:
        try:
            return date(year, start.month, start.day)
        except ValueError:
            return date(year, start.month, 28)

    year = today.year
    if anniversary(year) - timedelta(days=1) >= today:
        year -= 1
    return anniversary(year - 1), anniversary(year) - timedelta(days=1)
''')

add("src/forex_app/approvals/gates.py", r'''
"""Human approval gates G1-G5.

LocalGates  - the approver comes to this PC. Shows what is being approved, identifies the
              approver (typed name for pilots, or a real Windows sign-in), enforces
              maker-checker, binds the decision to the data hash and writes the audit log.
ServerGates - submits to the central approval service and waits for the decision
              (approvers use their own Microsoft login there). Use this in production."""
from __future__ import annotations

import getpass
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path

from forex_app.approvals.client import ApprovalClient, ApprovalError
from forex_app.audit.log import AuditLog

GATE_INFO = {
    "G1": ("Closing rates", "Rate checker", "Check each rate and date against the URA source."),
    "G2": ("Scope review", "Reviewer", "Check every ledger not calculated, every recorded decision and last year's"
                                       " reversal status."),
    "G3": ("Working sign-off", "Reviewer", "Review the A-H working, remarks and items above materiality."),
    "G4": ("Posting approval", "Partner", "Approve the journals that will be imported into Tally."),
    "G5": ("Close and lock", "Reviewer", "Confirm Diff = 0, the import showed no errors (Tally.imp / import"
                                         " summary) and the Unadjusted Forex Gain/Loss line is nil."),
}


class Rejected(RuntimeError):
    """A gate was rejected, or no eligible approver was identified."""


def windows_logon_ok(account: str, password: str) -> bool:
    import ctypes
    from ctypes import wintypes
    if "\\" in account:
        domain, user = account.split("\\", 1)
    elif "@" in account:
        domain, user = None, account
    else:
        domain, user = ".", account
    token = wintypes.HANDLE()
    ok = ctypes.windll.advapi32.LogonUserW(user, domain, password, 3, 0, ctypes.byref(token))
    if ok:
        ctypes.windll.kernel32.CloseHandle(token)
    return bool(ok)


def _show(gate: str, summary: str, files) -> None:
    title, role, guidance = GATE_INFO[gate]
    print("\n" + "=" * 78 + f"\nAPPROVAL REQUIRED - {gate} {title} (approver: {role})\n" + "=" * 78)
    print(summary)
    print(f"\nWhat to check: {guidance}")
    for f in files:
        print(f"Review file:   {f}")


class LocalGates:
    def __init__(self, run_dir: Path, preparers: set[str], identity: str = "typed"):
        if identity not in ("typed", "windows"):
            raise ValueError("approvals.identity must be 'typed' or 'windows'")
        self.path = Path(run_dir) / "approvals.json"
        self.audit = AuditLog(Path(run_dir) / "audit.jsonl")
        self.preparers = {p.lower() for p in preparers if p}
        self.identity = identity
        self.records = json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else {}

    def approved(self, gate: str, artifact_hash: str) -> bool:
        rec = self.records.get(gate)
        return bool(rec and rec["state"] == "APPROVED" and rec["artifact_hash"] == artifact_hash)

    def request(self, gate: str, artifact_hash: str, summary: str, files=()) -> str:
        if self.approved(gate, artifact_hash):
            print(f"{gate} already approved by {self.records[gate]['approver']} - continuing.")
            return self.records[gate]["approver"]
        _show(gate, summary, files)
        if files and hasattr(os, "startfile") and input("Open the review file(s) now? (y/n): ").strip().lower() == "y":
            for f in files:
                os.startfile(str(f))
        input(f"\nHand over to the {GATE_INFO[gate][1].lower()} and press Enter when they are ready...")
        approver = self._identify(gate)
        answer = ""
        while answer not in ("APPROVE", "REJECT"):
            answer = input("Type APPROVE or REJECT: ").strip().upper()
        comment = input("Comment (required to reject): ").strip()
        while answer == "REJECT" and not comment:
            comment = input("A rejection needs a comment: ").strip()
        state = "APPROVED" if answer == "APPROVE" else "REJECTED"
        self.records[gate] = {"state": state, "approver": approver, "artifact_hash": artifact_hash,
                              "comment": comment, "at": datetime.now(timezone.utc).isoformat(),
                              "identity": self.identity}
        self.path.write_text(json.dumps(self.records, indent=2), encoding="utf-8")
        self.audit.append(approver, f"{gate}_{state.lower()}",
                          {"artifact_hash": artifact_hash, "comment": comment, "identity": self.identity})
        if state == "REJECTED":
            raise Rejected(f"{gate} rejected by {approver}: {comment}")
        print(f"{gate} approved by {approver}.")
        return approver

    def _identify(self, gate: str) -> str:
        role = GATE_INFO[gate][1]
        for _ in range(3):
            if self.identity == "windows":
                account = input(f"{role}'s Windows account (DOMAIN\\user or user@firm): ").strip()
                password = getpass.getpass("Password (not shown): ")
                try:
                    ok = windows_logon_ok(account, password)
                except (AttributeError, OSError):
                    raise Rejected("Windows sign-in check is only available on Windows") from None
                name = account.split("\\")[-1].split("@")[0].lower()
                if not ok:
                    print("  Sign-in failed.")
                    continue
            else:
                name = input(f"{role}'s full name: ").strip().lower()
                if not name or input(f"Confirm you are acting as {role} for this approval (yes/no): ").strip().lower() != "yes":
                    print("  A named approver who confirms the role is required.")
                    continue
            if name in self.preparers:
                print("  Maker-checker: the preparer cannot approve their own work.")
                continue
            return name
        raise Rejected(f"No eligible approver identified for {gate}")


class ServerGates:
    def __init__(self, client: ApprovalClient, run_id: str, run_dir: Path, user: str, poll_seconds: int = 30):
        self.client, self.run_id, self.user, self.poll = client, run_id, user, poll_seconds
        self.audit = AuditLog(Path(run_dir) / "audit.jsonl")

    def approved(self, gate: str, artifact_hash: str) -> bool:
        try:
            self.client.require_approved(self.run_id, gate, artifact_hash)
            return True
        except ApprovalError:
            return False

    def request(self, gate: str, artifact_hash: str, summary: str, files=()) -> str:
        status = self.client.status(self.run_id, gate)
        if status.get("state") == "APPROVED" and status.get("artifact_hash") == artifact_hash:
            return status.get("decided_by", "")
        if not (status.get("state") == "PENDING" and status.get("artifact_hash") == artifact_hash):
            _show(gate, summary, files)
            self.client.submit(self.run_id, gate, artifact_hash, summary)
            self.audit.append(self.user, f"submit_{gate}", {"artifact_hash": artifact_hash})
            print("Put the review file(s) in the client's SharePoint folder for the approver.")
        print(f"Waiting for the {GATE_INFO[gate][1].lower()} to decide {gate} (checks every {self.poll}s; "
              "Ctrl+C pauses - resume later)...")
        while True:
            status = self.client.status(self.run_id, gate)
            if status.get("artifact_hash") == artifact_hash and status.get("state") == "APPROVED":
                print(f"{gate} approved by {status.get('decided_by')}.")
                return status.get("decided_by", "")
            if status.get("artifact_hash") == artifact_hash and status.get("state") == "REJECTED":
                raise Rejected(f"{gate} rejected by {status.get('decided_by')}: {status.get('comment')}")
            time.sleep(self.poll)
''')

add("src/forex_app/wizard.py", r'''
"""Guided forex run - the default when ForexApp.exe or `python -m forex_app` starts.

Finds whichever Tally is open, lets you pick the loaded company and period, extracts
read-only, calculates the working and stops at every human approval gate (G1-G5).
Each step is repeatable: resume with  python -m forex_app run --run <folder>."""
from __future__ import annotations

import argparse
import csv
import getpass
import json
import re
import shutil
import sys
import tomllib
import uuid
from datetime import date, datetime, timezone
from pathlib import Path

from forex_app import __version__
from forex_app.approvals.gates import LocalGates, Rejected, ServerGates
from forex_app.audit.log import AuditLog
from forex_app.checks import ChecksFailed, closing_balance_check, forex_ledgers, require_all, voucher_balance_check
from forex_app.cli import _date, _input, _load_extract, _load_run, _save_run, confirm_close
from forex_app.config import Settings, default_config_path, load_settings
from forex_app.engine import (build_working, dataset_fingerprint, open_review_items, scope_fingerprint,
                              working_fingerprint)
from forex_app.inputs import load_overrides, load_prior, load_rates
from forex_app.models import ZERO, CheckResult, Status, ledgers_to_dict
from forex_app.reports.excel_report import excel_parity_check, write_working
from forex_app.reports.jv_builder import (build_journals, expected_balances, journals_fingerprint, to_tally_xml,
                                          write_journals_csv)
from forex_app.rules.classify import scope_ledgers
from forex_app.security.crypto_store import write_encrypted
from forex_app.security.integrity import canonical_hash, file_sha256
from forex_app.tally.client import TallyClient
from forex_app.tally.discovery import default_period, find_tally, loaded_companies, probe, silent_tally_ports
from forex_app.tally.extract import extract_company
from forex_app.tally.parser import TallyParser

_CURRENT_RUN: Path | None = None


class Paused(Exception):
    pass


def ask(prompt: str, default: str | None = None, pattern: str | None = None) -> str:
    while True:
        value = input(f"{prompt} [{default}]: " if default else f"{prompt}: ").strip() or (default or "")
        if value and (pattern is None or re.fullmatch(pattern, value)):
            return value
        print("    Please enter a valid value.")


def yes(prompt: str) -> bool:
    return ask(f"{prompt} (y/n)", pattern=r"[YyNn]").lower() == "y"


def choose(prompt: str, options: list[str]) -> int:
    for i, option in enumerate(options, 1):
        print(f"  {i}. {option}")
    while True:
        n = int(ask(prompt, pattern=r"\d+"))
        if 1 <= n <= len(options):
            return n - 1
        print("    Pick a number from the list.")


def _extra(config: Path | None) -> dict:
    with open(config or default_config_path(), "rb") as fh:
        raw = tomllib.load(fh)
    approvals = raw.get("approvals", {})
    return {"mode": approvals.get("mode", "local"), "identity": approvals.get("identity", "typed"),
            "runs": Path(raw.get("runs", {}).get("folder", "runs")),
            "validated_import": bool(raw.get("journal", {}).get("import_format_validated", False))}


def _show_checks(checks: list[CheckResult]) -> None:
    for c in checks:
        print(f"  [{'PASS' if c.passed else 'FAIL'}] {c.name}: {c.details}")


def _parser(settings: Settings) -> TallyParser:
    return TallyParser(settings.currency_symbols, settings.rules.fx_gain_loss_ledgers, settings.debit_is_negative)


def _connect(settings: Settings):
    print("\nLooking for Tally on this PC...")
    found = find_tally(settings.tally_url)
    busy = [] if found else silent_tally_ports()
    if busy:
        raise ValueError(
            f"Tally is running and listening on port {', '.join(map(str, busy))} but is not answering.\n"
            "  Tally is busy or waiting on screen: a company still loading or being repaired, a long report, or an\n"
            "  open message box. Wait until Tally shows Gateway of Tally and responds to the keyboard, then run again.\n"
            "  If Windows shows Tally as 'Not Responding' for a long time, close it, reopen it, load the company\n"
            "  and run again.")
    if not found:
        raise ValueError(
            "No Tally XML server found on this PC.\n"
            "  Tally.ERP 9: Gateway of Tally > F12: Configure > Advanced Configuration > 'Tally.ERP 9 is acting as'"
            " = Both, Enable ODBC server = Yes, Port = 9000; accept the restart.\n"
            "  TallyPrime: F1 (Help) > Settings > Connectivity > Client/Server configuration > acts as Both; restart.\n"
            "  Then load the client's company and run again.")
    inst = found[0] if len(found) == 1 else found[choose("Which Tally?", [f"{i.product} on port {i.port}" for i in found])]
    print(f"Connected: {inst.product} on port {inst.port} ({inst.banner})")
    if inst.exposed:
        print("  WARNING: this Tally port is reachable from the network, not only this PC. Ask IT to firewall it,"
              " or set Tally back to 'acting as None' after this run.")
    return inst


def _fresh(settings: Settings, run: dict):
    inst = probe(run["tally"]["port"]) or _connect(settings)
    if inst.product != run["tally"]["product"]:
        print(f"  Note: connected to {inst.product}; the run was extracted from {run['tally']['product']}.")
    ledgers, _ = extract_company(TallyClient(inst.url, settings.tally_timeout, encoding=settings.tally_encoding),
                                 _parser(settings), run["company"], _date(run["from"]), _date(run["to"]))
    return ledgers


def _new_run(settings: Settings, extra: dict, preparer: str, server) -> tuple[Path, dict]:
    inst = _connect(settings)
    client = TallyClient(inst.url, settings.tally_timeout, encoding=settings.tally_encoding)
    companies = loaded_companies(client)
    if not companies:
        raise ValueError("No company is loaded in Tally. Load the client's company (preferably a copy) and run again.")
    company = companies[0] if len(companies) == 1 else companies[choose("Which company?", [c.name for c in companies])]
    print(f"Company: {company.name}")
    start, end = default_period(company, date.today())
    if not yes(f"Period {start:%d-%b-%Y} to {end:%d-%b-%Y} - is this correct?"):
        start = date.fromisoformat(ask("From date (YYYY-MM-DD)", pattern=r"\d{4}-\d{2}-\d{2}"))
        end = date.fromisoformat(ask("To date (YYYY-MM-DD)", pattern=r"\d{4}-\d{2}-\d{2}"))
        if start >= end:
            raise ValueError("From date must be before To date")
    client_id = ask("Client code (letters, digits, - or _)", pattern=r"[A-Za-z0-9_-]{2,30}")
    release = ask(f"{inst.product} release from F1: Help > About (e.g. 6.6.3)", pattern=r".*\d.*")
    print("\nExtracting from Tally (read-only)...")
    ledgers, vouchers = extract_company(client, _parser(settings), company.name, start, end)
    fx = forex_ledgers(ledgers)
    checks = [voucher_balance_check(vouchers), closing_balance_check(ledgers, fx)]
    _show_checks(checks)
    require_all(checks)
    dataset_hash = dataset_fingerprint(company.name, start, end, ledgers)
    run_id = (server[0].create_run(client_id, company.name, f"{start}..{end}", dataset_hash,
                                   settings.rules.rule_version) if server else str(uuid.uuid4()))
    run_dir = extra["runs"] / f"{client_id}_{end:%Y%m%d}_{datetime.now():%Y%m%d-%H%M%S}"
    run_dir.mkdir(parents=True)
    write_encrypted(run_dir / "extract.enc", json.dumps(ledgers_to_dict(ledgers)).encode("utf-8"))
    run = {"run_id": run_id, "client_id": client_id, "company": company.name, "from": start.isoformat(),
           "to": end.isoformat(), "dataset_hash": dataset_hash, "rule_version": settings.rules.rule_version,
           "app_version": __version__, "prepared_by": preparer, "windows_user": getpass.getuser().lower(),
           "approval_mode": f"{extra['mode']}/{extra['identity']}" if not server else "server",
           "tally": {"product": inst.product, "port": inst.port, "banner": inst.banner, "release": release},
           "inputs": {}, "artifacts": {}, "flags": {}}
    _save_run(run_dir, run)
    AuditLog(run_dir / "audit.jsonl").append(preparer, "extract", {
        "run_id": run_id, "dataset_hash": dataset_hash, "tally": inst.product, "vouchers": len(vouchers)})
    print(f"Extract OK: {len(vouchers)} vouchers, {len(fx)} forex ledgers.\nRun folder: {run_dir.resolve()}")
    return run_dir, run


def _redo(run_dir: Path, run: dict, items: list[str]) -> None:
    if items and run.get("flags", {}).get("released"):
        raise ValueError("Journals were already released for this run - start a new run instead of --redo")
    names = {"rates": ("rates.csv", "rates"), "prior": ("prior_year.csv", "prior"), "decisions": ("overrides.csv", "overrides")}
    for item in items:
        file_name, key = names[item]
        (run_dir / file_name).unlink(missing_ok=True)
        run.setdefault("inputs", {}).pop(key, None)
        if item == "prior":
            run.setdefault("flags", {}).pop("prior", None)
    if items:
        _save_run(run_dir, run)


def _currencies(ledgers) -> list[str]:
    found = {e.currency for lg in ledgers.values() for e in lg.entries if e.is_forex and not e.is_fx_adjustment}
    found |= {lg.opening_currency for lg in ledgers.values() if lg.opening_fc and lg.opening_currency}
    return sorted(c for c in found if c)


def _rates(run_dir: Path, run: dict, currencies: list[str], gates) -> None:
    path = run_dir / "rates.csv"
    end = _date(run["to"])
    if not path.exists():
        print(f"\nClosing rates at {end:%d-%b-%Y} (UGX for 1 unit). Currencies found: {', '.join(currencies)}")
        source = ask("Where are these rates from (e.g. URA website, screenshot ref)")
        with open(path, "w", newline="", encoding="utf-8") as fh:
            writer = csv.writer(fh)
            writer.writerow(["currency", "rate", "rate_date", "source"])
            for ccy in currencies:
                rate = ask(f"  {ccy} closing rate", pattern=r"[0-9][0-9,]*(\.[0-9]+)?").replace(",", "")
                writer.writerow([ccy, rate, end.isoformat(), source])
    rates = load_rates(path)
    missing = set(currencies) - set(rates)
    if missing:
        raise ValueError(f"rates.csv has no rate for {sorted(missing)} - resume with --redo rates")
    if any(r.rate_date != end for r in rates.values()):
        raise ValueError("Every rate date must equal the period end - resume with --redo rates")
    sha = file_sha256(path)
    run["inputs"]["rates"] = {"path": str(path.resolve()), "sha256": sha}
    _save_run(run_dir, run)
    summary = "\n".join(f"  {c}: {r.rate:,} UGX on {r.rate_date:%d-%b-%Y} (source: {r.source})"
                        for c, r in sorted(rates.items()))
    gates.request("G1", sha, summary, [path])


def _prior(run_dir: Path, run: dict) -> None:
    if "prior" in run["flags"]:
        return
    print("\nLast year's unrealised forex entries are reversed this year.")
    print("  CSV columns: ledger, ly_unrealised (Dr +, Cr -), reversal_posted (yes/no)")
    while True:
        src = input("  Path to last year's file, or press Enter if there were none: ").strip().strip('"')
        if not src:
            break
        try:
            load_prior(Path(src))
        except (OSError, ValueError) as ex:
            print(f"    {ex}")
            continue
        target = run_dir / "prior_year.csv"
        shutil.copyfile(src, target)
        run["inputs"]["prior"] = {"path": str(target.resolve()), "sha256": file_sha256(target)}
        break
    run["flags"]["prior"] = bool(src)
    _save_run(run_dir, run)


def _decide(run_dir: Path, run: dict, items) -> None:
    path = run_dir / "overrides.csv"
    rows: dict[str, list[str]] = {}
    if path.exists():
        with open(path, newline="", encoding="utf-8") as fh:
            rows = {r["ledger"]: [r["ledger"], r["decision"], r["currency"], r["reason"]] for r in csv.DictReader(fh)}
    print(f"\n{len(items)} ledger(s) are not covered by the rules. Record a decision for each;"
          " the reviewer approves them at G2.")
    for d in items:
        if d.reason.startswith("In prior-year file but not found"):
            raise ValueError(f"'{d.ledger}' is in last year's file but not in Tally - fix the file and resume"
                             " with --redo prior")
        print(f"\n  {d.ledger}\n    Why: {d.reason}")
        choice = ask("    [C]alculate or [E]xclude", pattern=r"[CcEe]").upper()
        currency = d.currency or ""
        if choice == "C" and not currency:
            currency = ask("    Currency code (e.g. USD)", pattern=r"[A-Za-z]{3}").upper()
        rows[d.ledger] = [d.ledger, "CALCULATE" if choice == "C" else "EXCLUDE", currency,
                          ask("    Reason for the reviewer")]
    with open(path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(["ledger", "decision", "currency", "reason"])
        writer.writerows(rows.values())
    run["inputs"]["overrides"] = {"path": str(path.resolve()), "sha256": file_sha256(path)}
    _save_run(run_dir, run)


def _info(run: dict) -> dict[str, str]:
    return {"client_id": run["client_id"], "company": run["company"], "period": f"{run['from']} to {run['to']}",
            "run_id": run["run_id"], "dataset_hash": run["dataset_hash"], "rule_version": run["rule_version"],
            "tally": f"{run['tally']['product']} release {run['tally'].get('release', 'not recorded')}",
            "prepared_by": run["prepared_by"],
            "approval_mode": run.get("approval_mode", ""), "generated_at": datetime.now(timezone.utc).isoformat()}


def _excel(path: Path, working, checks, run: dict, tieout=None) -> None:
    try:
        write_working(path, working, checks, _info(run), tieout=tieout)
    except PermissionError:
        raise ValueError(f"Cannot write {path.name} - close it in Excel and run again") from None


def _calculate(run_dir: Path, run: dict, settings: Settings, ledgers):
    while True:
        prior = load_prior(_input(run, "prior"))
        working = build_working(ledgers, load_rates(_input(run, "rates")), prior, settings.rules,
                                run["dataset_hash"], load_overrides(_input(run, "overrides")))
        open_items = open_review_items(working)
        if not open_items:
            break
        _decide(run_dir, run, open_items)
    checks = [closing_balance_check(ledgers, scope_ledgers(ledgers, prior)), excel_parity_check(working)]
    print("\nChecks:")
    _show_checks(checks)
    require_all(checks)
    excel = run_dir / f"forex_working_{run['client_id']}.xlsx"
    _excel(excel, working, checks, run)
    return working, prior, excel


def _scope_gate(run_dir: Path, run: dict, working, prior, excel: Path, gates) -> None:
    scope_hash = canonical_hash({"scope": scope_fingerprint(working),
                                 "prior": run["inputs"].get("prior", {}).get("sha256"),
                                 "overrides": run["inputs"].get("overrides", {}).get("sha256")})
    others = [d for d in working.decisions if d.status is not Status.CALCULATE]
    lines = [f"{len(working.decisions)} ledgers in scope: {len(working.lines)} calculated, {len(others)} not calculated."]
    lines += [f"  {d.status.value:<9} {d.ledger[:38]:<39} {d.reason}" for d in others[:40]]
    lines.append("Last year's unrealised entries:" if prior else "Last year's unrealised entries: none (no prior-year file)")
    lines += [f"  {p.ledger[:38]:<39}{p.unrealised:>15,.0f}  "
              f"{'reversal already posted in Tally' if p.reversal_posted else 'reversed by this run'}"
              for p in prior.values()]
    try:
        gates.request("G2", scope_hash, "\n".join(lines), [excel])
    except Rejected:
        (run_dir / "overrides.csv").unlink(missing_ok=True)
        run["inputs"].pop("overrides", None)
        _save_run(run_dir, run)
        raise


def _working_gate(working, excel: Path, gates) -> None:
    total_e = sum((ln.e for ln in working.lines), ZERO)
    total_h = sum((ln.h for ln in working.lines), ZERO)
    rows = [f"{'Ledger':<34}{'Ccy':<5}{'Realised (E)':>15}{'Unrealised (H)':>16}"]
    rows += [f"{ln.ledger[:33]:<34}{ln.currency:<5}{ln.e:>15,.0f}{ln.h:>16,.0f}{'  *' if ln.remarks else ''}"
             for ln in working.lines[:40]]
    if len(working.lines) > 40:
        rows.append(f"... and {len(working.lines) - 40} more ledgers - see the Excel working")
    rows.append(f"{'Total (positive = gain)':<39}{total_e:>15,.0f}{total_h:>16,.0f}")
    flagged = [ln for ln in working.lines if ln.remarks]
    rows += (["* Remarks (items above materiality, Note 1 fallbacks, LY adjustments):"]
             + [f"  {ln.ledger[:38]}: {'; '.join(ln.remarks)}" for ln in flagged]) if flagged else []
    gates.request("G3", working_fingerprint(working), "\n".join(rows), [excel])


def _journal_gate(run_dir: Path, journals, excel: Path, gates) -> str:
    draft = run_dir / "jv_draft.csv"
    write_journals_csv(journals, draft)
    lines = []
    for j in journals:
        lines.append(f"{j.voucher_date:%d-%b-%Y}  {j.narration}")
        lines += [f"    {'Dr' if ln.amount > 0 else 'Cr'} {ln.ledger[:44]:<45}{abs(ln.amount):>16,.0f}" for ln in j.lines]
    jv_hash = journals_fingerprint(journals)
    gates.request("G4", jv_hash, "\n".join(lines), [draft, excel])
    return jv_hash


def _import_steps(product: str, path: Path) -> list[str]:
    if "ERP 9" in product:
        return ["Tally.ERP 9: F12: Configure > General > 'Ignore errors & continue during data import' = No",
                "Gateway of Tally > Import of Data > Vouchers",
                f"Import File Name (XML): {path.resolve()}",
                "Open Tally.imp in the Tally folder and confirm there are no errors"]
    return ["TallyPrime: Import (top menu) > Transactions",
            f"File path: {path.resolve()}",
            "Confirm the import summary shows no errors"]


def _release(run_dir: Path, run: dict, settings: Settings, extra: dict, journals, jv_hash: str) -> None:
    flags, path = run["flags"], run_dir / "jv_import.xml"
    if flags.get("released") != jv_hash:
        print("\nRe-checking that Tally has not changed since extraction...")
        fresh = _fresh(settings, run)
        if dataset_fingerprint(run["company"], _date(run["from"]), _date(run["to"]), fresh) != run["dataset_hash"]:
            raise ValueError("Tally data changed after the working was approved. Nothing was released - start a new run.")
        path.write_text(to_tally_xml(journals, run["company"], settings.voucher_type, settings.debit_is_negative),
                        encoding="utf-8")
        flags["released"] = jv_hash
        _save_run(run_dir, run)
        AuditLog(run_dir / "audit.jsonl").append(run["prepared_by"], "release_jv", {"xml_sha256": file_sha256(path)})
    if flags.get("imported") == jv_hash:
        return
    print("\n" + "=" * 78 + "\nIMPORT THE APPROVED JOURNALS INTO TALLY\n" + "=" * 78)
    if not extra["validated_import"]:
        print("WARNING: the import format is not yet validated for your Tally. Import into a TEST copy of the"
              " company first (Appendix A of the architecture document).")
    for i, step in enumerate(_import_steps(run["tally"]["product"], path), 1):
        print(f"  {i}. {step}")
    if ask("Type DONE once imported with no errors, or LATER to pause", pattern=r"(?i)done|later").lower() == "later":
        raise Paused
    flags["imported"] = jv_hash
    _save_run(run_dir, run)
    AuditLog(run_dir / "audit.jsonl").append(run["prepared_by"], "import_confirmed", {"jv_hash": jv_hash})


def _tieout(run_dir: Path, run: dict, settings: Settings, ledgers, working, journals, gates) -> None:
    print("\nTie-out: reading balances from Tally after the import...")
    fresh = _fresh(settings, run)
    expected = expected_balances(ledgers, journals)
    tie = {n: ((fresh[n].tally_closing_ugx or ZERO) if n in fresh else ZERO, e) for n, e in expected.items()}
    bad = [f"{n}: TB {a:,.0f} vs expected {e:,.0f}" for n, (a, e) in sorted(tie.items()) if a != e]
    check = CheckResult("After import: As per TB = expected balance", not bad,
                        "All ledgers tie" if not bad else "; ".join(bad))
    posted = run_dir / f"forex_working_{run['client_id']}_posted.xlsx"
    _excel(posted, working, [check], run, tieout=tie)
    _show_checks([check])
    if bad:
        raise ChecksFailed([check])
    confirmed = confirm_close(yes)
    tie_hash = canonical_hash({"tie": {n: [str(a), str(e)] for n, (a, e) in sorted(tie.items())}, **confirmed})
    summary = (f"{len(tie)} ledgers tie to Tally after import (Diff = 0).\n"
               f"Import errors ({'Tally.imp' if 'ERP 9' in run['tally']['product'] else 'import summary'}): none\n"
               "Unadjusted Forex Gain/Loss line in the Balance Sheet: nil")
    gates.request("G5", tie_hash, summary, [posted])


def _wizard(args) -> int:
    global _CURRENT_RUN
    settings = load_settings(args.config)
    extra = _extra(args.config)
    print(f"\nForex gain/loss working v{__version__} | approvals: {extra['mode']}"
          f"{'' if extra['mode'] == 'server' else ' / identity: ' + extra['identity']}")
    if extra["mode"] == "local" and extra["identity"] == "typed":
        print("PILOT MODE: approver names are typed, not verified. Use identity = \"windows\" or mode = \"server\""
              " for live work.")
    server = None
    if extra["mode"] == "server":
        from forex_app.approvals.client import ApprovalClient
        from forex_app.security.auth import Authenticator
        auth = Authenticator(settings.tenant_id, settings.client_id, settings.api_scope)
        auth.token()
        server = (ApprovalClient(settings.server_url, auth.token, settings.verify_tls), auth.username().lower())
    if args.run:
        run_dir, run = args.run, _load_run(args.run)
        _redo(run_dir, run, args.redo)
    else:
        preparer = (server[1] if server else getpass.getuser().lower() if extra["identity"] == "windows"
                    else ask("Your full name (preparer)").lower())
        run_dir, run = _new_run(settings, extra, preparer, server)
    _CURRENT_RUN = run_dir
    for key in ("flags", "inputs", "artifacts"):
        run.setdefault(key, {})
    ledgers = _load_extract(run_dir, run)
    gates = (ServerGates(server[0], run["run_id"], run_dir, server[1]) if server
             else LocalGates(run_dir, {run["prepared_by"], run.get("windows_user", "")}, extra["identity"]))
    currencies = _currencies(ledgers)
    if not currencies:
        print("No foreign-currency balances or entries found - nothing to calculate.")
        return 0
    _rates(run_dir, run, currencies, gates)
    _prior(run_dir, run)
    working, prior, excel = _calculate(run_dir, run, settings, ledgers)
    _scope_gate(run_dir, run, working, prior, excel, gates)
    _working_gate(working, excel, gates)
    journals = build_journals(working, prior, _date(run["from"]), _date(run["to"]),
                              settings.realised_ledger, settings.unrealised_ledger)
    if not journals:
        print("No journals needed: every amount rounds to zero. Done.")
        return 0
    jv_hash = _journal_gate(run_dir, journals, excel, gates)
    _release(run_dir, run, settings, extra, journals, jv_hash)
    _tieout(run_dir, run, settings, ledgers, working, journals, gates)
    ok, message = AuditLog(run_dir / "audit.jsonl").verify()
    print(f"\nRun complete and locked. {message}.\nFolder: {run_dir.resolve()}")
    return 0 if ok else 3


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="forex-wizard", description="Guided forex gain/loss working for Tally")
    ap.add_argument("--config", type=Path, help="path to settings.toml")
    ap.add_argument("--run", type=Path, help="resume an existing run folder")
    ap.add_argument("--redo", action="append", default=[], choices=["rates", "prior", "decisions"],
                    help="when resuming, re-enter these inputs (repeatable)")
    args = ap.parse_args(argv)
    cmd = f'"{sys.executable}"' if getattr(sys, "frozen", False) else "python -m forex_app"
    resume = lambda: f"\nResume with:  {cmd} run --run \"{_CURRENT_RUN.resolve()}\"" if _CURRENT_RUN else ""
    code = 2
    try:
        code = _wizard(args)
    except Paused:
        print("\nPaused." + resume())
        code = 0
    except KeyboardInterrupt:
        print("\nStopped by user." + resume())
        code = 130
    except Rejected as ex:
        print(f"\nSTOPPED - {ex}\nFix the cause. Rates / last year's file / decisions: resume with --redo rates,"
              " --redo prior or --redo decisions. Tally data problems: correct Tally and start a new run." + resume())
        code = 3
    except ChecksFailed as ex:
        print("\nSTOPPED - checks failed:")
        _show_checks(ex.results)
        print(resume())
    except (RuntimeError, ValueError, KeyError, OSError) as ex:
        print(f"\nSTOPPED - {ex}" + resume())
    if getattr(sys, "frozen", False):
        input("\nPress Enter to close...")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
''')

add("tests/test_discovery_gates.py", r'''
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
''')


if __name__ == "__main__":
    here = Path.cwd()
    root = here if (here / "src" / "forex_app").is_dir() else here / "forex_automation"
    if not (root / "src" / "forex_app").is_dir():
        raise SystemExit("Run this from the forex_automation folder (the one that contains src\\forex_app).")
    for rel, content in FILES.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8", newline="\n")
        print(f"  wrote {rel}")
    print(f"\nDone: {len(FILES)} files updated in {root.resolve()}")
    print("Next:  pip install -e .   then   python -m pytest -q   then   python -m forex_app")