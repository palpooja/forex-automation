from datetime import date

from forex_app.checks import closing_balance_check, forex_ledgers, voucher_balance_check
from forex_app.config import load_settings
from forex_app.tally.extract import extract_company, make_tally

COMPANY = "Exact Company Name As In Tally"
FROM, TO = date(2025, 7, 1), date(2026, 6, 30)

client, parser = make_tally(load_settings())
ledgers, vouchers = extract_company(client, parser, COMPANY, FROM, TO)
fx = forex_ledgers(ledgers)
print(f"{len(ledgers)} ledgers, {len(vouchers)} vouchers, {len(fx)} forex ledgers\n")
for check in (voucher_balance_check(vouchers), closing_balance_check(ledgers, fx)):
    print("PASS" if check.passed else "FAIL", "|", check.name, "|", check.details)
print()
for name in fx[:15]:
    lg = ledgers[name]
    print(f"{name[:34]:<35}{lg.group[:20]:<21}open {lg.opening_ugx:>16,.2f} {lg.opening_fc or '':>12} "
          f"{lg.opening_currency or '':<4} close {lg.tally_closing_ugx or 0:>16,.2f} FC {lg.tally_closing_fc or ''}")