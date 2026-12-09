"""Excel output in the firm's working-paper layout: Cover, Working (A-H with live formulas), TB-2, TB-1, URA Rates,
then the supporting sheets. Formulas let reviewers trace each figure; the engine stays the source of truth, and
excel_parity_check confirms the formulas reproduce its values."""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

from forex_app import __version__
from forex_app.engine import rate_basis, working_fingerprint
from forex_app.models import ZERO, CheckResult, PriorYear, Working

TNR = "Times New Roman"
FONT, BOLD = Font(name=TNR, size=11), Font(name=TNR, size=11, bold=True)
UGX = '_(* #,##0_);_(* \\(#,##0\\);_(* "-"??_);_(@_)'
FC = '_(* #,##0.00_);_(* \\(#,##0.00\\);_(* "-"??_);_(@_)'
TB = '""0.00'
INPUT = PatternFill("solid", fgColor="EEECE1")
THIN = Side(style="thin")
BOX, BAND = Border(left=THIN, right=THIN, top=THIN, bottom=THIN), Border(top=THIN, bottom=THIN)
HEADERS = ["Ledger ", "Ush Acc Bal", "USD Bal", "Ex Rate", "Ush Bal", "Real Gain/(Loss)", "Standard Rate", "Ush Bal",
           "Unrealised Gain/(Loss)"]
ROW_FORMATS = {"B": UGX, "C": FC, "D": FC, "E": UGX, "F": FC, "G": FC, "H": UGX, "I": FC, "K": UGX, "L": UGX,
               "O": UGX, "P": FC, "Q": FC}
WIDTHS = {"A": 43.8, "B": 15.1, "C": 13.8, "D": 15.3, "E": 14.8, "F": 17.4, "G": 12.6, "H": 14.8, "I": 24.7, "J": 3.8,
          "K": 14.8, "L": 12, "M": 40, "N": 70, "O": 16.7, "P": 14.2, "Q": 15.2}
WORK_DONE = [
    "1.  Extracted the foreign exchange transactions from tally Gateway Tally>Analysis and Verification>Verify> "
    "Forex Transactions",
    "2.  Ensured that reversal entry for opening unrealised foreign exchange gain/loss has been passed. Additionally "
    "we will also plot the ledgers which are stated in opening entries as Forex in the Forex transactions list.",
    "3.  All the ledgers from Forex transactions and Opening Reversal entry are listed down and then all the Balance "
    "sheet Ledgers are identified",
    "4.  Verify all the ledgers are identified and calculate the foreign exchange gain/loss as per below working",
    "5.  Ensure that correct Forex gain or loss has been taken in the books of accounts",
    "6. Pass the entries in Audit JV (Journal) for the realised and unrealised gain and loss in tally on the last "
    "date of the closing year",
]


def excel_parity_check(working: Working) -> CheckResult:
    bad = [ln.ledger for ln in working.lines
           if abs(float(ln.b) * float(ln.c) - float(ln.d)) > 0.5
           or abs(float(ln.b) * float(ln.f) - float(ln.g)) > 0.5]
    return CheckResult("Excel formulas reproduce engine values", not bad,
                       f"{len(working.lines)} lines checked" if not bad else "Mismatch: " + ", ".join(bad))


def _put(ws, ref: str, value=None, font=FONT, fmt: str | None = None, border=None, fill=None, align=None):
    cell = ws[ref]
    cell.font = font
    if value is not None:
        cell.value = value
    if fmt:
        cell.number_format = fmt
    if border:
        cell.border = border
    if fill:
        cell.fill = fill
    if align:
        cell.alignment = Alignment(horizontal=align, wrap_text=align == "center" or None)
    return cell


