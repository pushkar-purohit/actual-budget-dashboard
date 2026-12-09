#!/usr/bin/env python3
# Copyright (C) 2026 Pushkar Purohit - AGPL-3.0
"""
Lock down the dashboard's nginx server block (v1.4.0).

1. Password prompt (HTTP basic auth) over the whole dashboard server block:
   the page, /api/, /upload/ and /config/.
2. Read-only API: /api/ accepts only GET; /export is refused; the single POST
   the dashboard needs (run-query) is allowed through its own location.
   Everything else (POST/PATCH/PUT/DELETE) is refused with 403.

The API key already in your /api/ block is copied into the new run-query
block, so you never retype it, and it is never printed.

Idempotent, backs up first, refuses to write a file it cannot verify.
Run:  python3 patch-nginx-lockdown.py /path/to/default.conf [PORT] [HTPASSWD_PATH]
      PORT defaults to 3445.
      HTPASSWD_PATH is the path nginx sees (inside the container if nginx runs
      in Docker); defaults to /etc/nginx/conf.d/.htpasswd
"""
import re, sys, shutil, datetime, pathlib

MARK = "# --- lockdown v1.4.0 ---"


def find_server_block(text, port):
    m = re.search(r"listen\s+" + re.escape(port) + r"\b", text)
    if not m:
        return None
    start = text.rfind("server", 0, m.start())
    brace = text.find("{", start)
    depth = 0
    for j in range(brace, len(text)):
        if text[j] == "{":
            depth += 1
        elif text[j] == "}":
            depth -= 1
            if depth == 0:
                return start, brace, j
    return None


def main():
    if len(sys.argv) < 2:
        sys.exit("Usage: python3 patch-nginx-lockdown.py /path/to/default.conf [port] [htpasswd_path]")
    path = pathlib.Path(sys.argv[1])
    port = sys.argv[2] if len(sys.argv) > 2 else "3445"
    htpasswd = sys.argv[3] if len(sys.argv) > 3 else "/etc/nginx/conf.d/.htpasswd"
    if not path.exists():
        sys.exit(f"ERROR: {path} not found")

    text = path.read_text()
    if MARK in text:
        print("Already patched - nothing to do.")
        return

    found = find_server_block(text, port)
    if not found:
        sys.exit(f"ERROR: no server block listening on {port}")
    start, brace, end = found
    block = text[start:end + 1]

    api = re.search(r"location\s+/api/\s*\{(.*?)\n\s*\}", block, re.S)
    if not api:
        sys.exit("ERROR: no 'location /api/' block found in that server block")
    key = re.search(r'proxy_set_header\s+x-api-key\s+"([^"]+)"\s*;', api.group(1), re.I)
    if not key:
        sys.exit("ERROR: no x-api-key header line in the /api/ block")

    # 1. basic auth right after the opening brace of the server block
    auth = (f"\n    {MARK}\n"
            f"    # Password prompt for everything this server serves.\n"
            f"    auth_basic \"Finance dashboard\";\n"
            f"    auth_basic_user_file {htpasswd};\n")
    rel_brace = brace - start
    block = block[:rel_brace + 1] + auth + block[rel_brace + 1:]

    # 2. GET-only on the generic /api/ block
    block = re.sub(r"(location\s+/api/\s*\{)",
                   r"\1\n        limit_except GET { deny all; }   # read-only API",
                   block, count=1)

    # 3. export refused; run-query POST allowed (regex locations win over /api/)
    extra = ("# Full budget download is never served through the dashboard.\n"
             "    location ~ ^/api/v1/budgets/[^/]+/export { deny all; }\n"
             "    # The one POST the dashboard needs. run-query only reads.\n"
             "    location ~ ^/api/(v1/budgets/[^/]+/run-query)$ {\n"
             "        limit_except POST { deny all; }\n"
             "        proxy_pass http://127.0.0.1:5007/$1;\n"
             f"        proxy_set_header x-api-key \"{key.group(1)}\";\n"
             "        add_header Cache-Control \"no-store\";\n"
             "    }\n\n    ")
    block = re.sub(r"(location\s+/api/\s*\{)", lambda m: extra + m.group(1), block, count=1)

    new = text[:start] + block + text[end + 1:]
    if new.count("{") != new.count("}") or MARK not in new or "run-query" not in new:
        sys.exit("FAILED: verification after edit failed, nothing written")

    backup = path.with_name(path.name + ".bak-lockdown-" + datetime.date.today().isoformat())
    shutil.copy(path, backup)
    path.write_text(new)
    print(f"OK: lockdown added to the :{port} server block (API key copied, not shown)")
    print(f"Backup: {backup}")
    print("Now run 'nginx -t' and reload nginx. The htpasswd file must exist first.")


if __name__ == "__main__":
    main()
