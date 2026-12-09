"""Settings loader (TOML). See config/settings.example.toml."""
from __future__ import annotations

import os
import sys
import tomllib
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path


@dataclass(frozen=True)
class RuleSettings:
    rule_version: str
    base_currency: str
    zero_opening_policy: str
    materiality_ugx: Decimal
    fx_gain_loss_ledgers: frozenset[str]
    monetary_groups: frozenset[str]
    pl_groups: frozenset[str]
    non_monetary_groups: frozenset[str] = frozenset()
    auto_decisions: bool = False   # decide every ledger by rule, no per-ledger questions


@dataclass(frozen=True)
class Settings:
    tally_url: str
    tally_timeout: int
    allow_remote_tally: bool
    debit_is_negative: bool
    currency_symbols: dict[str, str]
    rules: RuleSettings
    realised_ledger: str
    unrealised_ledger: str
    voucher_type: str
    server_url: str
    verify_tls: bool
    tenant_id: str
    client_id: str
    api_scope: str
    tally_encoding: str = "utf-8"


def app_dir() -> Path:
    return Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(".")


def default_config_path() -> Path:
    appdata = os.environ.get("APPDATA")
    if appdata and (Path(appdata) / "ForexAutomation" / "settings.toml").exists():
        return Path(appdata) / "ForexAutomation" / "settings.toml"
    return app_dir() / "config" / "settings.toml"


def load_settings(path: Path | None = None) -> Settings:
    path = path or default_config_path()
    if not path.exists():
        raise ValueError(f"Settings file not found: {path} (copy config/settings.example.toml)")
    with open(path, "rb") as fh:
        raw = tomllib.load(fh)
    r = raw["rules"]
    policy = r.get("zero_opening_policy", "review")
    if policy not in ("review", "calculate"):
        raise ValueError("rules.zero_opening_policy must be 'review' or 'calculate'")
    rules = RuleSettings(
        rule_version=r["rule_version"],
        base_currency=r.get("base_currency", "UGX"),
        zero_opening_policy=policy,
        materiality_ugx=Decimal(str(r.get("materiality_ugx", 0))),
        fx_gain_loss_ledgers=frozenset(r.get("fx_gain_loss_ledgers", [])),
        monetary_groups=frozenset(r.get("monetary_groups", [])),
        pl_groups=frozenset(r.get("pl_groups", [])),
        non_monetary_groups=frozenset(r.get("non_monetary_groups", ["Fixed Assets", "Investments", "Stock-in-Hand"])),
        auto_decisions=bool(r.get("auto_decisions", True)),
    )
    t, j = raw["tally"], raw["journal"]
    s, a = raw.get("server", {}), raw.get("auth", {})
    encoding = t.get("request_encoding", "utf-8").lower()
    if encoding not in ("utf-8", "utf-16"):
        raise ValueError("tally.request_encoding must be 'utf-8' or 'utf-16'")
    return Settings(
        tally_url=t.get("url", "http://127.0.0.1:9000"),
        tally_timeout=int(t.get("timeout_seconds", 120)),
        allow_remote_tally=bool(t.get("allow_remote", False)),
        debit_is_negative=bool(t.get("debit_is_negative", True)),
        currency_symbols=dict(raw.get("currency_symbols", {})),
        rules=rules,
        realised_ledger=j["realised_ledger"],
        unrealised_ledger=j["unrealised_ledger"],
        voucher_type=j.get("voucher_type", "Journal"),
        server_url=s.get("base_url", ""),
        verify_tls=bool(s.get("verify_tls", True)),
        tenant_id=a.get("tenant_id", ""),
        client_id=a.get("client_id", ""),
        api_scope=a.get("api_scope", ""),
        tally_encoding=encoding,
    )


def demo_rules() -> RuleSettings:
    return RuleSettings(
        rule_version="2026.1-demo",
        base_currency="UGX",
        zero_opening_policy="review",
        materiality_ugx=Decimal("400000"),
        fx_gain_loss_ledgers=frozenset({"Realised Exchange Gain/Loss", "Unrealised Exchange Gain/Loss"}),
        monetary_groups=frozenset({"Sundry Debtors", "Sundry Creditors", "Bank Accounts"}),
        pl_groups=frozenset({"Sales Accounts", "Purchase Accounts"}),
    )