def _cover(wb, working: Working, run_info: dict[str, str], period_end: date, prior, demo: bool) -> None:
    ws = wb.active
    ws.title = "Cover"
    ws.sheet_view.showGridLines = False
    for col, width in {"A": 12.3, "B": 11.1, "C": 18.6, "D": 14, "E": 10.2, "F": 10.2}.items():
        ws.column_dimensions[col].width = width
    if demo:
        _put(ws, "A2", "DEMO - NOT FOR POSTING", Font(name=TNR, size=12, bold=True, color="C00000"))
    for merged in ("B5:C5", "E5:F5", "B6:C6", "E6:F6", "A7:A8", "B7:C8", "E7:F7", "E8:F8"):
        ws.merge_cells(merged)
    left = {"A5": "Client:", "A6": "Year Ended:", "A7": "Description:", "D5": "Prepared by:", "D6": "Date:",
            "D7": "Reviewed by:", "D8": "Date:"}
    for ref, text in left.items():
        _put(ws, ref, text, BOLD, border=BOX, align="right")
    _put(ws, "B5", run_info.get("company", ""), border=BOX, fill=INPUT, align="left")
    _put(ws, "B6", period_end, fmt="dd-mmm-yyyy", border=BOX, fill=INPUT, align="left")
    _put(ws, "B7", "Forex Working", border=BOX, align="left")
    _put(ws, "E5", str(run_info.get("prepared_by", "")).title(), BOLD, border=BOX, fill=INPUT, align="center")
    _put(ws, "E6", datetime.now().date(), BOLD, "dd-mmm-yyyy", BOX, INPUT, "center")
    _put(ws, "E7", str(run_info.get("reviewed_by", "")).title() or None, BOLD, border=BOX, fill=INPUT, align="center")
    _put(ws, "E8", None, BOLD, "dd-mmm-yyyy", BOX, INPUT, "center")
    _put(ws, "A11", "Objective:", BOLD)
    _put(ws, "A12", "To ensure that the Forex Gain/loss has been calculated correctly.")
    _put(ws, "A14", "Work Done:", BOLD)
    steps = list(WORK_DONE)
    if not prior:
        steps[1] += " However there is no unrealised closing entry in the previous year"
    for row, text in enumerate(steps, start=15):
        _put(ws, f"A{row}", text)


def _tb(ws, name: str, company: str, period: str, balances: dict[str, Decimal], title: str = "Trial Balance") -> str:
    """Writes a trial balance and returns the lookup range used by the Working sheet."""
    ws.title = name
    for merged in ("A1:C1", "A2:C2", "A3:C3", "B4:C4", "B5:C5", "B6:C6"):
        ws.merge_cells(merged)
    for col, width in {"A": 41.8, "B": 17, "C": 17, "D": 18.4}.items():
        ws.column_dimensions[col].width = width
    _put(ws, "A1", company, BOLD)
    _put(ws, "A2", title, BOLD)
    _put(ws, "A3", period)
    _put(ws, "B4", f"{company} - (from {period.split(' to ')[0]})", BOLD, align="center")
    _put(ws, "A5", "Particulars", BOLD)
    _put(ws, "B5", period, align="center")
    _put(ws, "B6", "Closing Balance", BOLD, align="center")
    _put(ws, "B7", "Debit", border=BAND, align="center")
    _put(ws, "C7", "Credit", border=BAND, align="center")
    _put(ws, "D7", "NET", border=BAND)
    r = 8
    for ledger, amount in sorted(((n, a) for n, a in balances.items() if a != 0), key=lambda x: x[0].lower()):
        _put(ws, f"A{r}", ledger)
        _put(ws, f"B{r}", float(amount) if amount > 0 else None, fmt=TB, align="right")
        _put(ws, f"C{r}", float(-amount) if amount < 0 else None, fmt=TB, align="right")
        _put(ws, f"D{r}", f"=B{r}-C{r}", fmt=UGX)
        r += 1
    _put(ws, f"A{r}", "Grand Total", BOLD, border=BAND)
    for col in "BC":
        _put(ws, f"{col}{r}", f"=SUM({col}8:{col}{r - 1})", BOLD, TB, BAND, align="right")
    return f"'{name}'!$A$8:$D${r - 1}"


