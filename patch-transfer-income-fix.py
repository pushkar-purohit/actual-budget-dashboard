#!/usr/bin/env python3
# Copyright (C) 2026 Pushkar Purohit - AGPL-3.0
"""
Fix: money returning from an off-budget account (TFSA withdrawal, HELOC draw)
was counted as INCOME, because transfers were classified by amount sign rather
than by category.

Transfers are never income. An inbound transfer now nets against its own
category's expenses -- the same way YNAB treats an inflow to a category -- so
contributions minus withdrawals give a truthful savings figure.

Idempotent, backs up first, refuses to write if anchors are missing.
Run:  python3 patch-transfer-income-fix.py /path/to/dashboard.html
"""
import sys, shutil, datetime, pathlib

MARK = "/* transfer-income-fix */"

OLD_ISINCOME = """function isIncome(t){
  if(t.transfer_id) return t.amount > 0;
  return incomeCatSet().has(t.category);
}"""

NEW_ISINCOME = """function isIncome(t){
  /* transfer-income-fix */
  // Transfers are never income. Money coming back from an off-budget account
  // (a TFSA withdrawal, a HELOC draw) is not earnings -- classifying it by
  // amount sign inflated income by the size of every inbound transfer.
  // Inbound transfers keep a negative expense amount, so they net against the
  // category they were originally contributed under.
  if(t.transfer_id) return false;
  return incomeCatSet().has(t.category);
}"""

# The income branch of the income/expense table no longer receives transfers,
# so its transfer-specific labelling is dead code. Left in place harmlessly,
# but the expense branch needs a label for inbound transfers that have no
# category, so they are not silently grouped as outgoing ones.
OLD_LABEL = """    } else if(t.transfer_id){
      const paired=txnById[t.transfer_id];
      label = paired ? `\u2197 ${offBudgetAccountName(paired.account)}` : '\u2197 Transfer (off-budget)';
    } else {"""

NEW_LABEL = """    } else if(t.transfer_id){
      const paired=txnById[t.transfer_id];
      const dir = t.amount > 0 ? '\u2199' : '\u2197';   // inbound vs outbound
      label = paired ? `${dir} ${offBudgetAccountName(paired.account)}` : `${dir} Transfer (off-budget)`;
    } else {"""


def main():
    if len(sys.argv) != 2:
        sys.exit("Usage: python3 patch-transfer-income-fix.py /path/to/dashboard.html")
    path = pathlib.Path(sys.argv[1])
    if not path.exists():
        sys.exit(f"ERROR: {path} not found")

    html = path.read_text()
    if MARK in html:
        print("Already patched - nothing to do.")
        return
    if OLD_ISINCOME not in html:
        sys.exit("ERROR: isIncome() not found in the expected form - aborting.")

    backup = path.with_name(path.name + ".bak-txfix-" + datetime.date.today().isoformat())
    shutil.copy(path, backup)

    out = html.replace(OLD_ISINCOME, NEW_ISINCOME, 1)
    labelled = OLD_LABEL in out
    if labelled:
        out = out.replace(OLD_LABEL, NEW_LABEL, 1)

    problems = []
    if out.count(MARK) != 1:
        problems.append("marker missing or duplicated")
    if "if(t.transfer_id) return t.amount > 0;" in out:
        problems.append("old sign-based classification still present")
    if problems:
        shutil.copy(backup, path)
        sys.exit("FAILED, restored backup: " + "; ".join(problems))

    path.write_text(out)
    print(f"OK: transfer income classification fixed in {path}")
    if not labelled:
        print("NOTE: transfer label block not found; direction arrows not updated "
              "(cosmetic only, the classification fix is applied).")
    print(f"Backup: {backup}")
    print("\nExpect reported income to DROP by the total of inbound transfers,")
    print("and the matching category's expenses to drop by the same amount.")


if __name__ == "__main__":
    main()
