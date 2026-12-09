from forex_app.audit.log import AuditLog


def test_chain_verifies_and_detects_tampering(tmp_path):
    path = tmp_path / "audit.jsonl"
    log = AuditLog(path)
    for i in range(3):
        log.append("user@firm", "step", {"i": i})
    assert log.verify()[0]
    lines = path.read_text(encoding="utf-8").splitlines()
    lines[1] = lines[1].replace('"i": 1', '"i": 9')
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    assert not log.verify()[0]