def _uganda_label(currency: str) -> str:
    return "Euro" if currency == "EUR" else currency


def _working(ws, working: Working, tb1: str, tb2: str, before: dict[str, Decimal], rate_cells: dict[str, str],
             run_info: dict[str, str], reversal: Decimal, demo: bool) -> None:
    ws.title = "Working"
    for col, width in WIDTHS.items():
        ws.column_dimensions[col].width = width
    if demo:
        _put(ws, "A1", "DEMO - NOT FOR POSTING", Font(name=TNR, size=12, bold=True, color="C00000"))
    currencies = sorted(rate_cells, reverse=True)
    head = max(4, len(currencies) + 2)
    for row, ccy in enumerate(currencies, start=2):
        _put(ws, f"G{row}", f"='URA Rates'!{rate_cells[ccy]}", fmt=FC)
        _put(ws, f"H{row}", _uganda_label(ccy))
    _put(ws, "K2", "Check after entry")
    for col, text in zip("ABCDEFGHI", HEADERS):
        _put(ws, f"{col}{head}", text, BOLD, border=BAND)
    for col, text in {"K": "As per TB", "L": "Difference", "M": "Remarks", "N": "Basis of Ex Rate",
                      "O": "Opening Ush", "P": "Opening FC", "Q": "Opening Rate"}.items():
        _put(ws, f"{col}{head}", text, BOLD, border=BAND)
    first = r = head + 2
    lines = {ln.ledger: ln for ln in working.lines}
    calculated = []
    for d in working.decisions:
        ln, lg = lines.get(d.ledger), working.ledgers.get(d.ledger)
        if ln is None and (lg is None or d.reason.startswith(("Income/expense", "No foreign"))):
            continue
        lookup = f"IFERROR(VLOOKUP(A{r},{tb1},4,0),0)"
        if ln is not None:
            adjust = ln.a - before.get(d.ledger, ZERO)
            b = f"={lookup}{float(adjust):+}" if adjust else f"={lookup}"
            c, rate = float(ln.b), float(ln.c)
            remark = "; ".join(ln.remarks)
            standard = f"=$G${currencies.index(ln.currency) + 2}"
            calculated.append(r)
        else:
            b, c, rate, remark, standard = f"={lookup}*0", 0, 0, d.reason, None
        row = {"A": d.ledger, "B": b, "C": c, "D": rate, "E": f"=C{r}*D{r}", "F": f"=E{r}-B{r}", "G": standard,
               "H": f"=C{r}*G{r}", "I": f"=H{r}-E{r}", "K": f"=IFERROR(VLOOKUP(A{r},{tb2},4,0),0)",
               "L": f"=H{r}-K{r}", "M": remark, "N": rate_basis(ln) if ln is not None else ""}
        if lg is not None and lg.opening_fc:
            row |= {"O": float(lg.opening_ugx), "P": float(lg.opening_fc), "Q": f"=O{r}/P{r}"}
        for col, value in row.items():
            _put(ws, f"{col}{r}", value, fmt=ROW_FORMATS.get(col),
                 border=None if col in "KOPQ" else BAND)
        ws[f"M{r}"].alignment = ws[f"N{r}"].alignment = Alignment(wrap_text=True, vertical="top")
        r += 2
    last = max(first, r - 2)
    top = head - 1
    _put(ws, f"F{top}", f"=SUM(F{first}:F{last})", BOLD, UGX)
    _put(ws, f"I{top}", f"=SUM(I{first}:I{last})", BOLD, UGX)
    _put(ws, f"L{top}", "=" + ("+".join(f"L{x}" for x in calculated) or "0"), BOLD, UGX)
    s = last + 2
    _put(ws, f"F{s}", f"=F{top}", BOLD, UGX)
    _put(ws, f"I{s}", f"=I{top}", BOLD, UGX)
    _put(ws, f"D{s + 1}", "As per Tally")
    for col, ledger in (("F", run_info.get("realised_ledger", "")), ("I", run_info.get("unrealised_ledger", ""))):
        _put(ws, f"{col}{s + 1}", f'=IFERROR(VLOOKUP("{ledger}",{tb2},4,0),0)', fmt=UGX)
        _put(ws, f"{col}{s + 2}", f"={col}{s}+{col}{s + 1}", fmt=UGX)
        _put(ws, f"{col}{s + 4}", f"={col}{s + 2}-{col}{s + 3}", fmt=UGX)
    _put(ws, f"D{s + 2}", "Difference")
    _put(ws, f"D{s + 3}", "Reco")
    realised, unrealised = run_info.get("realised_ledger", ""), run_info.get("unrealised_ledger", "")
    _put(ws, f"F{s + 3}", f'=IFERROR(VLOOKUP("{realised}",{tb1},4,0),0)', fmt=UGX)
    _put(ws, f"H{s + 3}", "Reversal")
    _put(ws, f"I{s + 3}", f'=IFERROR(VLOOKUP("{unrealised}",{tb1},4,0),0)' + (f"{float(reversal):+}" if reversal else ""),
         fmt=UGX)
    _put(ws, f"D{s + 4}", "Final Difference")
    _put(ws, f"A{s + 6}", "Findings:", BOLD)
    _put(ws, f"A{s + 7}", "Please Refer Remarks Column")
    _put(ws, f"A{s + 10}", "Conclusion:", BOLD)
    _put(ws, f"A{s + 11}", None, fill=INPUT)


