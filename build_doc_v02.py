#!/usr/bin/env python3
"""build_doc_v02.py - Forex automation architecture document v0.2 (Tally.ERP 9 primary),
with the manual and automated flowcharts drawn as images.
Usage:  pip install python-docx matplotlib   then   python build_doc_v02.py"""
import shutil
import tempfile
from pathlib import Path

OUT = Path("Forex_Automation_Architecture_v0.2.docx")

MANUAL_FLOW = [
    [("step", "1. Select company", "F3; Alt+F3 to alter"),
     ("risk", "2. Change company settings", "Country UAE, Tally Audit on"),
     ("risk", "3. Shared login, reload", "Shared user / password (redacted)"),
     ("step", "4. Open Forex Transactions", "Analysis & Verification > Verify"),
     ("risk", "5. Export vouchers to Excel", "F2 period, F4 all types, Alt+F1"),
     ("step", "6. Build ledger list", "Add LY reversal ledgers, de-dupe")],
    [("risk", "7. Check each ledger", "Alt+F2 full year, F12 FC details"),
     ("decision", "8. Opening + year all in FC?", "No: skip ledger, don't calculate"),
     ("risk", "9. Pick rate per Note 1", "Latest Dr/Cr entries, by hand"),
     ("risk", "10. Compute A–H in Excel", "Closing rate typed from URA site"),
     ("step", "11. Pass journal entries", "Reversal, realised, unrealised"),
     ("risk", "12. VLOOKUP TB, check Diff", "Manual tie-out in Excel")],
]
AUTO_FLOW = [
    [("auto", "1. Sign in", "Entra ID SSO + MFA"),
     ("auto", "2. Read-only extract", "Tally.ERP 9 XML on localhost"),
     ("auto", "3. Completeness checks", "Any failure stops the run"),
     ("gate", "G1 Closing rates", "Rate checker approves"),
     ("auto", "4. Scope and classify", "Chart + reviewer overrides"),
     ("auto", "5. Calculate A–H", "Note 1 rate, Excel working")],
    [("gate", "G2 Scope review", "Reviewer approves exclusions"),
     ("gate", "G3 Working sign-off", "Reviewer approves the working"),
     ("auto", "6. Build journals", "Forex adjustments, balanced, hashed"),
     ("gate", "G4 Posting approval", "Partner, never the preparer"),
     ("auto", "7. Release import file", "Re-checks Tally is unchanged"),
     ("gate", "G5 Import, tie-out, lock", "Person imports; Diff must be 0")],
]
COLORS = {"step": ("#F1EFE8", "#5F5E5A"), "risk": ("#FAECE7", "#993C1D"), "decision": ("#FAEEDA", "#854F0B"),
          "auto": ("#EEEDFE", "#534AB7"), "gate": ("#FAECE7", "#993C1D")}
LEGENDS = {"manual": [("step", "Manual step"), ("decision", "Decision"), ("risk", "Risk point")],
           "auto": [("auto", "Automated by the app"), ("gate", "Human approval gate")]}

