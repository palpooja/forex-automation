"""Guided forex run - the default when ForexApp.exe or `python -m forex_app` starts.

Finds whichever Tally is open, lets you pick the loaded company and period, extracts
read-only, calculates the working and stops at every human approval gate (G1-G5).
Each step is repeatable: resume with  python -m forex_app run --run <folder>."""
from __future__ import annotations

import argparse
import csv
import getpass
import json
import os
import re
import shutil
import sys
import textwrap
import tomllib
import uuid
from datetime import date, datetime, timezone
from pathlib import Path

from forex_app import __version__
from forex_app.approvals.gates import FinalGates, LocalGates, Rejected, ServerGates
from forex_app.audit.log import AuditLog
from forex_app.checks import ChecksFailed, closing_balance_check, forex_ledgers, require_all, voucher_balance_check
from forex_app.cli import (_date, _input, _journals, _load_extract, _load_run, _save_run, confirm_close,
                           gain_loss_ledgers)
from forex_app.config import Settings, app_dir, default_config_path, load_settings
from forex_app.engine import (build_working, rate_basis, dataset_fingerprint, open_review_items, scope_fingerprint,
                              working_fingerprint)
from forex_app.inputs import load_overrides, load_prior, load_rates
from forex_app.models import ZERO, CheckResult, Status, ledgers_to_dict
from forex_app.reports.excel_report import excel_parity_check, write_working
from forex_app.reports.jv_builder import expected_balances, journals_fingerprint, to_tally_xml, write_journals_csv
from forex_app.rules.classify import scope_ledgers
from forex_app.security.crypto_store import write_encrypted
from forex_app.security.integrity import canonical_hash, file_sha256
from forex_app.tally.client import TallyClient
from forex_app.tally.discovery import default_period, find_tally, loaded_companies, probe, silent_tally_ports
from forex_app.tally.extract import extract_company
from forex_app.tally.parser import TallyParser

_CURRENT_RUN: Path | None = None
PICK = None   # set by the window: replaces the numbered list in choose()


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
    if PICK:
        return PICK(prompt, options)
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
            "runs": app_dir() / Path(os.path.expandvars(raw.get("runs", {}).get("folder", "runs"))).expanduser(),
            "validated_import": bool(raw.get("journal", {}).get("import_format_validated", False))}


def _show_checks(checks: list[CheckResult]) -> None:
    for c in checks:
        print(f"  [{'PASS' if c.passed else 'FAIL'}] {c.name}: {c.details}")


def _parser(settings: Settings) -> TallyParser:
    return TallyParser(settings.currency_symbols, settings.rules.fx_gain_loss_ledgers, settings.debit_is_negative,
                       settings.rules.monetary_groups | settings.rules.pl_groups | settings.rules.non_monetary_groups, settings.rules.base_currency)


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
    if extra["mode"] == "final":
        client_id, release = re.sub(r"[^A-Za-z0-9]+", "_", company.name).strip("_")[:30], "not recorded"
    else:
        client_id = ask("Client code (letters, digits, - or _)", pattern=r"[A-Za-z0-9_-]{2,30}")
        release = ask(f"{inst.product} release from F1: Help > About (e.g. 6.6.3)", pattern=r".*\d.*")
    print("\nReading from Tally (nothing in Tally is changed)...")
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


def _decide(run_dir: Path, run: dict, items, rated: set[str]) -> None:
    path = run_dir / "overrides.csv"
    rows: dict[str, list[str]] = {}
    if path.exists():
        with open(path, newline="", encoding="utf-8-sig") as fh:
            rows = {r["ledger"]: [r["ledger"], r["decision"], r["currency"], r["reason"]] for r in csv.DictReader(fh)}
    print(f"\n{len(items)} ledger(s) are not covered by the rules. Choose for each one:")
    for d in items:
        if d.reason.startswith("In prior-year file but not found"):
            raise ValueError(f"'{d.ledger}' is in last year's file but not in Tally - fix the file and resume"
                             " with --redo prior")
        print(f"\n  {d.ledger}\n    Why: {d.reason}")
        choice = ask("    C = calculate, N = do not calculate", pattern=r"[CcNnEe]").upper()
        currency = d.currency if d.currency in rated else ""
        if choice == "C" and not currency:
            currency = ask(f"    Currency code ({', '.join(sorted(rated))})", pattern="(?i)" + "|".join(rated)).upper()
        rows[d.ledger] = [d.ledger, "CALCULATE" if choice == "C" else "EXCLUDE", currency,
                          ask("    Reason", default=d.reason[:70])]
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


def _excel(path: Path, working, checks, run: dict, settings: Settings, journals, prior, tieout=None) -> None:
    try:
        write_working(path, working, checks, _info(run) | gain_loss_ledgers(settings, working), tieout=tieout,
                      journals=journals, prior=prior)
    except PermissionError:
        raise ValueError(f"Cannot write {path.name} - close it in Excel and run again") from None


def _calculate(run_dir: Path, run: dict, settings: Settings, ledgers):
    while True:
        prior, rates = load_prior(_input(run, "prior")), load_rates(_input(run, "rates"))
        working = build_working(ledgers, rates, prior, settings.rules,
                                run["dataset_hash"], load_overrides(_input(run, "overrides")), _date(run["to"]),
                                _date(run["from"]))
        open_items = open_review_items(working)
        if not open_items:
            break
        _decide(run_dir, run, open_items, set(rates))
    checks = [closing_balance_check(ledgers, scope_ledgers(ledgers, prior)), excel_parity_check(working)]
    print("\nChecks:")
    _show_checks(checks)
    require_all(checks)
    excel = run_dir / f"forex_working_{run['client_id']}.xlsx"
    journals = _journals(run, settings, working, prior)
    _excel(excel, working, checks, run, settings, journals, prior)
    return working, prior, excel, journals


