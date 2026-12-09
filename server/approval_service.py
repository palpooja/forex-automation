"""Approval service for the forex workflow (gates G1-G5).

Enforced here, not in the desktop app:
  * authentication (Entra ID JWT) and roles (app roles in the token)
  * client assignment - users only reach clients they are assigned to
  * gate order - a gate moves only after the previous one is approved
  * maker-checker - an approver is never the submitter; the G4 approver is never the preparer
  * artifact binding - an approval covers one exact hash of data

Dev:  set FOREX_DEV_AUTH=1, then
      uvicorn approval_service:app --app-dir server --host 127.0.0.1 --port 8080
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone

import jwt
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from pydantic import BaseModel, Field

TENANT_ID = os.environ.get("FOREX_TENANT_ID", "")
AUDIENCE = os.environ.get("FOREX_API_AUDIENCE", "")
DEV_AUTH = os.environ.get("FOREX_DEV_AUTH") == "1"
DB_PATH = os.environ.get("FOREX_DB", "approvals.db")

GATES = ["G1", "G2", "G3", "G4", "G5"]
APPROVER_ROLES = {"G1": {"RateChecker", "Reviewer"}, "G2": {"Reviewer"}, "G3": {"Reviewer"},
                  "G4": {"Partner"}, "G5": {"Reviewer"}}
HASH_PATTERN = "^[0-9a-f]{64}$"

SCHEMA = """
CREATE TABLE IF NOT EXISTS assignments (user TEXT NOT NULL, client_id TEXT NOT NULL, PRIMARY KEY (user, client_id));
CREATE TABLE IF NOT EXISTS runs (id TEXT PRIMARY KEY, client_id TEXT, company TEXT, fy TEXT, dataset_hash TEXT,
    rule_version TEXT, preparer TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS gates (run_id TEXT, gate TEXT, state TEXT, artifact_hash TEXT, summary TEXT,
    submitted_by TEXT, submitted_at TEXT, decided_by TEXT, decided_at TEXT, comment TEXT,
    PRIMARY KEY (run_id, gate));
CREATE TABLE IF NOT EXISTS audit (seq INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, user TEXT, action TEXT,
    details TEXT, prev_hash TEXT, hash TEXT);
"""

app = FastAPI(title="Forex approval service", version="0.1.0")
_lock = threading.Lock()
_jwks = jwt.PyJWKClient(f"https://login.microsoftonline.com/{TENANT_ID}/discovery/v2.0/keys") if TENANT_ID else None
if DEV_AUTH:
    print("WARNING: FOREX_DEV_AUTH=1 - development authentication, local requests only. Never deploy this.")


@contextmanager
def _db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        with conn:
            yield conn
    finally:
        conn.close()


with _db() as _c:
    _c.executescript(SCHEMA)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _audit(conn, user: str, action: str, details: dict) -> None:
    row = conn.execute("SELECT hash FROM audit ORDER BY seq DESC LIMIT 1").fetchone()
    prev = row["hash"] if row else "0" * 64
    ts = _now()
    body = json.dumps({"ts": ts, "user": user, "action": action, "details": details, "prev": prev}, sort_keys=True)
    conn.execute("INSERT INTO audit (ts, user, action, details, prev_hash, hash) VALUES (?,?,?,?,?,?)",
                 (ts, user, action, json.dumps(details, sort_keys=True), prev,
                  hashlib.sha256(body.encode()).hexdigest()))


class User(BaseModel):
    name: str
    roles: set[str] = Field(default_factory=set)


def current_user(request: Request, authorization: str = Header(default=""),
                 x_dev_user: str = Header(default=""), x_dev_roles: str = Header(default="")) -> User:
    if DEV_AUTH:
        if request.client is None or request.client.host not in ("127.0.0.1", "::1"):
            raise HTTPException(403, "Dev auth only accepts local requests")
        if not x_dev_user:
            raise HTTPException(401, "Dev auth: X-Dev-User header required")
        return User(name=x_dev_user.lower(), roles={r.strip() for r in x_dev_roles.split(",") if r.strip()})
    if _jwks is None or not AUDIENCE:
        raise HTTPException(500, "Server auth not configured (FOREX_TENANT_ID / FOREX_API_AUDIENCE)")
    if not authorization.startswith("Bearer "):
        raise HTTPException(401, "Bearer token required")
    token = authorization.removeprefix("Bearer ")
    try:
        key = _jwks.get_signing_key_from_jwt(token).key
        claims = jwt.decode(token, key, algorithms=["RS256"], audience=AUDIENCE,
                            issuer=f"https://login.microsoftonline.com/{TENANT_ID}/v2.0")
    except jwt.PyJWTError as ex:
        raise HTTPException(401, f"Invalid token: {ex}") from None
    name = (claims.get("preferred_username") or claims.get("oid") or "").lower()
    return User(name=name, roles=set(claims.get("roles", [])))


def _require_role(user: User, roles: set[str]) -> None:
    if not user.roles & roles:
        raise HTTPException(403, f"Requires one of the roles: {sorted(roles)}")


def _require_assignment(conn, user: User, client_id: str) -> None:
    if not conn.execute("SELECT 1 FROM assignments WHERE user=? AND client_id=?",
                        (user.name, client_id)).fetchone():
        raise HTTPException(403, "You are not assigned to this client")


def _run(conn, run_id: str):
    row = conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "Run not found")
    return row


def _gate(conn, run_id: str, gate: str):
    if gate not in GATES:
        raise HTTPException(404, "Unknown gate")
    return conn.execute("SELECT * FROM gates WHERE run_id=? AND gate=?", (run_id, gate)).fetchone()


class RunIn(BaseModel):
    client_id: str
    company: str
    fy: str
    dataset_hash: str = Field(pattern=HASH_PATTERN)
    rule_version: str


class SubmitIn(BaseModel):
    artifact_hash: str = Field(pattern=HASH_PATTERN)
    summary: str = ""


class DecisionIn(BaseModel):
    decision: str = Field(pattern="^(approve|reject)$")
    artifact_hash: str = Field(pattern=HASH_PATTERN)
    comment: str = ""


class AssignmentIn(BaseModel):
    user: str
    client_id: str


@app.post("/admin/assignments")
def add_assignment(body: AssignmentIn, user: User = Depends(current_user)):
    _require_role(user, {"Admin"})
    with _lock, _db() as conn:
        conn.execute("INSERT OR IGNORE INTO assignments VALUES (?, ?)", (body.user.lower(), body.client_id))
        _audit(conn, user.name, "assign", body.model_dump())
    return {"ok": True}


@app.post("/runs")
def create_run(body: RunIn, user: User = Depends(current_user)):
    _require_role(user, {"Preparer"})
    with _lock, _db() as conn:
        _require_assignment(conn, user, body.client_id)
        run_id = str(uuid.uuid4())
        conn.execute("INSERT INTO runs VALUES (?,?,?,?,?,?,?,?)",
                     (run_id, body.client_id, body.company, body.fy, body.dataset_hash, body.rule_version,
                      user.name, _now()))
        _audit(conn, user.name, "create_run", {"run_id": run_id, **body.model_dump()})
    return {"run_id": run_id}


@app.post("/runs/{run_id}/gates/{gate}/submit")
def submit(run_id: str, gate: str, body: SubmitIn, user: User = Depends(current_user)):
    _require_role(user, {"Preparer"})
    with _lock, _db() as conn:
        run = _run(conn, run_id)
        _require_assignment(conn, user, run["client_id"])
        if user.name != run["preparer"]:
            raise HTTPException(403, "Only the run's preparer can submit")
        current = _gate(conn, run_id, gate)
        index = GATES.index(gate)
        if index > 0:
            prev = _gate(conn, run_id, GATES[index - 1])
            if prev is None or prev["state"] != "APPROVED":
                raise HTTPException(409, f"{GATES[index - 1]} must be approved first")
        if current is not None and current["state"] == "APPROVED":
            raise HTTPException(409, f"{gate} is already approved - start a new run to change it")
        conn.execute("INSERT OR REPLACE INTO gates (run_id, gate, state, artifact_hash, summary, submitted_by, "
                     "submitted_at) VALUES (?,?,?,?,?,?,?)",
                     (run_id, gate, "PENDING", body.artifact_hash, body.summary, user.name, _now()))
        _audit(conn, user.name, "submit", {"run_id": run_id, "gate": gate, "artifact_hash": body.artifact_hash})
    return {"state": "PENDING"}


@app.post("/runs/{run_id}/gates/{gate}/decision")
def decide(run_id: str, gate: str, body: DecisionIn, user: User = Depends(current_user)):
    if gate not in APPROVER_ROLES:
        raise HTTPException(404, "Unknown gate")
    _require_role(user, APPROVER_ROLES[gate])
    with _lock, _db() as conn:
        run = _run(conn, run_id)
        _require_assignment(conn, user, run["client_id"])
        g = _gate(conn, run_id, gate)
        if g is None or g["state"] != "PENDING":
            raise HTTPException(409, f"{gate} is not awaiting a decision")
        if user.name == g["submitted_by"]:
            raise HTTPException(403, "Maker-checker: you cannot decide your own submission")
        if gate == "G4" and user.name == run["preparer"]:
            raise HTTPException(403, "The preparer cannot approve posting")
        if body.artifact_hash != g["artifact_hash"]:
            raise HTTPException(409, "You reviewed different data from what was submitted")
        if body.decision == "reject" and not body.comment.strip():
            raise HTTPException(422, "A rejection needs a comment")
        state = "APPROVED" if body.decision == "approve" else "REJECTED"
        conn.execute("UPDATE gates SET state=?, decided_by=?, decided_at=?, comment=? WHERE run_id=? AND gate=?",
                     (state, user.name, _now(), body.comment, run_id, gate))
        _audit(conn, user.name, "decision", {"run_id": run_id, "gate": gate, "state": state,
                                             "comment": body.comment})
    return {"state": state}


@app.get("/runs/{run_id}/gates/{gate}")
def gate_status(run_id: str, gate: str, user: User = Depends(current_user)):
    with _db() as conn:
        run = _run(conn, run_id)
        _require_assignment(conn, user, run["client_id"])
        g = _gate(conn, run_id, gate)
        return {"state": "NOT_SUBMITTED"} if g is None else dict(g)


@app.get("/runs/{run_id}/audit")
def run_audit(run_id: str, user: User = Depends(current_user)):
    with _db() as conn:
        run = _run(conn, run_id)
        _require_assignment(conn, user, run["client_id"])
        rows = conn.execute("SELECT ts, user, action, details, hash FROM audit WHERE details LIKE ? ORDER BY seq",
                            (f'%"{run_id}"%',)).fetchall()
        return [dict(r) for r in rows]
