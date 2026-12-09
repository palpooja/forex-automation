import sys
from pathlib import Path

import pytest

from forex_app import config
from forex_app.inputs import load_overrides, load_rates
from forex_app.wizard import _decide


def test_bad_rate_date_names_the_line(tmp_path):
    path = tmp_path / "rates.csv"
    path.write_text("currency,rate,rate_date,source\nUSD,3670,30/06/2026,URA\n", encoding="utf-8")
    with pytest.raises(ValueError, match="line 2.*YYYY-MM-DD"):
        load_rates(path)


def test_duplicate_override_stops(tmp_path):
    path = tmp_path / "overrides.csv"
    path.write_text("ledger,decision,currency,reason\nA,EXCLUDE,,x\nA,CALCULATE,USD,y\n", encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate"):
        load_overrides(path)


def test_frozen_exe_prefers_appdata_settings(tmp_path, monkeypatch):
    (tmp_path / "ForexAutomation").mkdir()
    (tmp_path / "ForexAutomation" / "settings.toml").write_text("", encoding="utf-8")
    monkeypatch.setenv("APPDATA", str(tmp_path))
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert config.default_config_path() == tmp_path / "ForexAutomation" / "settings.toml"
    monkeypatch.setenv("APPDATA", str(tmp_path / "none"))
    assert config.default_config_path() == Path(sys.executable).parent / "config" / "settings.toml"


def test_decide_reads_excel_saved_overrides_and_restricts_currency(tmp_path, monkeypatch):
    from forex_app.models import ScopeDecision, Status
    (tmp_path / "overrides.csv").write_text("﻿ledger,decision,currency,reason\nOld,EXCLUDE,,kept\n",
                                            encoding="utf-8")
    answers = iter(["C", "EUR", "usd", "multi-currency, USD dominant"])
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    run = {"inputs": {}}
    monkeypatch.setattr("forex_app.wizard._save_run", lambda *_: None)
    _decide(tmp_path, run, [ScopeDecision("New", Status.NEEDS_REVIEW, "More than one foreign currency")], {"USD"})
    text = (tmp_path / "overrides.csv").read_text(encoding="utf-8")
    assert "Old,EXCLUDE,,kept" in text and "New,CALCULATE,USD,\"multi-currency, USD dominant\"" in text
