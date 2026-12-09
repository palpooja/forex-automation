"""Command-line front end for the forex workflow.

Every command checks the gate before it, records what it did in the audit log,
and stops on any failed check or missing approval (fail closed)."""
from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import replace
from datetime import date, datetime, timezone
from pathlib import Path

from forex_app import __version__
from forex_app.approvals.client import GATES, ApprovalClient
from forex_app.audit.log import AuditLog
from forex_app.checks import (ChecksFailed, closing_balance_check, forex_ledgers, require_all,
                              voucher_balance_check)
from forex_app.config import Settings, demo_rules, load_settings
from forex_app.engine import (build_working, dataset_fingerprint, journal_ledgers, open_review_items,
                              scope_fingerprint, working_fingerprint)
from forex_app.inputs import load_overrides, load_prior, load_rates
from forex_app.models import ZERO, CheckResult, Status, Working, ledgers_from_dict, ledgers_to_dict
from forex_app.reports.excel_report import excel_parity_check, write_working
from forex_app.reports.jv_builder import (build_journals, expected_balances, journals_fingerprint,
                                          to_tally_xml, write_journals_csv)
from forex_app.rules.classify import scope_ledgers
from forex_app.security.integrity import canonical_hash, file_sha256


def _date(text: str) -> date:
    return date.fromisoformat(text)


def _load_run(run_dir: Path) -> dict:
    path = run_dir / "run.json"
    if not path.exists():
        raise ValueError(f"{run_dir} has no run.json - run 'extract' first")
    return json.loads(path.read_text(encoding="utf-8"))


def _save_run(run_dir: Path, run: dict) -> None:
    (run_dir / "run.json").write_text(json.dumps(run, indent=2), encoding="utf-8")


def _identity(settings: Settings):
    dev_user = os.environ.get("FOREX_DEV_USER")
    if dev_user and settings.server_url.startswith(("http://127.0.0.1", "http://localhost")):
        return dev_user.lower(), None
    from forex_app.security.auth import Authenticator
    auth = Authenticator(settings.tenant_id, settings.client_id, settings.api_scope)
    auth.token()
    return auth.username().lower(), auth.token


def _approvals(settings: Settings, token_provider) -> ApprovalClient:
    return ApprovalClient(settings.server_url, token_provider, settings.verify_tls)


def _audit(run_dir: Path, user: str, action: str, details: dict) -> None:
    AuditLog(run_dir / "audit.jsonl").append(user, action, details)


def _load_extract(run_dir: Path, run: dict):
    from forex_app.security.crypto_store import read_encrypted
    ledgers = ledgers_from_dict(json.loads(read_encrypted(run_dir / "extract.enc")))
    if dataset_fingerprint(run["company"], _date(run["from"]), _date(run["to"]), ledgers) != run["dataset_hash"]:
        raise ValueError("Local extract does not match the registered dataset hash (changed or corrupted)")
    return ledgers


def _input(run: dict, key: str) -> Path | None:
    item = run.get("inputs", {}).get(key)
    if not item:
        return None
    path = Path(item["path"])
    if file_sha256(path) != item["sha256"]:
        raise ValueError(f"Input file changed after calculate: {path}")
    return path


def _recompute(run_dir: Path, run: dict, settings: Settings):
    rates_path = _input(run, "rates")
    if rates_path is None:
        raise ValueError("Run 'calculate' first")
    ledgers = _load_extract(run_dir, run)
    prior = load_prior(_input(run, "prior"))
    working = build_working(ledgers, load_rates(rates_path), prior, settings.rules, run["dataset_hash"],
                            load_overrides(_input(run, "overrides")), _date(run["to"]),
                            _date(run["from"]))
    return ledgers, working, prior


def gain_loss_ledgers(settings: Settings, working: Working) -> dict[str, str]:
    realised, unrealised = journal_ledgers(working.ledgers, settings.realised_ledger, settings.unrealised_ledger,
                                           settings.rules.fx_gain_loss_ledgers)
    return {"realised_ledger": realised, "unrealised_ledger": unrealised}


def _journals(run: dict, settings: Settings, working: Working, prior):
    names = gain_loss_ledgers(settings, working)
    unposted = replace(working, lines=[ln for ln in working.lines if ln.ledger not in working.posted])
    return build_journals(unposted, prior, _date(run["from"]), _date(run["to"]), names["realised_ledger"],
                          names["unrealised_ledger"])


