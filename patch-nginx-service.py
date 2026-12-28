#!/usr/bin/env python3
# Copyright (C) 2026 Pushkar Purohit - AGPL-3.0
"""
Pass /svc/ on the dashboard's nginx server block to the dashboard service
(127.0.0.1:5008), which handles statement uploads. Runs once, backs up first,
and changes nothing else. Any password on the server block covers /svc/ too.
Run:  python3 patch-nginx-service.py /path/to/default.conf [PORT]
"""
import datetime
import pathlib
import re
import shutil
import sys

MARK = "# --- dashboard service (statement uploads) ---"
BLOCK = f"""
    {MARK}
    location ^~ /svc/ {{
        proxy_pass http://127.0.0.1:5008/;
        proxy_read_timeout 600s;
        client_max_body_size 21m;
        add_header Cache-Control "no-store";
    }}
"""


def server_end(text, port):
    m = re.search(r"^\s*listen\s+(?:\S+:)?" + re.escape(port) + r"\b", text, re.M)
    if not m:
        return None
    depth, i = 0, text.find("{", text.rfind("server", 0, m.start()))
    while i < len(text):
        depth += {"{": 1, "}": -1}.get(text[i], 0)
        if depth == 0:
            return i
        i += 1
    return None


def main():
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    path, port = pathlib.Path(sys.argv[1]), sys.argv[2] if len(sys.argv) > 2 else "3445"
    text = path.read_text()
    if MARK in text:
        print("Already patched - nothing to do.")
        return
    end = server_end(text, port)
    if end is None:
        sys.exit(f"ERROR: no server block listening on {port}. Nothing written.")
    backup = path.with_name(path.name + ".bak-service-" + datetime.datetime.now().strftime("%Y-%m-%d-%H%M%S"))
    shutil.copy2(path, backup)
    path.write_text(text[:end] + BLOCK.lstrip("\n") + text[end:])
    print(f"OK: /svc/ added to the :{port} server block\nBackup: {backup}")


if __name__ == "__main__":
    main()
