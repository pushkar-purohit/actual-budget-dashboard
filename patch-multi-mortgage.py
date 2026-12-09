#!/usr/bin/env python3
# Copyright (C) 2026 Pushkar Purohit - AGPL-3.0
"""
Support MULTIPLE mortgage and home-value accounts.

Only the first account assigned the Mortgage role was used, so switching
lenders -- where the paid-off mortgage sits alongside the new one -- dropped
one of them entirely. Net worth then jumped by the size of the missing
mortgage. Balances and history are now summed across every account holding
the role, each contributing only from the dates of its own transactions.

Idempotent, backs up first, refuses to write if anchors are missing.
Run:  python3 patch-multi-mortgage.py /path/to/dashboard.html
"""
import sys, shutil, datetime, pathlib

MARK = "/* multi-mortgage */"
PAIRS = [('function acctSelected(name){ return !selectedAccountIds || selectedAccountIds.includes(acctNameToId[name]); }\nconst tierSel = arr => (arr||[]).filter(acctSelected);', "function acctSelected(name){ return !selectedAccountIds || selectedAccountIds.includes(acctNameToId[name]); }\nconst tierSel = arr => (arr||[]).filter(acctSelected);\n/* multi-mortgage */\n// Home value and mortgage can each span SEVERAL accounts. Switching lenders\n// leaves the old mortgage (paid off) alongside the new one, and both must be\n// counted or the closed account's debt silently vanishes from history.\n// Falls back to the single-value CONFIG fields when the tier panel hasn't set\n// the arrays yet.\nconst homeAccts     = ()=> (C.HOME_ACCOUNTS     && C.HOME_ACCOUNTS.length)     ? C.HOME_ACCOUNTS     : (C.HOME_ACCOUNT     ? [C.HOME_ACCOUNT]     : []);\nconst mortgageAccts = ()=> (C.MORTGAGE_ACCOUNTS && C.MORTGAGE_ACCOUNTS.length) ? C.MORTGAGE_ACCOUNTS : (C.MORTGAGE_ACCOUNT ? [C.MORTGAGE_ACCOUNT] : []);"), ('  const home  =acctSelected(C.HOME_ACCOUNT)?(bal[C.HOME_ACCOUNT]||0):0;\n  const mtg   =acctSelected(C.MORTGAGE_ACCOUNT)?(bal[C.MORTGAGE_ACCOUNT]||0):0;', '  const home  =tierSel(homeAccts()).reduce((s,n)=>s+(bal[n]||0),0);\n  const mtg   =tierSel(mortgageAccts()).reduce((s,n)=>s+(bal[n]||0),0);'), ('  const homeValue = acctSelected(C.HOME_ACCOUNT)?(bal[C.HOME_ACCOUNT]||0):0;\n  const mortgageId = acctSelected(C.MORTGAGE_ACCOUNT)?nameToId[C.MORTGAGE_ACCOUNT]:null; // resolved from live account list', '  const homeNames     = tierSel(homeAccts());\n  const mortgageNames = tierSel(mortgageAccts());\n  const homeValue = homeNames.reduce((s,n)=>s+(bal[n]||0),0);'), ('  const homeId = acctSelected(C.HOME_ACCOUNT)?nameToId[C.HOME_ACCOUNT]:null;\n  const homeTxns = homeId ? allTxns.filter(t=>t.account===homeId && !t.is_parent)\n    .sort((a,b)=>a.date.localeCompare(b.date)) : [];\n  const homeOffset = homeValue - homeTxns.reduce((sum,t)=>sum+t.amount/100, 0);\n  const homeSeries = {};\n  { let running=0, ti=0;\n    for(const m of months){\n      while(ti<homeTxns.length && homeTxns[ti].date<=m.end){\n        running+=homeTxns[ti].amount/100;\n        ti++;\n      }\n      homeSeries[m.end]=running+homeOffset;\n    }\n  }', "  const homeSeries = {};\n  for(const m of months) homeSeries[m.end]=0;\n  for(const name of homeNames){\n    const id = nameToId[name];\n    if(!id){ console.warn('No account id for home account', name); continue; }\n    const txns = allTxns.filter(t=>t.account===id && !t.is_parent)\n      .sort((a,b)=>a.date.localeCompare(b.date));\n    const offset = (bal[name]||0) - txns.reduce((sum,t)=>sum+t.amount/100, 0);\n    let running=0, ti=0;\n    for(const m of months){\n      while(ti<txns.length && txns[ti].date<=m.end){ running+=txns[ti].amount/100; ti++; }\n      homeSeries[m.end]+=running+offset;\n    }\n  }"), ('  const mortgageTxns = allTxns.filter(t=>t.account===mortgageId && !t.is_parent)\n    .sort((a,b)=>a.date.localeCompare(b.date));\n  const mortgageSeries = {};\n  { let running=0, ti=0;\n    for(const m of months){\n      while(ti<mortgageTxns.length && mortgageTxns[ti].date<=m.end){\n        running+=mortgageTxns[ti].amount/100;\n        ti++;\n      }\n      mortgageSeries[m.end]=running;\n    }\n  }', "  // Summed across every mortgage account. Each contributes only from the dates\n  // its own transactions occur, so a lender switch shows the old mortgage\n  // running down to zero and the new one appearing, with no gap or double count.\n  const mortgageSeries = {};\n  for(const m of months) mortgageSeries[m.end]=0;\n  for(const name of mortgageNames){\n    const id = nameToId[name];\n    if(!id){ console.warn('No account id for mortgage account', name); continue; }\n    const txns = allTxns.filter(t=>t.account===id && !t.is_parent)\n      .sort((a,b)=>a.date.localeCompare(b.date));\n    let running=0, ti=0;\n    for(const m of months){\n      while(ti<txns.length && txns[ti].date<=m.end){ running+=txns[ti].amount/100; ti++; }\n      mortgageSeries[m.end]+=running;\n    }\n  }"), ("  C.HOME_ACCOUNT=names('home',true)[0]||'';    C.MORTGAGE_ACCOUNT=names('mortgage',true)[0]||'';", "  C.HOME_ACCOUNTS=names('home',true); C.MORTGAGE_ACCOUNTS=names('mortgage',true);\n  C.HOME_ACCOUNT=C.HOME_ACCOUNTS[0]||'';    C.MORTGAGE_ACCOUNT=C.MORTGAGE_ACCOUNTS[0]||'';")]