def _fresh_extract(settings: Settings, run: dict):
    from forex_app.tally.extract import extract_company, make_tally
    client, parser = make_tally(settings)
    ledgers, _ = extract_company(client, parser, run["company"], _date(run["from"]), _date(run["to"]))
    return ledgers


CLOSE_CHECKS = (
    ("import_no_errors",
     "Did the import show no errors (TallyPrime: import summary; Tally.ERP 9: Tally.imp in the Tally folder)?",
     "The journal import showed errors. Correct them in Tally, then run the tie-out again."),
    ("unadjusted_forex_line_nil",
     "Is the 'Unadjusted Forex Gain/Loss' line in Tally's Balance Sheet nil (not shown)?",
     "The 'Unadjusted Forex Gain/Loss' line must be nil before close (architecture 5.4). Check the journals were "
     "imported through a voucher class enabled for forex gain/loss adjustments and the currency master's standard "
     "rate, fix in Tally, then run the tie-out again."),
)


def confirm_close(ask) -> dict[str, bool]:
    """G5 needs a clean import and a nil 'Unadjusted Forex Gain/Loss' line; otherwise the run stops."""
    for _, question, stop in CLOSE_CHECKS:
        if not ask(question):
            raise ValueError(stop)
    return {key: True for key, _, _ in CLOSE_CHECKS}


def _run_info(run: dict, user: str) -> dict[str, str]:
    return {"client_id": run["client_id"], "company": run["company"],
            "period": f"{run['from']} to {run['to']}", "run_id": run["run_id"],
            "dataset_hash": run["dataset_hash"], "rule_version": run["rule_version"],
            "tally_release": run.get("tally", {}).get("release", ""),
            "prepared_by": run["prepared_by"], "generated_by": user,
            "generated_at": datetime.now(timezone.utc).isoformat()}


def _print_summary(working: Working) -> None:
    print(f"{'Ledger':<30}{'B (FC)':>14}{'C rate':>12}{'E realised':>15}{'H unrealised':>15}")
    for ln in working.lines:
        print(f"{ln.ledger:<30}{ln.b:>14,.2f}{ln.c:>12,.4f}{ln.e:>15,.0f}{ln.h:>15,.0f}")
    for d in working.decisions:
        if d.status is not Status.CALCULATE:
            print(f"  [{d.status.value}] {d.ledger}: {d.reason}")


def cmd_demo(args) -> int:
    from forex_app.sample_data import demo_dataset
    ds = demo_dataset()
    checks = [voucher_balance_check(ds.vouchers),
              closing_balance_check(ds.ledgers, scope_ledgers(ds.ledgers, ds.prior))]
    require_all(checks)
    dataset_hash = dataset_fingerprint(ds.company, ds.start, ds.end, ds.ledgers)
    working = build_working(ds.ledgers, ds.rates, ds.prior, demo_rules(), dataset_hash, period_end=ds.end,
                            period_start=ds.start)
    checks.append(excel_parity_check(working))
    require_all(checks)
    out = args.out
    out.mkdir(parents=True, exist_ok=True)
    info = {"company": ds.company, "period": f"{ds.start} to {ds.end}", "mode": "DEMO - not for posting",
            "prepared_by": "demo", "realised_ledger": "Realised Exchange Gain/Loss",
            "unrealised_ledger": "Unrealised Exchange Gain/Loss"}
    journals = build_journals(working, ds.prior, ds.start, ds.end, info["realised_ledger"], info["unrealised_ledger"],
                              tag="DEMO - ")
    write_working(out / "forex_working_DEMO.xlsx", working, checks, info, demo=True, journals=journals, prior=ds.prior)
    write_journals_csv(journals, out / "jv_draft_DEMO.csv")
    AuditLog(out / "audit.jsonl").append("demo", "demo_run", {"dataset_hash": dataset_hash,
                                                              "working_hash": working_fingerprint(working)})
    _print_summary(working)
    print(f"\nDemo output written to {out.resolve()}")
    return 0


def cmd_login(args, settings: Settings) -> int:
    user, _ = _identity(settings)
    print(f"Signed in as {user}")
    return 0