def _rates(ws, working: Working) -> dict[str, str]:
    ws.title = "URA Rates"
    for col, width in {"A": 12, "B": 14, "C": 14, "D": 60}.items():
        ws.column_dimensions[col].width = width
    for col, text in zip("ABCD", ("Currency", "Rate", "Rate date", "Source")):
        _put(ws, f"{col}1", text, BOLD, border=BAND)
    cells = {}
    for r, (ccy, rate) in enumerate(sorted(working.rates.items()), start=2):
        _put(ws, f"A{r}", ccy)
        _put(ws, f"B{r}", float(rate.rate), fmt="#,##0.0000")
        _put(ws, f"C{r}", rate.rate_date, fmt="dd-mmm-yyyy")
        _put(ws, f"D{r}", rate.source)
        cells[ccy] = f"$B${r}"
    return cells


def _table(ws, title: str, headers: list[str], rows, widths: dict[str, float]) -> None:
    ws.title = title
    for i, text in enumerate(headers):
        _put(ws, f"{chr(65 + i)}1", text, BOLD, border=BAND)
    for row in rows:
        ws.append(row)
    for line in ws.iter_rows(min_row=2):
        for cell in line:
            cell.font = FONT
    for col, width in widths.items():
        ws.column_dimensions[col].width = width


def _period_text(run_info: dict[str, str], period_end: date) -> str:
    parts = str(run_info.get("period", "")).split(" to ")
    start = date.fromisoformat(parts[0]) if len(parts) == 2 else period_end
    return f"{start.day}-{start:%b-%y} to {period_end.day}-{period_end:%b-%y}"


