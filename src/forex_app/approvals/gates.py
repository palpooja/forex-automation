"""Human approval gates G1-G5.

FinalGates  - one sign-off at the end: the rates, scope and working are recorded as the run goes, and a single
              question asks if the working is correct and the journals may be imported. No maker-checker.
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


class FinalGates:
    def __init__(self, run_dir: Path, user: str):
        self.path = Path(run_dir) / "approvals.json"
        self.audit = AuditLog(Path(run_dir) / "audit.jsonl")
        self.user = user
        self.records = json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else {}
        self.summaries: dict[str, str] = {}

    def approved(self, gate: str, artifact_hash: str) -> bool:
        rec = self.records.get(gate)
        return bool(rec and rec["state"] in ("APPROVED", "RECORDED") and rec["artifact_hash"] == artifact_hash)

    def _record(self, gate: str, artifact_hash: str, state: str) -> None:
        self.records[gate] = {"state": state, "approver": self.user, "artifact_hash": artifact_hash,
                              "at": datetime.now(timezone.utc).isoformat(), "identity": "final"}
        self.path.write_text(json.dumps(self.records, indent=2), encoding="utf-8")
        self.audit.append(self.user, f"{gate}_{state.lower()}", {"artifact_hash": artifact_hash})

    def request(self, gate: str, artifact_hash: str, summary: str, files=()) -> str:
        self.summaries[gate] = summary
        if self.approved(gate, artifact_hash):
            return self.user
        if gate != "G4":
            self._record(gate, artifact_hash, "RECORDED")
            return self.user
        self._final(gate, artifact_hash, "Is this working correct, and should the journals be imported into Tally?",
                    files)
        return self.user

    def confirm(self, gate: str, artifact_hash: str, summary: str, files=()) -> None:
        self.summaries[gate] = summary
        if not self.approved(gate, artifact_hash):
            self._final(gate, artifact_hash, "Is this working correct?", files)

    def _final(self, gate: str, artifact_hash: str, question: str, files) -> None:
        print("\n" + "=" * 78 + "\nFINAL REVIEW\n" + "=" * 78)
        for key, title in (("G2", "Ledgers"), ("G3", "Working"), ("G4", "Journals to import")):
            if key in self.summaries:
                print(f"\n{title}\n{'-' * len(title)}\n{self.summaries[key]}")
        print()
        for f in files:
            print(f"File: {f}")
        if files and hasattr(os, "startfile") and input("Open the Excel working now? (y/n): ").strip().lower() == "y":
            os.startfile(str(files[-1]))
        answer = ""
        while answer not in ("y", "n"):
            answer = input(f"\n{question} (y/n): ").strip().lower()
        self._record(gate, artifact_hash, "APPROVED" if answer == "y" else "REJECTED")
        if answer == "n":
            raise Rejected("Not approved")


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