def _scope_gate(run_dir: Path, run: dict, working, prior, excel: Path, gates) -> None:
    scope_hash = canonical_hash({"scope": scope_fingerprint(working),
                                 "prior": run["inputs"].get("prior", {}).get("sha256"),
                                 "overrides": run["inputs"].get("overrides", {}).get("sha256")})
    others = [d for d in working.decisions if d.status is not Status.CALCULATE]
    auto = [d for d in working.decisions if d.status is Status.CALCULATE and ";" in d.reason]
    lines = [f"{len(working.decisions)} ledgers in scope: {len(working.lines)} calculated, {len(others)} not calculated."]
    lines += [f"  CALCULATE {d.ledger[:38]:<39} {d.reason}" for d in auto]
    lines += [f"  {d.status.value:<9} {d.ledger[:38]:<39} {d.reason}" for d in others[:40]]
    prior = working.prior
    lines.append(f"Last year's unrealised entries: {len(prior)} ledger(s)" if prior
                 else "Last year's unrealised entries: none (no prior-year file, no reversal found in Tally)")
    lines += [f"  {p.ledger[:38]:<39}{p.unrealised:>15,.0f}  "
              f"{'reversal already posted in Tally' if p.reversal_posted else 'reversed by this run'}"
              for p in list(prior.values())[:40]]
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
    rows += ["Basis of Ex Rate (C):"] + [line for ln in working.lines for line in
                                         [f"  {ln.ledger}"] + textwrap.wrap(rate_basis(ln), 96, initial_indent="      ",
                                                                         subsequent_indent="      ")]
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


def _tieout(run_dir: Path, run: dict, settings: Settings, ledgers, working, journals, prior, gates) -> None:
    print("\nTie-out: reading balances from Tally after the import...")
    fresh = _fresh(settings, run)
    expected = expected_balances(ledgers, journals)
    tie = {n: ((fresh[n].tally_closing_ugx or ZERO) if n in fresh else ZERO, e) for n, e in expected.items()}
    bad = [f"{n}: TB {a:,.0f} vs expected {e:,.0f}" for n, (a, e) in sorted(tie.items()) if a != e]
    check = CheckResult("After import: As per TB = expected balance", not bad,
                        "All ledgers tie" if not bad else "; ".join(bad))
    posted = run_dir / f"forex_working_{run['client_id']}_posted.xlsx"
    _excel(posted, working, [check], run, settings, journals, prior, tieout=tie)
    _show_checks([check])
    if bad:
        raise ChecksFailed([check])
    if isinstance(gates, FinalGates):
        print("  Check in Tally: the import showed no errors, and the Balance Sheet has no 'Unadjusted Forex Gain/Loss'.")
        confirmed = {}
    else:
        confirmed = confirm_close(yes)
    tie_hash = canonical_hash({"tie": {n: [str(a), str(e)] for n, (a, e) in sorted(tie.items())}, **confirmed})
    summary = f"{len(tie)} ledgers tie to Tally after import (Diff = 0)."
    gates.request("G5", tie_hash, summary, [posted])


def _wizard(args) -> int:
    global _CURRENT_RUN
    settings = load_settings(args.config)
    extra = _extra(args.config)
    if args.save_to:
        extra["runs"] = Path(args.save_to)
    print(f"\nForex gain/loss working v{__version__}")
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
             else FinalGates(run_dir, run["prepared_by"]) if extra["mode"] == "final"
             else LocalGates(run_dir, {run["prepared_by"], run.get("windows_user", "")}, extra["identity"]))
    currencies = _currencies(ledgers)
    if not currencies:
        print("No foreign-currency balances or entries found - nothing to calculate.")
        return 0
    _rates(run_dir, run, currencies, gates)
    _prior(run_dir, run)
    working, prior, excel, journals = _calculate(run_dir, run, settings, ledgers)
    if working.posted:
        print("\nNOTE: gain/loss journals dated the period end are already in Tally. The working uses the balances"
              " before them (TB-1).\n  Only entries still missing from Tally are drafted.")
    _scope_gate(run_dir, run, working, prior, excel, gates)
    _working_gate(working, excel, gates)
    if not journals:
        if isinstance(gates, FinalGates):
            gates.confirm("G4", working_fingerprint(working), "No journals needed.", [excel])
        print("No journals needed: Tally already holds every entry. Done.")
        return 0
    jv_hash = _journal_gate(run_dir, journals, excel, gates)
    _release(run_dir, run, settings, extra, journals, jv_hash)
    _tieout(run_dir, run, settings, ledgers, working, journals, prior, gates)
    ok, message = AuditLog(run_dir / "audit.jsonl").verify()
    print(f"\nRun complete and locked. {message}.\nFolder: {run_dir.resolve()}")
    return 0 if ok else 3


def main(argv: list[str] | None = None, pause: bool = True) -> int:
    ap = argparse.ArgumentParser(prog="forex-wizard", description="Guided forex gain/loss working for Tally")
    ap.add_argument("--config", type=Path, help="path to settings.toml")
    ap.add_argument("--run", type=Path, help="resume an existing run folder")
    ap.add_argument("--save-to", help="folder for new workings (default: runs.folder in settings)")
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
    except (KeyboardInterrupt, EOFError):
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
    if pause and getattr(sys, "frozen", False):
        try:
            input("\nPress Enter to close...")
        except EOFError:
            pass
    return code


if __name__ == "__main__":
    raise SystemExit(main())