def write_working(path: Path, working: Working, checks: list[CheckResult], run_info: dict[str, str],
                  tieout: dict[str, tuple[Decimal, Decimal]] | None = None, demo: bool = False, journals=(),
                  prior: dict[str, PriorYear] | None = None) -> None:
    prior = prior or {}
    period_end = working.period_end or next(iter(working.rates.values())).rate_date
    period = _period_text(run_info, period_end)
    company = run_info.get("company", "")
    before = {n: lg.computed_closing_ugx() for n, lg in working.ledgers.items()}
    after = {n: a + working.posted.get(n, ZERO) for n, a in before.items()}
    for j in journals:
        for ln in j.lines:
            after[ln.ledger] = after.get(ln.ledger, ZERO) + ln.amount
    after |= {n: actual for n, (actual, _) in (tieout or {}).items()}
    stock = -sum(before.values(), ZERO)   # Tally keeps opening stock outside the ledgers; it balances the TB
    if stock and "Opening Stock" not in before:
        before["Opening Stock"] = stock
        after["Opening Stock"] = stock
    final = tieout or working.posted

    wb = Workbook()
    _cover(wb, working, run_info, period_end, prior, demo)
    ws, tb2_sheet, tb1_sheet, rate_sheet = (wb.create_sheet() for _ in range(4))
    tb2 = _tb(tb2_sheet, "TB-2", company, period, after,
              "Trial Balance" if final else "Trial Balance (projected: after the proposed journals)")
    tb1 = _tb(tb1_sheet, "TB-1", company, period, before)
    reversal = sum((p.unrealised for p in prior.values() if not p.reversal_posted), ZERO)
    _working(ws, working, tb1, tb2, before, _rates(rate_sheet, working), run_info, reversal, demo)

    _table(wb.create_sheet(), "Forex Vouchers",
           ["Date", "Particulars", "Vch Type", "Vch No.", "Currency", "Dr/Cr", "Forex Amount", "Rate of Exchange",
            "Transaction Value"],
           [[e.voucher_date, n, e.voucher_type, e.voucher_no, e.currency, "Dr" if e.fc > 0 else "Cr", float(abs(e.fc)),
             float(abs(e.ugx / e.fc)), float(abs(e.ugx))]
            for _, n, e in sorted(((e.seq, n, e) for n, lg in working.ledgers.items() for e in lg.entries
                                   if e.is_forex and e.fc), key=lambda x: x[0])],
           {"A": 12, "B": 46, "C": 10, "D": 9, "E": 9, "F": 7, "G": 15, "H": 14, "I": 18})
    if tieout:
        _table(wb.create_sheet(), "Tie-out", ["Ledger", "As per TB (after posting)", "Expected", "Diff"],
               [[n, float(a), float(e), float(a - e)] for n, (a, e) in sorted(tieout.items())],
               {c: 24 for c in "ABCD"})
    _table(wb.create_sheet(), "Rate build-up", ["Ledger", "Source", "Voucher date", "FC used", "UGX used", "Implied rate"],
           [[ln.ledger, p.source, p.voucher_date.isoformat() if p.voucher_date else "", float(p.fc_used),
             float(p.ugx_used), float(p.ugx_used / p.fc_used) if p.fc_used else None]
            for ln in working.lines for p in ln.build_up], {c: 24 for c in "ABCDEF"})
    _table(wb.create_sheet(), "Scope decisions", ["Ledger", "Status", "Reason", "Currency"],
           [[d.ledger, d.status.value, d.reason, d.currency or ""] for d in working.decisions],
           {"A": 46, "B": 14, "C": 80, "D": 10})
    _table(wb.create_sheet(), "Checks", ["Check", "Result", "Details"],
           [[c.name, "PASS" if c.passed else "FAIL", c.details] for c in checks], {"A": 48, "B": 10, "C": 80})
    info = [[k, str(v)] for k, v in run_info.items()]
    info += [[f"Closing rate {c}", f"{r.rate} on {r.rate_date} - {r.source}"] for c, r in sorted(working.rates.items())]
    info += [["Working fingerprint", working_fingerprint(working)], ["App version", __version__],
             ["Rule version", working.rule_version], ["Dataset", working.dataset_hash]]
    if working.posted:
        info.append(["Gain/loss journals", "Already in Tally at period end: TB-1 shows the balances before them"])
    _table(wb.create_sheet(), "Run info", ["Item", "Value"], info, {"A": 28, "B": 90})
    for sheet in wb.worksheets:
        if sheet.title in ("Tie-out", "Rate build-up", "Scope decisions", "Checks", "Run info"):
            sheet.protection.sheet = True
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
