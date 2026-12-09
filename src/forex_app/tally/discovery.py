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