def cmd_extract(args, settings: Settings) -> int:
    from forex_app.security.crypto_store import write_encrypted
    from forex_app.tally.extract import extract_company, make_tally
    run_dir = args.run
    if (run_dir / "run.json").exists():
        raise ValueError(f"{run_dir} already holds a run - use a new folder")
    start, end = _date(args.from_date), _date(args.to_date)
    if start >= end:
        raise ValueError("--from must be before --to")
    user, token = _identity(settings)
    client, parser = make_tally(settings)
    ledgers, vouchers = extract_company(client, parser, args.company, start, end)
    fx_names = forex_ledgers(ledgers)
    require_all([voucher_balance_check(vouchers), closing_balance_check(ledgers, fx_names)])
    dataset_hash = dataset_fingerprint(args.company, start, end, ledgers)
    run_id = _approvals(settings, token).create_run(args.client_id, args.company, f"{start}..{end}",
                                                    dataset_hash, settings.rules.rule_version)
    run_dir.mkdir(parents=True, exist_ok=True)
    write_encrypted(run_dir / "extract.enc", json.dumps(ledgers_to_dict(ledgers)).encode("utf-8"))
    run = {"run_id": run_id, "client_id": args.client_id, "company": args.company,
           "from": start.isoformat(), "to": end.isoformat(), "dataset_hash": dataset_hash,
           "rule_version": settings.rules.rule_version, "app_version": __version__, "prepared_by": user,
           "tally": {"release": args.tally_release},
           "inputs": {}, "artifacts": {}, "summaries": {}, "open_review_items": None}
    _save_run(run_dir, run)
    _audit(run_dir, user, "extract", {"run_id": run_id, "dataset_hash": dataset_hash,
                                      "vouchers": len(vouchers), "forex_ledgers": len(fx_names)})
    print(f"Extract OK: {len(vouchers)} vouchers, {len(fx_names)} forex ledgers. Run {run_id}.")
    print("Next: forex-app submit --run <folder> --gate G1 --rates <rates.csv>")
    return 0


def cmd_submit(args, settings: Settings) -> int:
    run = _load_run(args.run)
    user, token = _identity(settings)
    approvals = _approvals(settings, token)
    gate = args.gate
    index = GATES.index(gate)
    if index > 0:
        prev = GATES[index - 1]
        approvals.require_approved(run["run_id"], prev, run["artifacts"].get(prev, ""))
    if gate == "G1":
        if args.rates is None:
            raise ValueError("G1 needs --rates <file>")
        rates = load_rates(args.rates)
        wrong = [c for c, r in rates.items() if r.rate_date != _date(run["to"])]
        if wrong:
            raise ValueError(f"Rate date must be the period end {run['to']} for: {', '.join(wrong)}")
        run["artifacts"]["G1"] = file_sha256(args.rates)
        run["summaries"]["G1"] = "; ".join(f"{c} {r.rate} on {r.rate_date} ({r.source})" for c, r in rates.items())
    elif gate in ("G2", "G3") and run.get("open_review_items"):
        raise ValueError(f"{run['open_review_items']} ledger(s) still NEEDS_REVIEW - add reviewer decisions to "
                         "an overrides file and re-run calculate")
    artifact = run["artifacts"].get(gate)
    if not artifact:
        raise ValueError(f"Nothing to submit for {gate} yet - run the step that produces it first")
    approvals.submit(run["run_id"], gate, artifact, run["summaries"].get(gate, ""))
    _save_run(args.run, run)
    _audit(args.run, user, f"submit_{gate}", {"run_id": run["run_id"], "artifact_hash": artifact})
    print(f"{gate} submitted for approval. Artifact hash: {artifact}")
    return 0


