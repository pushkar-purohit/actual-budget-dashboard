#!/usr/bin/env python3
# Copyright (C) 2026 Pushkar Purohit - AGPL-3.0
"""
Fix double minus signs ("--$17") in the Income v Expense table.

Expense amounts are stored as positive magnitudes and were displayed by
prepending "-". Once a category can have a NET INFLOW (a withdrawal larger
than that month's contributions), the stored value goes negative and the
prepended sign produced "--$17". Values are now negated into the formatter,
so an ordinary expense shows -$1,200 and a net inflow shows $17.

Idempotent, backs up first, refuses to write if anchors are missing.
Run:  python3 patch-expense-sign-fix.py /path/to/dashboard.html
"""
import sys, shutil, datetime, pathlib

MARK = "/* signed-expense-fmt */"
PAIRS = [("      const sign = isExpense ? '-' : '';", '      /* signed-expense-fmt */\n      // Expenses are stored as positive magnitudes, so they are negated for\n      // display and fmt() supplies the sign. Prepending \'-\' instead produced\n      // "--$17" whenever a category had a NET INFLOW (a withdrawal exceeding\n      // contributions), which is now possible for any transfer-backed category.\n      const sgn = isExpense ? (v => -v) : (v => v);'), ("        ${group.total.map((v,i)=>{totals[i]+=v; return `<td>${sign}${cellFmt(v,group.total)}</td>`;}).join('')}\n        <td>${sign}${fmt(groupTotal)}</td><td>${sign}${fmt(groupTotal/months.length)}</td></tr>`;", "        ${group.total.map((v,i)=>{totals[i]+=v; return `<td>${cellFmt(sgn(v),group.total.map(sgn))}</td>`;}).join('')}\n        <td>${fmt(sgn(groupTotal))}</td><td>${fmt(sgn(groupTotal/months.length))}</td></tr>`;"), ("${vals.map(v=>`<td>${sign}${cellFmt(v,vals)}</td>`).join('')}<td>${sign}${fmt(catTotal)}</td><td>${sign}${fmt(catTotal/months.length)}</td></tr>`;", "${vals.map(v=>`<td>${cellFmt(sgn(v),vals.map(sgn))}</td>`).join('')}<td>${fmt(sgn(catTotal))}</td><td>${fmt(sgn(catTotal/months.length))}</td></tr>`;"), ("${expResult.totals.map(v=>`<td>-${fmt(v)}</td>`).join('')}<td>-${fmt(expGrandTotal)}</td><td>-${fmt(expGrandTotal/months.length)}</td></tr>`;", "${expResult.totals.map(v=>`<td>${fmt(-v)}</td>`).join('')}<td>${fmt(-expGrandTotal)}</td><td>${fmt(-expGrandTotal/months.length)}</td></tr>`;")]


def main():
    if len(sys.argv) != 2:
        sys.exit("Usage: python3 patch-expense-sign-fix.py /path/to/dashboard.html")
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

    backup = path.with_name(path.name + ".bak-signfix-" + datetime.date.today().isoformat())
    shutil.copy(path, backup)
    out = html
    for old, new in PAIRS:
        out = out.replace(old, new, 1)

    problems = []
    if out.count(MARK) != 1:
        problems.append("marker missing or duplicated")
    if "${sign}" in out:
        problems.append("a hand-prepended sign remains")
    if problems:
        shutil.copy(backup, path)
        sys.exit("FAILED, restored backup: " + "; ".join(problems))
    path.write_text(out)
    print(f"OK: expense sign formatting fixed in {path}")
    print(f"Backup: {backup}")
    print("\nOrdinary expenses still show as -$1,200; a category with a net")
    print("inflow now shows as $17 instead of --$17.")


if __name__ == "__main__":
    main()
