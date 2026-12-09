"""Client for the approval service. The server - not this app - decides who may
approve what; this client only asks, and refuses to continue without approval."""
from __future__ import annotations

import os
from typing import Callable
from urllib.parse import urlparse

import requests

GATES = ("G1", "G2", "G3", "G4", "G5")


class ApprovalError(RuntimeError):
    pass


class ApprovalClient:
    def __init__(self, base_url: str, token_provider: Callable[[], str] | None, verify_tls: bool = True):
        if not base_url:
            raise ApprovalError("server.base_url is not configured in settings.toml")
        parsed = urlparse(base_url)
        local = parsed.hostname in ("127.0.0.1", "localhost")
        if parsed.scheme != "https" and not local:
            raise ApprovalError("The approval service must use HTTPS")
        self.base_url = base_url.rstrip("/")
        self.verify_tls = verify_tls
        self.token_provider = token_provider
        self.dev_user = os.environ.get("FOREX_DEV_USER") if local else None
        self.dev_roles = os.environ.get("FOREX_DEV_ROLES", "")

    def _headers(self) -> dict[str, str]:
        if self.dev_user:
            return {"X-Dev-User": self.dev_user, "X-Dev-Roles": self.dev_roles}
        if self.token_provider is None:
            raise ApprovalError("Not signed in. Run: forex-app login")
        return {"Authorization": f"Bearer {self.token_provider()}"}

    def _call(self, method: str, path: str, payload: dict | None = None) -> dict:
        try:
            resp = requests.request(method, f"{self.base_url}{path}", json=payload, headers=self._headers(),
                                    timeout=30, verify=self.verify_tls)
        except requests.RequestException as ex:
            raise ApprovalError(f"Cannot reach the approval service: {ex}") from None
        if resp.status_code >= 400:
            raise ApprovalError(f"Approval service said {resp.status_code}: {resp.text}")
        return resp.json()

    def create_run(self, client_id: str, company: str, fy: str, dataset_hash: str, rule_version: str) -> str:
        return self._call("POST", "/runs", {"client_id": client_id, "company": company, "fy": fy,
                                            "dataset_hash": dataset_hash, "rule_version": rule_version})["run_id"]

    def submit(self, run_id: str, gate: str, artifact_hash: str, summary: str) -> dict:
        return self._call("POST", f"/runs/{run_id}/gates/{gate}/submit",
                          {"artifact_hash": artifact_hash, "summary": summary})

    def status(self, run_id: str, gate: str) -> dict:
        return self._call("GET", f"/runs/{run_id}/gates/{gate}")

    def require_approved(self, run_id: str, gate: str, artifact_hash: str) -> dict:
        state = self.status(run_id, gate)
        if state.get("state") != "APPROVED":
            raise ApprovalError(f"{gate} is {state.get('state', 'NOT_SUBMITTED')} - cannot continue until approved")
        if state.get("artifact_hash") != artifact_hash:
            raise ApprovalError(f"{gate} was approved for different data - something changed after approval")
        return state
