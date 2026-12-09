#!/usr/bin/env python3
# Copyright (C) 2026 Pushkar Purohit - AGPL-3.0
"""
Allow "history only" on mortgage and home-value accounts.

The checkbox was rendered only for the liquidity tiers and retirement, so a
closed mortgage could not be marked history-only. With multi-account mortgage
support that matters: every mortgage account was being summed into TODAY's
net worth, including one that has been paid off and closed.

Current-balance views now use accounts that are not flagged history-only;
net-worth history uses all of them, so the paid-off mortgage still appears in
the months when it was real.

Idempotent, backs up first, refuses to write if anchors are missing.
Run:  python3 patch-mortgage-history-only.py /path/to/dashboard.html
"""
import sys, shutil, datetime, pathlib

MARK = "/* mortgage-history-only */"

PAIRS = [
    # 1. Render the checkbox for mortgage/home rows as well
    ("    const canHist=['t1','t2','t3','ret'].includes(v.role);",
     "    /* mortgage-history-only */\n"
     "    const canHist=['t1','t2','t3','ret','mortgage','home'].includes(v.role);"),

    # 2. Split current vs history account lists (mirrors the liquidity tiers)
    ("  C.HOME_ACCOUNTS=names('home',true); C.MORTGAGE_ACCOUNTS=names('mortgage',true);\n"
     "  C.HOME_ACCOUNT=C.HOME_ACCOUNTS[0]||'';    C.MORTGAGE_ACCOUNT=C.MORTGAGE_ACCOUNTS[0]||'';",
     "  // Current-balance views exclude history-only accounts (a closed mortgage must\n"
     "  // not keep contributing to today's net worth); history views include them.\n"
     "  C.HOME_ACCOUNTS=names('home',false);          C.MORTGAGE_ACCOUNTS=names('mortgage',false);\n"
     "  C.HOME_ACCOUNTS_HISTORY=names('home',true);   C.MORTGAGE_ACCOUNTS_HISTORY=names('mortgage',true);\n"
     "  C.HOME_ACCOUNT=C.HOME_ACCOUNTS[0]||'';        C.MORTGAGE_ACCOUNT=C.MORTGAGE_ACCOUNTS[0]||'';"),

    # 3. History series use the history-inclusive lists
    ("  const homeNames     = tierSel(homeAccts());\n"
     "  const mortgageNames = tierSel(mortgageAccts());",
     "  const homeNames     = tierSel((C.HOME_ACCOUNTS_HISTORY     && C.HOME_ACCOUNTS_HISTORY.length)     ? C.HOME_ACCOUNTS_HISTORY     : homeAccts());\n"
     "  const mortgageNames = tierSel((C.MORTGAGE_ACCOUNTS_HISTORY && C.MORTGAGE_ACCOUNTS_HISTORY.length) ? C.MORTGAGE_ACCOUNTS_HISTORY : mortgageAccts());"),
]


def main():
    if len(sys.argv) != 2:
        sys.exit("Usage: python3 patch-mortgage-history-only.py /path/to/dashboard.html")
    path = pathlib.Path(sys.argv[1])
    if not path.exists():
        sys.exit(f"ERROR: {path} not found")

    html = path.read_text()
    if MARK in html:
        print("Already patched - nothing to do.")
        return
    if "/* multi-mortgage */" not in html:
        sys.exit("ERROR: apply patch-multi-mortgage.py first - this builds on it.")
    missing = [i for i, (old, _) in enumerate(PAIRS, 1) if old not in html]
    if missing:
        sys.exit(f"ERROR: anchor(s) {missing} not found - unexpected dashboard version.")

    backup = path.with_name(path.name + ".bak-mtghist-" + datetime.date.today().isoformat())
    shutil.copy(path, backup)
    out = html
    for old, new in PAIRS:
        out = out.replace(old, new, 1)

    problems = []
    if out.count(MARK) != 1:
        problems.append("marker missing or duplicated")
    if "C.MORTGAGE_ACCOUNTS_HISTORY" not in out:
        problems.append("history list not created")
    if problems:
        shutil.copy(backup, path)
        sys.exit("FAILED, restored backup: " + "; ".join(problems))

    path.write_text(out)
    print(f"OK: history-only enabled for mortgage/home accounts in {path}")
    print(f"Backup: {backup}")
    print("\nIn the Tiers panel, set the closed mortgage to Mortgage + 'history only'.")
    print("It will stay in net-worth history but drop out of current balances.")


if __name__ == "__main__":
    main()
