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

from forex_app.models import Entry, Ledger, is_fx_gain_loss, norm

_NUM = r"[\d,]*\.?\d+"
_SYM = r"[^\d\s@=/.,()-][^\d\s@=/()-]*"
_FX = re.compile(
    r"^\s*(?P<fsign>-)?\s*(?P<fsym>" + _SYM + r")?\s*(?P<fsign2>-)?\s*(?P<fc>" + _NUM + r")\s*(?P<fsym2>" + _SYM + r")?"
    r"\s*@\s*(?P<rsym>" + _SYM + r")?\s*(?P<rate>" + _NUM + r")?\s*(?P<rsym2>" + _SYM + r")?\s*/\s*(?P<per>[^\s=]+)\s*=\s*"
    r"(?P<bsign>-)?\s*(?P<bsym>" + _SYM + r")?\s*(?P<bsign2>-)?\s*(?P<base>" + _NUM + r")\s*(?P<bsym2>" + _SYM + r")?\s*$"
)
_PLAIN = re.compile(
    r"^\s*(?P<sign>-)?\s*(?:(?P<psym>" + _SYM + r")\s*)?(?P<sign2>-)?\s*(?P<num>" + _NUM + r")\s*(?P<psym2>" + _SYM + r")?\s*$"
)
FOREIGN_CODES = {"USD", "EUR", "GBP", "KES", "TZS", "RWF", "BIF", "SSP", "CDF", "ETB", "ZAR", "AED", "CNY", "INR",
                 "JPY", "CHF", "CAD", "AUD", "SEK", "NOK", "DKK", "SAR", "QAR", "EGP", "NGN", "GHS"}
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
        return ParsedAmount(base=base, fc=fc, symbol=symbol, rate=_num(m["rate"]) if m["rate"] else None)
    m = _PLAIN.match(text)
    if m:
        value = _num(m["num"])
        symbol = (m["psym"] or m["psym2"] or "").strip() or None
        return ParsedAmount(base=-value if (m["sign"] or m["sign2"]) else value, symbol=symbol)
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
    def __init__(self, currency_symbols: dict[str, str], fx_gain_loss_ledgers, debit_is_negative: bool = True,
                 known_groups=(), base_currency: str = "UGX"):
        self.currency_symbols = dict(currency_symbols)
        self.base_currency = base_currency
        self.issues: list[str] = []   # every amount or currency the app cannot read safely; the run stops on any
        self.fx_gain_loss_ledgers = set(fx_gain_loss_ledgers)
        self.debit_is_negative = debit_is_negative
        self.known_groups = {norm(g): g for g in known_groups}   # a ledger's group = nearest ancestor in this set

    def _signed(self, value: Decimal) -> Decimal:
        return -value if self.debit_is_negative else value

    def _mapped(self, symbol: str | None) -> str | None:
        """Currency of a symbol that settings or the ISO list names explicitly (no guessing)."""
        for s in (symbol, (symbol or "").upper()):
            if s in self.currency_symbols:
                return self.currency_symbols[s]
            if s in self.currency_symbols.values() or s in FOREIGN_CODES:
                return s
        return None

    def _amount(self, text: str | None, where: str) -> ParsedAmount | None:
        try:
            amount = parse_amount(text)
            if amount and amount.fc is not None:
                self._currency(amount.symbol)
        except ValueError as ex:
            self.issues.append(f"{where}: {ex}")
            return None
        if amount and amount.fc is None and self._mapped(amount.symbol) not in (None, self.base_currency):
            self.issues.append(f"{where}: foreign-currency amount without a UGX value: {text!r}")
            return None
        return amount

    def _currency(self, symbol: str | None) -> str:
        for s in (symbol, (symbol or "").upper()):
            if s in self.currency_symbols:
                return self.currency_symbols[s]
            if s in self.currency_symbols.values():
                return s
        if re.fullmatch(r"[A-Za-z]{3}", symbol or ""):   # an ISO code such as usd, Eur, GBP
            return symbol.upper()
        raise ValueError(f"Currency symbol {symbol!r} is not mapped - add it under [currency_symbols] in settings.toml")

    def parse_ledgers(self, xml_text: str) -> dict[str, Ledger]:
        root = ET.fromstring(_clean(xml_text))
        ledgers: dict[str, Ledger] = {}
        for el in root.iter("LEDGER"):
            name = el.get("NAME") or _text(el, "NAME")
            if not name:
                continue
            ledger = Ledger(name=name, group=_text(el, "PRIMARYGROUP") or _text(el, "PARENT") or "")
            opening = self._amount(_text(el, "OPENINGBALANCE"), f"Ledger '{name}' opening balance")
            if opening is not None:
                ledger.opening_ugx = self._signed(opening.base)
                if opening.fc is not None:
                    ledger.opening_fc = self._signed(opening.fc)
                    ledger.opening_currency = self._currency(opening.symbol)
            closing = self._amount(_text(el, "CLOSINGBALANCE"), f"Ledger '{name}' closing balance")
            if closing is not None:
                ledger.tally_closing_ugx = self._signed(closing.base)
                if closing.fc is not None:
                    ledger.tally_closing_fc = self._signed(closing.fc)
            ledgers[name] = ledger
        return ledgers

    def parse_groups(self, xml_text: str) -> dict[str, str | None]:
        root = ET.fromstring(_clean(xml_text))
        return {name: _text(el, "PARENT") for el in root.iter("GROUP") if (name := el.get("NAME") or _text(el, "NAME"))}

    def group_of(self, parent: str | None, groups: dict[str, str | None]) -> str:
        g, seen = parent, set()
        while g and norm(g) not in self.known_groups and g not in seen:
            seen.add(g)
            g = groups.get(g)
        return self.known_groups[norm(g)] if g and norm(g) in self.known_groups else parent or ""

    def parse_group_summary(self, xml_text: str) -> dict[str, Decimal]:
        root = ET.fromstring(_clean(xml_text))
        names = [_text(el, "DSPDISPNAME") for el in root.iter("DSPACCNAME")]
        infos = list(root.iter("DSPACCINFO"))
        if len(names) != len(infos):
            raise ValueError("Unexpected Group Summary layout from Tally (names and amounts do not pair up)")
        out: dict[str, Decimal] = {}
        for name, info in zip(names, infos):
            amounts = [self._amount(_text(info, tag), f"Closing balance of '{name}'") for tag in ("DSPCLDRAMT/DSPCLDRAMTA", "DSPCLCRAMT/DSPCLCRAMTA")]
            out[name] = self._signed(sum((a.base for a in amounts if a), Decimal("0")))
        return out

    def parse_vouchers(self, xml_text: str, ledgers: dict[str, Ledger],
                       from_date: date, to_date: date, seq_start: int = 0) -> list[VoucherSummary]:
        root = ET.fromstring(_clean(xml_text))
        summaries: list[VoucherSummary] = []
        occurrences: dict[tuple, int] = {}
        seq = seq_start
        for v in root.iter("VOUCHER"):
            if not len(v) or _yes(_text(v, "ISCANCELLED")) or _yes(_text(v, "ISOPTIONAL")):  # CMPINFO count tag
                continue
            raw_date = _text(v, "DATE")
            if raw_date is None:
                raise ValueError("Voucher without DATE in the Tally export")
            vdate = datetime.strptime(raw_date, "%Y%m%d").date()
            if not from_date <= vdate <= to_date:
                continue
            vno, vtype = _text(v, "VOUCHERNUMBER") or "", _text(v, "VOUCHERTYPENAME") or ""
            same = occurrences[vdate, vtype, vno] = occurrences.get((vdate, vtype, vno), 0) + 1
            vid = v.get("REMOTEID") or _text(v, "GUID") or f"{vdate:%Y%m%d}|{vtype}|{vno}|{same}"
            lines = []
            for le in v.findall("ALLLEDGERENTRIES.LIST"):
                name = _text(le, "LEDGERNAME")
                amount = self._amount(_text(le, "AMOUNT"), f"{vtype} {vno} dated {vdate:%d-%b-%Y}, ledger '{name}'")
                if name and amount is not None:
                    lines.append((name, amount))
            adjustment_voucher = any(is_fx_gain_loss(n, self.fx_gain_loss_ledgers) for n, _ in lines)
            total = Decimal("0")
            for name, amount in lines:
                seq += 1
                fc = self._signed(amount.fc) if amount.fc is not None else None
                currency = self._currency(amount.symbol) if amount.fc is not None else None
                ugx = self._signed(amount.base)
                total += ugx
                ledgers.setdefault(name, Ledger(name=name)).entries.append(Entry(
                    voucher_date=vdate, voucher_no=vno, voucher_type=vtype, ugx=ugx, fc=fc, currency=currency,
                    is_fx_adjustment=not fc and (adjustment_voucher or fc is not None), seq=seq,
                    voucher_id=vid))
            summaries.append(VoucherSummary(vdate, vno, vtype, total, len(lines)))
        return summaries