def cmd_calculate(args, settings: Settings) -> int:
    run = _load_run(args.run)
    user, token = _identity(settings)
    rates_hash = file_sha256(args.rates)
    _approvals(settings, token).require_approved(run["run_id"], "G1", rates_hash)
    run["inputs"] = {"rates": {"path": str(args.rates.resolve()), "sha256": rates_hash}}
    for key in ("prior", "overrides"):
        path = getattr(args, key)
        if path is not None:
            run["inputs"][key] = {"path": str(path.resolve()), "sha256": file_sha256(path)}
    ledgers, working, prior = _recompute(args.run, run, settings)
    checks = [closing_balance_check(ledgers, scope_ledgers(ledgers, prior)), excel_parity_check(working)]
    require_all(checks)
    open_items = open_review_items(working)
    total_e = sum((ln.e for ln in working.lines), ZERO)
    total_h = sum((ln.h for ln in working.lines), ZERO)
    run["open_review_items"] = len(open_items)
    run["artifacts"]["G2"] = canonical_hash({
        "scope": scope_fingerprint(working),
        "prior": run["inputs"].get("prior", {}).get("sha256"),
        "overrides": run["inputs"].get("overrides", {}).get("sha256")})
    run["artifacts"]["G3"] = working_fingerprint(working)
    for later in ("G4", "G5"):
        run["artifacts"].pop(later, None)
    to_reverse = sum(not p.reversal_posted for p in prior.values())
    run["summaries"]["G2"] = (f"{len(working.decisions)} ledgers in scope, {len(working.lines)} calculated, "
                              f"{len(open_items)} open; LY unrealised: {to_reverse} to reverse in this run, "
                              f"{len(prior) - to_reverse} already reversed")
    flagged = {r: sum(r in "; ".join(ln.remarks) for ln in working.lines) for r in ("materiality", "Note 1")}
    run["summaries"]["G3"] = (f"Realised {total_e:,.0f}; unrealised {total_h:,.0f} (UGX, positive = gain); "
                              f"{flagged['materiality']} above materiality; {flagged['Note 1']} Note 1 fallbacks")
    out = args.run / f"forex_working_{run['client_id']}.xlsx"
    journals = _journals(run, settings, working, prior)
    write_working(out, working, checks, _run_info(run, user) | gain_loss_ledgers(settings, working),
                  journals=journals, prior=prior)
    _save_run(args.run, run)
    _audit(args.run, user, "calculate", {"run_id": run["run_id"], "working_hash": run["artifacts"]["G3"],
                                         "open_review_items": len(open_items)})
    _print_summary(working)
    print(f"\nWorking written to {out}")
    if open_items:
        print(f"{len(open_items)} item(s) need a reviewer decision: add them to an overrides CSV and re-run.")
    return 0


def cmd_build_jv(args, settings: Settings) -> int:
    run = _load_run(args.run)
    user, token = _identity(settings)
    _, working, prior = _recompute(args.run, run, settings)
    if working_fingerprint(working) != run["artifacts"].get("G3"):
        raise ValueError("The working no longer matches what was submitted for G3")
    _approvals(settings, token).require_approved(run["run_id"], "G3", run["artifacts"]["G3"])
    journals = _journals(run, settings, working, prior)
    if not journals:
        print("No journals needed: every amount rounds to zero.")
        return 0
    write_journals_csv(journals, args.run / "jv_draft.csv")
    run["artifacts"]["G4"] = journals_fingerprint(journals)
    run["summaries"]["G4"] = " | ".join(f"{j.narration}: {len(j.lines)} lines" for j in journals)
    _save_run(args.run, run)
    _audit(args.run, user, "build_jv", {"run_id": run["run_id"], "jv_hash": run["artifacts"]["G4"]})
    print(f"Draft journals written to {args.run / 'jv_draft.csv'}. Next: submit G4 for partner approval.")
    return 0


def cmd_release_jv(args, settings: Settings) -> int:
    run = _load_run(args.run)
    user, token = _identity(settings)
    _approvals(settings, token).require_approved(run["run_id"], "G4", run["artifacts"].get("G4", ""))
    _, working, prior = _recompute(args.run, run, settings)
    journals = _journals(run, settings, working, prior)
    if journals_fingerprint(journals) != run["artifacts"]["G4"]:
        raise ValueError("Journals differ from the version the partner approved")
    fresh = _fresh_extract(settings, run)
    if dataset_fingerprint(run["company"], _date(run["from"]), _date(run["to"]), fresh) != run["dataset_hash"]:
        raise ValueError("Tally data changed after approval - start a new run")
    path = args.run / "jv_import.xml"
    path.write_text(to_tally_xml(journals, run["company"], settings.voucher_type, settings.debit_is_negative),
                    encoding="utf-8")
    run["artifacts"]["released_xml"] = file_sha256(path)
    _save_run(args.run, run)
    _audit(args.run, user, "release_jv", {"run_id": run["run_id"], "xml_sha256": run["artifacts"]["released_xml"]})
    print(f"Released {path}. Import it in Tally (Tally.ERP 9: F12 > General > 'Ignore errors & continue during "
          "data import' = No, then Gateway of Tally > Import of Data > Vouchers; TallyPrime: Import > Transactions),"
          " then run 'tieout'.")
    return 0