DOC = [
    ("h1", "1. Document control"),
    ("table", [["Item", "Detail"],
               ["Document", "Forex gain/loss automation: solution architecture"],
               ["Version", "0.2 – Tally.ERP 9 as primary platform; flowcharts added"],
               ["Date", "27 October 2026"],
               ["Prepared by", "[Name], AI / automation"],
               ["Approvers", "Technical partner; IT security lead"],
               ["Changes from 0.1", "New section 5 (Tally.ERP 9 platform); manual and automated flowcharts; "
                "forex-adjustment journals and Balance Sheet check at G5; ERP 9 calibration checklist"]]),
    ("h1", "2. Purpose and scope"),
    ("p", "This document describes how the firm's manual forex gain/loss working for Tally-based clients (Uganda, "
          "UGX functional currency) is automated as a code-signed Windows desktop application supported by a central "
          "approval service. Most clients run Tally.ERP 9, so Tally.ERP 9 is the primary platform; TallyPrime is "
          "supported through the same XML interface."),
    ("p", "Quality target: no system can guarantee 100% accuracy on its own. The target is that every figure either "
          "passes a full set of automated checks or is stopped and routed to a named person, with nothing posted on a "
          "guess. Every posted figure is traceable to source vouchers, a versioned rule, an approved closing rate and "
          "a named approver."),
    ("bullets", ["In scope: read-only extraction from Tally.ERP 9 / TallyPrime; ledger scoping and the Note 1 rate; "
                 "the A–H working in Excel; reversal, realised and unrealised journals; tie-out and audit trail.",
                 "Out of scope for v0.x: direct posting without a person importing the approved file; automatic rate "
                 "download; non-Tally systems."]),
    ("h1", "3. Current manual process (Tally.ERP 9)"),
    ("flow", "manual"),
    ("caption", "Figure 1 – Current manual process. Dashed/red boxes are risk points."),
    ("p", "Steps 7–10 repeat for every ledger. The weaknesses addressed by this design: the client's company "
          "settings are changed (country switched to UAE, Tally Audit enabled); a shared generic credential removes "
          "individual accountability; exporting, VLOOKUPs and the Note 1 rate are done by hand in Excel; cases the "
          "chart does not cover are decided inconsistently; and there is no tamper-evident record of approvals."),
    ("h1", "4. Key design decisions"),
    ("table", [["Decision", "What it means"],
               ["Do not modify client data", "Read ledgers and vouchers over Tally's XML interface. No country change, "
                "no Tally Audit, no shared login."],
               ["Deterministic calculation", "Python Decimal code; same input, same output. No AI produces any number."],
               ["Fail closed", "Unknown formats, unbalanced vouchers, mismatches, missing rates or unapproved gates "
                "stop the run; uncovered cases go to a reviewer."],
               ["Server-side authorization", "The .exe holds no secrets; the approval service enforces roles, "
                "assignments, gate order and segregation of duties."],
               ["Approvals bound to data", "Each approval is tied to a SHA-256 hash of what was reviewed."],
               ["A person posts", "After partner approval the app writes a Tally import file; a person imports it and "
                "the app proves the books tie."]]),
    ("h1", "5. Tally.ERP 9 platform considerations"),
    ("h2", "5.1 Product status"),
    ("p", "Tally.ERP 9 continues to work but is no longer developed, and TSS renewal for ERP 9 was discontinued from "
          "16 August 2026. Client installations will therefore stay on a mix of older releases with no further fixes. "
          "Consequences for this project: calibrate against each ERP 9 release in use, record the Tally product and "
          "release in every run, and advise clients on upgrading as a separate engagement matter."),
    ("h2", "5.2 Enabling the XML interface"),
    ("steps", ["Gateway of Tally > F12: Configure > Advanced Configuration.",
               "Set 'Tally.ERP 9 is acting as' to Both (or Server); Enable ODBC server = Yes; Port = 9000.",
               "Accept the restart prompt; reload the company.",
               "Check http://localhost:9000 in a browser – Tally replies that the server is running.",
               "On shared machines, set 'acting as' back to None after the run so the port is not left open."]),
    ("h2", "5.3 Extraction details"),
    ("bullets", ["Inline TDL collection exports (used by the app) are documented and supported in Tally.ERP 9.",
                 "Amount text depends on the currency master (symbol, symbol before/after the amount, space). The "
                 "parser accepts both prefix and suffix symbols; any other format stops the run.",
                 "The app sends UTF-8 requests; Tally's own examples use UTF-16. If non-English company or ledger "
                 "names fail during calibration, switch to UTF-16 requests.",
                 "Large companies: if a full-year voucher export times out, extract month by month."]),
    ("h2", "5.4 ERP 9's own forex calculation"),
    ("p", "When a standard rate is set in the currency master, Tally.ERP 9 shows an automatic 'Unadjusted Forex "
          "Gain/Loss' line in the Balance Sheet. It is not a voucher and never appears in an export. It clears only "
          "when gain/loss journals are posted through a voucher type/class enabled for forex gain/loss adjustments. "
          "Therefore the app's journals must be imported as forex-adjustment journals, and G5 includes confirming "
          "that this Balance Sheet line is nil. Before the first live import, create one forex-adjustment journal "
          "by hand in a test company, export it, and align jv_import.xml to that format."),
    ("h2", "5.5 Importing journals"),
    ("bullets", ["Path: Gateway of Tally > Import of Data > Vouchers; errors are written to Tally.imp in the Tally folder.",
                 "Set 'Ignore errors & continue during data import' (F12 > General) to No, so a partial import cannot "
                 "pass silently.",
                 "Import first into a test copy of the company; the tie-out step then proves the live import."]),
    ("h2", "5.6 Why the manual SOP switches the country"),
    ("p", "The Forex Transactions report (Analysis & Verification > Verify) belongs to ERP 9's international audit "
          "tools, which is most likely why the SOP sets the country to UAE. The app does not need this report: it "
          "reads every voucher and identifies forex entries itself."),
    ("h2", "5.7 Migration and security cautions"),
    ("bullets", ["Opening ERP 9 data in TallyPrime converts it one way; only ever do this on a copy.",
                 "Tally's XML port has no login of its own: keep it reachable from localhost only and firewalled.",
                 "ERP 9 receives no further fixes: keep the host machine patched, encrypted (BitLocker) and off "
                 "untrusted networks."]),
    ("h1", "6. System architecture"),
    ("table", [["Trust zone 1: staff laptop (Windows)", "Trust zone 2: firm cloud (Microsoft 365 / Azure)"],
               ["Tally.ERP 9 / TallyPrime – XML server on localhost:9000", "Entra ID – SSO with MFA, app roles"],
               ["Tally connector – read-only XML extraction", "Approval service – runs, gates G1–G5, RBAC, maker-checker"],
               ["Rules and calc engine – deterministic, no AI", "Audit log – append-only, hash-chained"],
               ["Excel and journal builder – firm template, import file", "Document store – SharePoint, per-client access"],
               ["Encrypted local cache – key in Windows Credential Manager", ""]]),
    ("h1", "7. Calculation rules"),
    ("table", [["Opening balance", "During the year", "Result"],
               ["FC", "FC", "Calculate"], ["FC", "Mixed", "Do not calculate"], ["Mixed", "Mixed", "Do not calculate"],
               ["Mixed", "FC", "Do not calculate"], ["Zero", "FC", "Reviewer (policy setting)"],
               ["Any", "More than one FC", "Reviewer"], ["Income/expense ledger", "Any", "Excluded"],
               ["Group not set as monetary", "Any", "Reviewer (IAS 21)"]]),
    ("p", "Note 1: use the most recent entries on the same side as the closing balance until they cover the FC "
          "balance, pro-rating the last entry; if they run out, use the opening rate after reversing last year's "
          "unrealised entry. C = D ÷ B; E = D − A; G = B × F; H = G − D. Amounts are signed (Dr +, Cr −), so a "
          "positive E or H is always a gain. Journal lines are rounded to whole shillings; the gain/loss ledger "
          "takes the balancing figure."),
    ("h1", "8. Automated workflow and approval gates"),
    ("flow", "auto"),
    ("caption", "Figure 2 – Automated process. Red boxes are human approval gates."),
    ("table", [["Gate", "Approver", "What is approved"],
               ["G1 Closing rates", "Rate checker, not the preparer", "Rate per currency at period end, with source"],
               ["G2 Scope review", "Reviewer", "Included/excluded ledgers, overrides, LY reversal status"],
               ["G3 Working sign-off", "Reviewer", "Full working, items above materiality, Note 1 fallbacks"],
               ["G4 Posting approval", "Partner, not the preparer", "Reversal, realised and unrealised journals"],
               ["G5 Close and lock", "Reviewer", "Diff = 0 for every ledger; ERP 9 'Unadjusted Forex Gain/Loss' "
                "line is nil; Tally.imp shows no errors"]]),
    ("bullets", ["Gates are approved in order; an approved gate cannot be edited.",
                 "Approvals are bound to the hash of the data reviewed; the app re-extracts Tally before release."]),
    ("h1", "9. Security, authentication and authorization"),
    ("table", [["Role", "Can do", "Cannot do"],
               ["Preparer", "Extract, enter rates, calculate, submit gates", "Approve anything"],
               ["Rate checker", "Approve G1", "Approve rates they entered"],
               ["Reviewer", "Approve G2, G3, G5", "Approve own submissions"],
               ["Partner", "Approve G4", "Approve posting on a run they prepared"],
               ["IT admin", "Users, assignments, versions", "See or change client workings"]]),
    ("bullets", ["Entra ID single sign-on with MFA; no passwords in the app; token cache encrypted (DPAPI).",
                 "Local cache encrypted; workings stored in SharePoint with per-client permissions.",
                 "Hash-chained audit log on the server and locally; XML parsed with defusedxml.",
                 "Code-signed build; dependency audit (pip-audit) and tests run before every build.",
                 "Confirm hosting and data residency against client confidentiality and data-protection obligations."]),
    ("h1", "10. Quality assurance"),
    ("bullets", ["Every voucher balances; opening + entries = Tally closing (UGX and FC).",
                 "Excel formulas are checked against engine values; unit tests cover chart, Note 1, parser, journals.",
                 "Golden data: reproduce 2–3 years of signed-off workings to the shilling.",
                 "Calibrate on at least three ERP 9 clients across the releases in use, plus one TallyPrime client.",
                 "One parallel run with the manual process before go-live; Diff = 0 enforced after posting."]),
    ("h1", "11. Packaging and deployment"),
    ("bullets", ["PyInstaller one-folder build (Python 3.14) after pip-audit and the test suite.",
                 "Authenticode signing with timestamp; MSI via Intune; signed updates; outdated versions rejected."]),
    ("h1", "12. Implementation roadmap"),
    ("table", [["#", "Phase", "Duration", "Exit criteria"],
               ["1", "Freeze rules, golden data", "1–2 weeks", "Partner sign-off"],
               ["2", "ERP 9 calibration (3+ clients, each release)", "2–3 weeks", "All checks pass, signs confirmed"],
               ["3", "Calc engine on real data", "2–3 weeks", "Golden data reproduced"],
               ["4", "ERP 9 forex-adjustment import format", "1–2 weeks", "Clean import on test company; BS line nil"],
               ["5", "Identity and approval backend", "3–4 weeks (parallel)", "Security review passed"],
               ["6", "Approval screens", "2 weeks", "User acceptance"],
               ["7", "Package, sign, security test", "2–3 weeks", "No open high-risk findings"],
               ["8", "Parallel run and go-live", "1 cycle", "Zero unexplained differences"]]),
    ("h1", "13. Open policy decisions"),
    ("table", [["Decision", "Recommendation", "Owner"],
               ["Zero opening balance, all entries FC", "Review each until policy agreed", "Technical partner"],
               ["Ledger with two or more currencies", "Review", "Technical partner"],
               ["Advances / non-monetary items", "Exclude (IAS 21) – confirm", "Technical partner"],
               ["Closing rate source", "Keep SOP (URA); record source", "Partner"],
               ["Standard rate in ERP 9 currency master", "Set equal to the approved closing rate or leave blank – "
                "decide so the BS line is explainable", "Technical partner"],
               ["Clients remaining on ERP 9", "Advise on upgrade separately", "Engagement partner"]]),
    ("h1", "Appendix A – Tally.ERP 9 calibration checklist"),
    ("steps", ["Record the ERP 9 release (Gateway of Tally > F1: Help > About).",
               "Enable the XML interface (section 5.2) on a test copy of the company.",
               "Run calibrate.py; both checks must PASS.",
               "A known debtor shows positive, a known creditor negative; FC closings match F12 foreign-currency view.",
               "Every currency symbol is mapped; note whether the symbol is before or after the amount.",
               "Hand-post one forex-adjustment journal, export it, compare with jv_import.xml; import into the test "
               "company with 'Ignore errors & continue' = No; check Tally.imp and the Balance Sheet line.",
               "Repeat for each ERP 9 release in use and one TallyPrime client."]),
]


