#!/usr/bin/env python3
# Copyright (C) 2026 Pushkar Purohit - AGPL-3.0
"""
Insert the QFX upload (WebDAV PUT) location into the dashboard's nginx server
block. Idempotent, backs up first, and refuses to write a file it cannot
verify. Run:  python3 patch-nginx-upload.py /path/to/default.conf [PORT]
"""
import sys, shutil, datetime, pathlib

MARK = "# --- qfx upload (dashboard Import button) ---"

BLOCK = '''
    %s
    # Accepts PUT of .qfx/.ofx only, into <webroot>/upload/.
    # limit_except denies GET, so uploaded statements can never be downloaded
    # back over HTTP. Files are collected into the importer inbox by cron.
    location ~* "^/upload/[A-Za-z0-9._ ()@-]{1,100}\\.(qfx|ofx)$" {
        limit_except PUT { deny all; }
        dav_methods PUT;
        dav_access user:rw group:rw all:r;
        create_full_put_path off;
        client_max_body_size 20m;
        # Temp files must share a filesystem with the destination, or the
        # final rename fails with a cross-device link error.
        client_body_temp_path /var/www/finance-dashboard/upload/.tmp;
        root /var/www/finance-dashboard;
        add_header Cache-Control "no-store";
    }
    location /upload/ { deny all; }
''' % MARK


def find_server_block(text: str, port: str):
    """Return (start, end) offsets of the server { ... } block listening on port."""
    needle = "listen " + port
    i = text.find(needle)
    if i == -1:
        return None
    start = text.rfind("server", 0, i)
    if start == -1:
        return None
    open_brace = text.find("{", start)
    depth, j = 0, open_brace
    while j < len(text):
        if text[j] == "{":
            depth += 1
        elif text[j] == "}":
            depth -= 1
            if depth == 0:
                return start, j
        j += 1
    return None


def main():
    if len(sys.argv) < 2:
        sys.exit("Usage: python3 patch-nginx-upload.py /path/to/default.conf [port]")
    path = pathlib.Path(sys.argv[1])
    port = sys.argv[2] if len(sys.argv) > 2 else "3445"
    if not path.exists():
        sys.exit(f"ERROR: {path} not found")

    text = path.read_text()
    if MARK in text:
        print("Already patched - nothing to do.")
        return

    found = find_server_block(text, port)
    if not found:
        sys.exit(f"ERROR: could not locate a server block listening on {port}")
    _, close = found

    backup = path.with_name(path.name + ".bak-" + datetime.date.today().isoformat())
    shutil.copy(path, backup)

    new = text[:close] + BLOCK + text[close:]
    if new.count("{") != new.count("}") or MARK not in new:
        sys.exit("FAILED: brace mismatch after edit, nothing written")
    path.write_text(new)
    print(f"OK: upload location added to the :{port} server block")
    print(f"Backup: {backup}")
    print("Now test and reload nginx before using it.")


if __name__ == "__main__":
    main()