def main():
    if len(sys.argv) != 2:
        sys.exit("Usage: python3 patch-multi-mortgage.py /path/to/dashboard.html")
    path = pathlib.Path(sys.argv[1])
    if not path.exists():
        sys.exit(f"ERROR: {path} not found")
    html = path.read_text()
    if MARK in html:
        print("Already patched - nothing to do.")
        return
    missing = [i for i, (old, _) in enumerate(PAIRS, 1) if old not in html]
    if missing:
        sys.exit(f"ERROR: anchor(s) {missing} not found - unexpected dashboard version.")

    backup = path.with_name(path.name + ".bak-multimtg-" + datetime.date.today().isoformat())
    shutil.copy(path, backup)
    out = html
    for old, new in PAIRS:
        out = out.replace(old, new, 1)

    problems = []
    if out.count(MARK) != 1:
        problems.append("marker missing or duplicated")
    if "mortgageId" in out:
        problems.append("single-mortgage reference still present")
    if problems:
        shutil.copy(backup, path)
        sys.exit("FAILED, restored backup: " + "; ".join(problems))
    path.write_text(out)
    print(f"OK: multi-account mortgage/home support added to {path}")
    print(f"Backup: {backup}")
    print("\nAssign EVERY mortgage account the Mortgage role in the Tiers panel,")
    print("including closed ones, so history stays continuous across a switch.")


if __name__ == "__main__":
    main()