def draw_flow(columns, legend_key, path):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import FancyBboxPatch, Rectangle

    box_w, box_h, gap, cols_x = 3.1, 0.75, 0.35, [0.15, 3.75]
    rows = max(len(c) for c in columns)
    height = 0.6 + rows * (box_h + gap) - gap + 0.75
    fig, ax = plt.subplots(figsize=(7, height))
    ax.set_xlim(0, 7)
    ax.set_ylim(0, height)
    ax.axis("off")
    line = "#5F5E5A"
    chain = []
    for ci, column in enumerate(columns):
        for ri, (kind, head, sub) in enumerate(column):
            x = cols_x[ci]
            y = height - 0.6 - ri * (box_h + gap) - box_h
            fill, edge = COLORS[kind]
            ax.add_patch(FancyBboxPatch((x, y), box_w, box_h, boxstyle="round,pad=0,rounding_size=0.1",
                                        fc=fill, ec=edge, lw=1, ls="--" if kind == "risk" else "-"))
            ax.text(x + box_w / 2, y + box_h * 0.64, head, ha="center", va="center", fontsize=9,
                    weight="bold", color=edge)
            ax.text(x + box_w / 2, y + box_h * 0.3, sub, ha="center", va="center", fontsize=7.5, color="#444441")
            chain.append((x + box_w / 2, y, y + box_h))
    arrow = dict(arrowstyle="->", color=line, lw=1)
    for (x1, bottom1, _), (x2, _, top2) in zip(chain, chain[1:]):
        if x1 == x2:
            ax.annotate("", xy=(x2, top2), xytext=(x1, bottom1), arrowprops=arrow)
        else:
            mid_x, low, high = (cols_x[0] + box_w + cols_x[1]) / 2, bottom1 - 0.18, height - 0.35
            ax.plot([x1, x1, mid_x, mid_x, x2], [bottom1, low, low, high, high], color=line, lw=1)
            ax.annotate("", xy=(x2, top2), xytext=(x2, high), arrowprops=arrow)
    lx = 0.15
    for kind, label in LEGENDS[legend_key]:
        fill, edge = COLORS[kind]
        ax.add_patch(Rectangle((lx, 0.12), 0.18, 0.18, fc=fill, ec=edge, lw=1, ls="--" if kind == "risk" else "-"))
        ax.text(lx + 0.26, 0.21, label, va="center", fontsize=8, color="#444441")
        lx += 0.4 + 0.075 * len(label)
    fig.savefig(path, dpi=200, bbox_inches="tight")
    plt.close(fig)