def cmd_tieout(args, settings: Settings) -> int:
    run = _load_run(args.run)
    user, token = _identity(settings)
    _approvals(settings, token).require_approved(run["run_id"], "G4", run["artifacts"].get("G4", ""))
    ledgers, working, prior = _recompute(args.run, run, settings)
    expected = expected_balances(ledgers, _journals(run, settings, working, prior))
    fresh = _fresh_extract(settings, run)
    tie = {name: ((fresh[name].tally_closing_ugx or ZERO) if name in fresh else ZERO, exp)
           for name, exp in expected.items()}
    bad = [f"{n}: TB {a} vs expected {e}" for n, (a, e) in sorted(tie.items()) if a != e]
    check = CheckResult("After posting: As per TB = expected balance", not bad,
                        "All ledgers tie" if not bad else "; ".join(bad))
    out = args.run / f"forex_working_{run['client_id']}_posted.xlsx"
    journals = _journals(run, settings, working, prior)
    write_working(out, working, [check], _run_info(run, user) | gain_loss_ledgers(settings, working), tieout=tie,
                  journals=journals, prior=prior)
    _audit(args.run, user, "tieout", {"run_id": run["run_id"], "passed": check.passed})
    if bad:
        raise ChecksFailed([check])
    confirmed = confirm_close(lambda q: input(f"{q} (y/n): ").strip().lower() == "y")
    run["artifacts"]["G5"] = canonical_hash({"tie": {n: [str(a), str(e)] for n, (a, e) in tie.items()}, **confirmed})
    run["summaries"]["G5"] = (f"{len(tie)} ledgers tie to the TB after posting; import showed no errors; "
                              "'Unadjusted Forex Gain/Loss' line nil")
    _save_run(args.run, run)
    print(f"Tie-out passed. Posted working: {out}. Next: submit G5 to close and lock.")
    return 0


def cmd_verify_audit(args) -> int:
    ok, message = AuditLog(args.run / "audit.jsonl").verify()
    print(message)
    return 0 if ok else 3


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="forex-app", description="Forex gain/loss automation for TallyPrime")
    parser.add_argument("--config", type=Path, help="path to settings.toml")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("demo", help="run the worked example (no Tally or server needed)")
    p.add_argument("--out", type=Path, default=Path("demo_output"))
    sub.add_parser("login", help="sign in with Microsoft Entra ID")
    p = sub.add_parser("extract", help="read-only extract from Tally")
    p.add_argument("--client-id", required=True)
    p.add_argument("--company", required=True)
    p.add_argument("--from", dest="from_date", required=True, help="YYYY-MM-DD")
    p.add_argument("--to", dest="to_date", required=True, help="YYYY-MM-DD")
    p.add_argument("--tally-release", required=True, help="Tally product and release from F1: Help > About")
    p.add_argument("--run", type=Path, required=True)
    p = sub.add_parser("submit", help="submit a gate for approval")
    p.add_argument("--run", type=Path, required=True)
    p.add_argument("--gate", choices=GATES, required=True)
    p.add_argument("--rates", type=Path)
    p = sub.add_parser("calculate", help="build the A-H working (needs G1)")
    p.add_argument("--run", type=Path, required=True)
    p.add_argument("--rates", type=Path, required=True)
    p.add_argument("--prior", type=Path)
    p.add_argument("--overrides", type=Path)
    for name, text in (("build-jv", "draft journals (needs G3)"),
                       ("release-jv", "write the Tally import file (needs G4)"),
                       ("tieout", "check Tally balances after import"),
                       ("verify-audit", "verify the audit log chain")):
        p = sub.add_parser(name, help=text)
        p.add_argument("--run", type=Path, required=True)
    args = parser.parse_args(argv)
    handlers = {"login": cmd_login, "extract": cmd_extract, "submit": cmd_submit, "calculate": cmd_calculate,
                "build-jv": cmd_build_jv, "release-jv": cmd_release_jv, "tieout": cmd_tieout}
    try:
        if args.cmd == "demo":
            return cmd_demo(args)
        if args.cmd == "verify-audit":
            return cmd_verify_audit(args)
        return handlers[args.cmd](args, load_settings(args.config))
    except ChecksFailed as ex:
        print("STOPPED - checks failed:", file=sys.stderr)
        for r in ex.results:
            print(f"  [{'PASS' if r.passed else 'FAIL'}] {r.name}: {r.details}", file=sys.stderr)
        return 2
    except (RuntimeError, ValueError, KeyError, OSError) as ex:
        print(f"STOPPED: {ex}", file=sys.stderr)
        return 2
