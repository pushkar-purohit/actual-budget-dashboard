#!/usr/bin/env python3
# Copyright (C) 2026 Pushkar Purohit - AGPL-3.0
"""
Install dashboard 2.0 over an existing dashboard.html, keeping your settings.

2.0 is a new page, not a patch, so the only thing carried over is your CONFIG
block (const C = {...}: hostname, budget id, account names). It is copied
exactly as it is. The current file is backed up next to itself first, and
nothing is written unless every check passes.

Run:  python3 upgrade-to-2.0.py NEW_dashboard.html CURRENT_dashboard.html
      add --check to test without writing anything
"""
import datetime
import os
import pathlib
import re
import shutil
import sys
import tempfile

START = "const C = {"
# TIER_LABELS and INFLATION are not listed: older settings lack them and the page has defaults
REQUIRED = ["API", "KEY", "BID", "START", "OB_ACCOUNTS", "ACCT_GROUPS",
            "OFF_BUDGET_NAMES", "INCOME_CATEGORY_IDS"]


def config_span(text, label):
    """Start and end of the CONFIG object, skipping braces in strings and comments."""
    found = [m.start() for m in re.finditer("^" + re.escape(START), text, re.M)]  # not mentions in comments
    if len(found) != 1:
        sys.exit(f"ERROR: expected one '{START}' line in the {label} file, found {len(found)}")
    start = found[0]
    i, depth, quote = start + len(START) - 1, 0, None
    while i < len(text):
        ch = text[i]
        if quote:
            if ch == "\\":
                i += 1
            elif ch == quote:
                quote = None
        elif ch in "'\"`":
            quote = ch
        elif text.startswith("//", i):
            i = text.index("\n", i)
        elif text.startswith("/*", i):
            i = text.index("*/", i) + 1
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return start, i + 1
        i += 1
    sys.exit(f"ERROR: the CONFIG block in the {label} file never ends")


def main():
    args = [a for a in sys.argv[1:] if a != "--check"]
    check = "--check" in sys.argv
    if len(args) != 2:
        sys.exit(__doc__)
    new_path, cur_path = map(pathlib.Path, args)
    new, cur = (p.read_text(encoding="utf-8") for p in (new_path, cur_path))

    if "const APP_VERSION='2." not in new:
        sys.exit("ERROR: the first file is not dashboard 2.x. Order is: NEW file, then CURRENT file.")
    ns, ne = config_span(new, "new")
    cs, ce = config_span(cur, "current")
    config = cur[cs:ce]

    missing = [k for k in REQUIRED if k not in config]
    if missing:
        sys.exit("ERROR: your current CONFIG has no " + ", ".join(missing))
    if "YOUR-BUDGET-SYNC-ID-HERE" in config:
        sys.exit("ERROR: the current file still has the example settings, not yours. Nothing written.")

    result = new[:ns] + config + new[ne:]
    s, e = config_span(result, "result")
    if result[s:e] != config or result[:s] != new[:ns] or result[e:] != new[ne:]:
        sys.exit("FAILED: verification after merging failed, nothing written")

    print(f"Settings found: {len(config.splitlines())} lines, carried over unchanged")
    if check:
        print("Check passed. Nothing was written.")
        return

    stamp = datetime.datetime.now().strftime("%Y-%m-%d-%H%M%S")
    backup = cur_path.with_name(cur_path.name + ".bak-pre-2.0-" + stamp)
    shutil.copy2(cur_path, backup)
    st = cur_path.stat()
    fd, tmp = tempfile.mkstemp(dir=cur_path.parent, prefix=".dashboard-")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(result)
    os.chmod(tmp, st.st_mode & 0o777)
    if hasattr(os, "chown"):
        os.chown(tmp, st.st_uid, st.st_gid)
    os.replace(tmp, cur_path)
    print(f"OK: 2.0 installed at {cur_path}")
    print(f"Backup: {backup}")


if __name__ == "__main__":
    main()
