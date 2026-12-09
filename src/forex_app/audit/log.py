"""Append-only, hash-chained audit log. Each record stores the hash of the one
before it, so editing or deleting any line breaks verification. The approval
service keeps the authoritative copy; this local log supports offline review."""
from __future__ import annotations

import getpass
import json
from datetime import datetime, timezone
from pathlib import Path

from forex_app.security.integrity import canonical_hash

GENESIS = "0" * 64


class AuditLog:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def _records(self) -> list[dict]:
        if not self.path.exists():
            return []
        with open(self.path, encoding="utf-8") as fh:
            return [json.loads(line) for line in fh if line.strip()]

    def append(self, user: str, action: str, details: dict) -> dict:
        records = self._records()
        record = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "user": user,
            "machine_user": getpass.getuser(),
            "action": action,
            "details": details,
            "prev_hash": records[-1]["hash"] if records else GENESIS,
        }
        record["hash"] = canonical_hash(record)
        with open(self.path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, sort_keys=True) + "\n")
        return record

    def verify(self) -> tuple[bool, str]:
        prev = GENESIS
        for number, record in enumerate(self._records(), start=1):
            stored = record.pop("hash", None)
            if record.get("prev_hash") != prev or canonical_hash(record) != stored:
                return False, f"Audit log broken at record {number}"
            prev = stored
        return True, "Audit log intact"