def build(path: Path) -> None:
    from docx import Document
    from docx.shared import Inches, Pt

    doc = Document()
    doc.styles["Normal"].font.name = "Calibri"
    doc.styles["Normal"].font.size = Pt(10.5)
    doc.add_heading("Forex Gain/Loss Automation", level=0)
    doc.add_paragraph().add_run("Solution architecture · Tally.ERP 9 (primary) and TallyPrime · v0.2 · "
                                "27 October 2026").italic = True
    doc.sections[0].footer.paragraphs[0].text = "Confidential - internal use only"
    tmp = Path(tempfile.mkdtemp())
    for kind, content in DOC:
        if kind == "h1":
            doc.add_heading(content, level=1)
        elif kind == "h2":
            doc.add_heading(content, level=2)
        elif kind == "p":
            doc.add_paragraph(content)
        elif kind == "caption":
            doc.add_paragraph().add_run(content).italic = True
        elif kind == "bullets":
            for item in content:
                doc.add_paragraph(item, style="List Bullet")
        elif kind == "steps":
            for number, item in enumerate(content, start=1):
                para = doc.add_paragraph(style="List Paragraph")
                para.add_run(f"{number}. ").bold = True
                para.add_run(item)
        elif kind == "flow":
            image = tmp / f"{content}.png"
            draw_flow(MANUAL_FLOW if content == "manual" else AUTO_FLOW, content, image)
            doc.add_picture(str(image), width=Inches(6.3))
        elif kind == "table":
            table = doc.add_table(rows=0, cols=len(content[0]))
            table.style = "Light Grid Accent 1"
            for r, row in enumerate(content):
                cells = table.add_row().cells
                for c, value in enumerate(row):
                    cells[c].text = str(value)
                    if r == 0:
                        for run in cells[c].paragraphs[0].runs:
                            run.font.bold = True
            doc.add_paragraph()
    doc.save(path)
    shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    build(OUT)
    docs = Path("forex_automation") / "docs"
    if docs.exists():
        shutil.copy(OUT, docs / OUT.name)
    print(f"Written: {OUT.resolve()}")