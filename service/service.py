#!/usr/bin/env python3
# Copyright (C) 2026 Pushkar Purohit - AGPL-3.0
"""
Dashboard service v2.2.0 - statement uploads and the Year ahead forecast.

  upload  -> read the file, keep only the figures (the file itself is not stored)
  preview -> say exactly what would change in Actual; nothing is written
  apply   -> work the preview out again, refuse if anything moved, then write
  undo    -> take back the most recent import

QFX/OFX files use the account map and duplicate protection of the existing
qfx_importer.py, which is mounted read-only, so both routes behave the same.
Investment statements bring the Actual balance to the statement balance with one
dated adjustment, and keep dividends, cash and holdings for the Investments tab.

The forecast is worked out in forecast.py from figures the dashboard sends. It
does not read Actual, and those figures are not stored. Planned costs typed in
on the Year ahead tab are kept in plans.json, never in Actual.

Listens on 127.0.0.1 only; nginx passes /svc/ to it. Every request to
actual-http-api goes one at a time, because it shares a single Actual client.

Environment: ACTUAL_API_KEY (required), API_BASE, DATA_DIR, IMPORTER, PORT.
"""
import hashlib
import importlib.util
import io
import json
import lzma
import os
import re
import secrets
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
import zlib
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import requests

import forecast
import statements

VERSION = "2.2.0"
API_BASE = os.environ.get("API_BASE", "http://127.0.0.1:5007/v1")
API_KEY = os.environ.get("ACTUAL_API_KEY", "")
DATA = Path(os.environ.get("DATA_DIR", "/data"))
IMPORTER = os.environ.get("IMPORTER", "/config/qfx_importer.py")
PORT = int(os.environ.get("PORT", "5008"))
MAX_FILE = 20 * 1024 * 1024
MAX_JSON = 256 * 1024
MAX_FIGURES, MAX_ITEMS = 12 * 1024 * 1024, 60_000
MAX_ZIP_FILES, MAX_ZIP_TOTAL = 60, 100 * 1024 * 1024
KEEP_UPLOADS = 24 * 3600
NOTE = "Reconciliation balance adjustment"
LOCK = threading.RLock()          # one import, preview or undo at a time


class Problem(Exception):
    """Shown to the person as it is."""

    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def load_importer():
    spec = importlib.util.spec_from_file_location("qfx_importer", IMPORTER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


qfx = load_importer()
BUDGET = qfx.BUDGET_SYNC_ID


# ── Storage: small JSON files, replaced whole so a power cut cannot tear one ──

def read(name, default):
    try:
        return json.loads((DATA / name).read_text())
    except FileNotFoundError:
        return default


def write(name, value):
    DATA.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=DATA, prefix=".tmp-")
    with os.fdopen(fd, "w") as f:
        json.dump(value, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, DATA / name)


# ── actual-http-api ───────────────────────────────────────────────────────────

def call(method, path, body=None, params=None):
    """Reads are tried again after a server error. Writes never are: a write that
    answered with an error may still have happened."""
    tries = 3 if method == "GET" else 1
    for n in range(tries):
        try:
            r = requests.request(method, f"{API_BASE}/budgets/{BUDGET}/{path}", json=body, params=params,
                                 headers={"x-api-key": API_KEY}, timeout=90)
        except requests.RequestException:
            if n + 1 < tries:
                time.sleep(2)
                continue
            raise Problem("Actual Budget's API did not answer.", 502)
        if r.status_code < 300:
            d = r.json()
            return d.get("data", d)
        if r.status_code < 500 or n + 1 == tries:
            raise Problem(f"Actual Budget's API answered with an error (HTTP {r.status_code}).", 502)
        time.sleep(2)


def accounts():
    return [a for a in call("GET", "accounts") if not a.get("closed")]


def transactions(account_id, since):
    rows = call("GET", f"accounts/{account_id}/transactions", params={"since_date": since})
    return [t for t in rows if not t.get("is_child") and not t.get("parent_id")]


def as_date(d):
    return date.fromisoformat(d)


# ── Upload ────────────────────────────────────────────────────────────────────

def bank_balance(body):
    m = re.search(r"<LEDGERBAL>(.*?)(?:</LEDGERBAL>|<AVAILBAL>|$)", body, re.S | re.I)
    if not m:
        return None
    amt, day = qfx._tag(m.group(1), "BALAMT"), qfx._tag(m.group(1), "DTASOF")[:8]
    try:
        return {"amount": round(float(amt) * 100), "date": f"{day[:4]}-{day[4:6]}-{day[6:8]}"} if len(day) == 8 else None
    except ValueError:
        return None


def read_bank(data):
    fd, tmp = tempfile.mkstemp(suffix=".qfx")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        parsed = qfx.parse_statements(Path(tmp))
    except (ValueError, IndexError):
        raise Problem("This bank file could not be read.")
    finally:
        os.unlink(tmp)
    text = data.decode("latin-1")
    blocks = [b for _, b in qfx.STMT_BLOCK_RE.findall(text)] or [text]
    out = []
    for s, block in zip(parsed, blocks):
        number = s["acctid"].strip()
        if not number or not s["transactions"]:
            continue
        for t in s["transactions"]:
            try:
                as_date(t["date"])
            except ValueError:
                raise Problem("This bank file has a date that could not be read.")
        key, last4 = statements.account_key("bank", number)
        out.append({"type": "bank", "key": key, "label": f"{s['kind'].capitalize()} account ending {last4}",
                    "suggest": qfx.resolve_account(number), "transactions": s["transactions"], "bank_balance": bank_balance(block)})
    if not out:
        raise Problem("There are no transactions in this file.")
    return out


def clean_uploads():
    for f in DATA.glob("upload-*.json"):
        if time.time() - f.stat().st_mtime > KEEP_UPLOADS:
            f.unlink(missing_ok=True)


def unzip(data):
    """(name, content or None) for each file in a zip. Sizes are measured while reading, not taken from the zip."""
    out, total = [], 0
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            files = [i for i in z.infolist() if not i.is_dir() and not i.filename.startswith("__MACOSX/")
                     and not i.filename.rsplit("/", 1)[-1].startswith(".")]
            if not 1 <= len(files) <= MAX_ZIP_FILES:
                raise Problem(f"A zip can hold between 1 and {MAX_ZIP_FILES} files.")
            for i in files:
                if i.flag_bits & 1:
                    raise Problem("Password-protected zip files do not work.")
                with z.open(i) as f:
                    content = f.read(MAX_FILE + 1)
                total += len(content)
                if total > MAX_ZIP_TOTAL:
                    raise Problem("This zip is too large once unpacked.")
                out.append((clean_name(i.filename.rsplit("/", 1)[-1]), content if len(content) <= MAX_FILE else None))
    except (zipfile.BadZipFile, NotImplementedError, EOFError, RuntimeError, zlib.error, lzma.LZMAError, OSError, ValueError):
        raise Problem("This zip file could not be read.")
    return out


def clean_name(name):
    return re.sub(r"[^\w .()@-]", "_", name)[:120]


def upload(name, data):
    """One file, or a zip of them. "link" goes after #upload= in the dashboard's address and opens the preview."""
    ids, failed = [], []
    if data[:4] == b"PK\x03\x04":
        for n, content in unzip(data):
            try:
                if content is None:
                    raise Problem("Larger than 20 MB.")
                ids.append(upload_one(n, content))
            except Problem as e:
                failed.append([n, str(e)])
        if not ids:
            raise Problem(f"Nothing in this zip could be read. {failed[0][0]}: {failed[0][1]}")
    else:
        ids.append(upload_one(name, data))
    return {"ids": ids, "failed": failed, "link": ",".join(ids)}


def upload_one(name, data):
    clean_uploads()
    if len(list(DATA.glob("upload-*.json"))) > 200:
        raise Problem("Too many uploads are waiting. Try again tomorrow.", 429)
    if b"<OFX>" in data[:20000].upper():
        parts = read_bank(data)
    else:
        try:
            parts = [{"type": "statement", "key": s["key"], "label": s["label"], "holder": s.pop("holder"), "suggest": None, "statement": s}
                     for s in statements.parse(data)]
        except statements.StatementError as e:
            raise Problem(str(e))
        except (ValueError, IndexError, KeyError):
            raise Problem("This statement could not be read. Its layout may have changed.")
    uid = secrets.token_hex(12)
    write(f"upload-{uid}.json", {"name": name, "sha": hashlib.sha256(data).hexdigest(), "parts": parts})
    return uid


# ── Preview ───────────────────────────────────────────────────────────────────

def load_uploads(ids):
    if not isinstance(ids, list) or not 1 <= len(ids) <= 60:
        raise Problem("Choose between 1 and 60 files.")
    out, seen = [], set()
    for i in ids:
        if not isinstance(i, str) or not re.fullmatch(r"[0-9a-f]{24}", i):
            raise Problem("Unknown upload.")
        u = read(f"upload-{i}.json", None)
        if u is None:
            raise Problem("One of these uploads has expired. Upload the files again.", 410)
        if u["sha"] not in seen:            # the same file picked twice
            seen.add(u["sha"])
            out.append(u)
    return out


def make_plan(ids, chosen):
    """Everything an Apply would do. Reads only."""
    if not isinstance(chosen, dict):
        raise Problem("Bad request.")
    uploads = load_uploads(ids)
    live = accounts()
    by_name, by_id = {a["name"].strip(): a for a in live}, {a["id"]: a for a in live}
    links, stored = read("links.json", {}), read("statements.json", [])
    parts = [{**p, "file": u["name"]} for u in uploads for p in u["parts"]]
    parts.sort(key=lambda p: p["statement"]["end"] if p["type"] == "statement" else min(t["date"] for t in p["transactions"]))

    target = {}
    for p in parts:
        want = chosen.get(p["key"]) or links.get(p["key"])
        a = by_id.get(want) or (by_name.get(p["suggest"].strip()) if p["suggest"] else None)
        target[p["key"]] = a

    since = {}
    for p in parts:
        a = target[p["key"]]
        if a:
            first = p["statement"]["end"] if p["type"] == "statement" else min(t["date"] for t in p["transactions"])
            first = (as_date(first) - timedelta(days=7)).isoformat()
            since[a["id"]] = min(first, since.get(a["id"], first))
    # Balance now, and rows since the first date any file touches
    rows = {i: transactions(i, s) for i, s in since.items()}
    now = {i: call("GET", f"accounts/{i}/balance") for i in since}
    today = date.today().isoformat()
    before = dict(now)

    items = []
    for p in parts:
        a = target[p["key"]]
        it = {"key": p["key"], "type": p["type"], "file": p["file"], "label": p["label"], "holder": p.get("holder", ""),
              "account": a and {"id": a["id"], "name": a["name"]}, "warnings": []}
        items.append(it)
        if p["type"] == "statement":
            s = p["statement"]
            it.update({k: s[k] for k in ("start", "end", "open", "close", "deposits", "withdrawals", "dividends", "interest", "cash")})
            it["holdings"] = len(s["holdings"])
            it["warnings"] += s["warnings"]
            it["replaces"] = any(o["key"] == s["key"] and o["start"] == s["start"] and o["end"] == s["end"] for o in stored)
            if not a:
                continue
            if not a.get("offbudget"):
                it["warnings"].append("This account is on budget, so an adjustment would change your budget. Check that it is the right one.")
            aid, close = a["id"], round(s["close"] * 100)
            # Two broker accounts on one Actual account: almost always the wrong choice
            other = next((q["label"] for q in parts if q["type"] == "statement" and q["key"] != p["key"]
                          and target[q["key"]] and target[q["key"]]["id"] == aid), None) or next(
                (o["label"] for o in stored if o["key"] not in target and o["account"] == aid), None)
            if other:
                it["warnings"].append(f"{other} is also linked to {a['name']}. Two statements for different accounts would "
                                      "overwrite each other's balance. Check which one belongs there.")
            later = [t for t in rows[aid] if t["date"] > s["end"]]
            hand = max((t["date"] for t in later if not t.get("transfer_id")), default=None)
            at_end = now[aid] - sum(t["amount"] for t in later if t["date"] <= today)
            it["was"] = at_end
            it["adjust"] = 0 if hand else close - at_end
            it["newer"] = hand
            if it["adjust"]:
                t = {"date": s["end"], "amount": it["adjust"]}
                rows[aid].append(t)
                now[aid] += it["adjust"]
        else:
            it["count"] = len(p["transactions"])
            it["from"], it["to"] = min(t["date"] for t in p["transactions"]), max(t["date"] for t in p["transactions"])
            if not a:
                continue
            aid = a["id"]
            new, skipped = qfx.dedup_against_existing(p["transactions"], rows[aid])
            it["skipped"] = skipped
            it["new"] = new
            rows[aid] += [dict(t) for t in new]
            now[aid] += sum(t["amount"] for t in new)
            b = p["bank_balance"]
            if b and b["date"] >= it["to"]:
                mine = now[aid] - sum(t["amount"] for t in rows[aid] if b["date"] < t["date"] <= today)
                if mine != b["amount"]:
                    it["bank_says"] = {**b, "actual": mine}
    totals = [{"id": i, "name": by_id[i]["name"], "before": before[i], "after": now[i]} for i in since]
    plan = {"items": items, "totals": totals, "ready": all(i["account"] for i in items),
            "accounts": [{"id": a["id"], "name": a["name"], "offbudget": bool(a.get("offbudget"))} for a in live]}
    plan["token"] = hashlib.sha256(json.dumps([items, totals], sort_keys=True).encode()).hexdigest()
    return plan, parts


# ── Apply ─────────────────────────────────────────────────────────────────────

def add_transactions(account_id, new, entry):
    """Import, note what was added in entry["added"], and return (added, matched to rows already there).
    Safe to repeat: every row carries an id that Actual will not add twice. What was added is read back
    from Actual rather than taken from the answer, because a request that failed may still have worked."""
    batch = [{**t, "imported_id": t.get("imported_id") or "D:" + secrets.token_hex(8)} for t in new]
    since = min(t["date"] for t in batch)
    since = (as_date(since) - timedelta(days=10)).isoformat()
    had = {t["id"] for t in transactions(account_id, since)}
    matched = 0
    for n in range(6):
        error = None
        try:
            r = call("POST", f"accounts/{account_id}/transactions/import", {"transactions": batch, "reimportDeleted": True})
            # "updated" can also name deleted rows, which Actual changes but leaves deleted
            matched = len(had & {x if isinstance(x, str) else x.get("id") for x in r.get("updated") or []})
        except Problem as e:
            error = e
            time.sleep(2)
        marks = {t["imported_id"] for t in batch}
        added = [t["id"] for t in transactions(account_id, since) if t["id"] not in had and t.get("imported_id") in marks]
        if added or matched:
            entry["added"] += added
            if error:
                raise error
            return len(added), matched
        if error:
            if n >= 2:
                raise error
            continue
        # Actual remembers the bank ids of deleted transactions, and silently drops them.
        # The duplicate check has already shown that these are missing, so use a new id.
        for t in batch:
            t["imported_id"] = "R:" + t["imported_id"]
    return 0, 0


def add_adjustment(account_id, it, entry):
    """A plain add, not an import: an import could match it to a nearby row of the same amount."""
    mark = f"statement:{it['key']}:{it['end']}:{secrets.token_hex(4)}"
    for n in range(3):
        error = None
        try:
            call("POST", f"accounts/{account_id}/transactions", {"transaction": {
                "account": account_id, "date": it["end"], "amount": it["adjust"], "cleared": True, "imported_id": mark,
                "notes": f"{NOTE} ({it['label']}, {it['end']})"}})
        except Problem as e:
            error = e
            time.sleep(2)
        found = [t["id"] for t in transactions(account_id, it["end"]) if t.get("imported_id") == mark]
        if found:
            entry["added"] += found
            return
    raise error or Problem("The balance adjustment could not be confirmed in Actual.", 502)


def apply(ids, chosen, token):
    plan, parts = make_plan(ids, chosen)
    if not plan["ready"]:
        raise Problem("Choose an account in Actual for every file first.")
    if plan["token"] != token:
        raise Problem("Something changed in Actual since the preview. Check the new preview, then apply again.", 409)

    log = read("log.json", [])
    entry = {"id": secrets.token_hex(8), "at": datetime.now().astimezone().isoformat(timespec="seconds"), "state": "started",
             "files": sorted({i["file"] for i in plan["items"]}), "added": [], "matched": 0, "summary": [], "statements": []}
    log.append(entry)
    write("log.json", log)              # before the first write, so nothing is ever done unrecorded
    stored = read("statements.json", [])
    try:
        for it, p in zip(plan["items"], parts):
            aid, name = it["account"]["id"], it["account"]["name"]
            if it["type"] == "bank":
                added, matched = add_transactions(aid, it["new"], entry) if it["new"] else (0, 0)
                entry["matched"] += matched
                entry["summary"].append({"account": name, "kind": "bank", "new": added, "matched": matched, "skipped": it["skipped"],
                                         "missing": max(0, len(it["new"]) - added - matched)})
            else:
                if it["adjust"]:
                    add_adjustment(aid, it, entry)
                s = {**p["statement"], "account": aid}
                same = lambda o: (o["key"], o["start"], o["end"]) == (s["key"], s["start"], s["end"])
                entry["statements"].append({"ref": [s["key"], s["start"], s["end"]], "old": next((o for o in stored if same(o)), None)})
                stored = [o for o in stored if not same(o)] + [s]
                write("statements.json", stored)
                entry["summary"].append({"account": name, "kind": "statement", "end": it["end"], "adjust": it["adjust"], "newer": it["newer"]})
            write("log.json", log)
        entry["state"] = "done"
    except Exception as e:
        entry["state"] = "failed"
        entry["error"] = str(e) if isinstance(e, Problem) else "Unexpected error."
        write("log.json", log)
        raise Problem(f"The import stopped part way: {entry['error']} {len(entry['added'])} transactions were added. "
                      "Undo it under Import history, then try again.", 502)
    write("log.json", log)
    write("links.json", {**read("links.json", {}), **{i["key"]: i["account"]["id"] for i in plan["items"]}})
    for i in ids:
        (DATA / f"upload-{i}.json").unlink(missing_ok=True)
    return public(entry, True)


# ── Undo and history ──────────────────────────────────────────────────────────

def last_undoable(log):
    return next((e for e in reversed(log) if e["state"] != "undone"), None)


def undo(eid):
    log = read("log.json", [])
    e = last_undoable(log)
    if not e or e["id"] != eid:
        raise Problem("Only the most recent import can be undone.", 409)
    # In batches: Actual's server refuses more than 500 requests a minute. Deleting a row twice is harmless.
    while e["added"]:
        try:
            call("DELETE", "transactions/batch", {"transactionIds": e["added"][-200:]})
        except Problem:
            e["state"] = "failed"
            write("log.json", log)
            raise Problem(f"Undo stopped part way. Up to {len(e['added'])} transactions are left. Press Undo again in a minute.", 502)
        del e["added"][-200:]
        write("log.json", log)
    stored = read("statements.json", [])
    for s in reversed(e["statements"]):
        stored = [o for o in stored if [o["key"], o["start"], o["end"]] != s["ref"]] + ([s["old"]] if s["old"] else [])
    write("statements.json", stored)
    e["state"], e["statements"] = "undone", []
    e["undone_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
    write("log.json", log)
    return public(e, False)


def public(e, can_undo):
    return {**{k: e.get(k) for k in ("id", "at", "state", "files", "summary", "matched", "error", "undone_at")},
            "count": len(e["added"]), "undo": can_undo}


def history():
    log = read("log.json", [])
    last = last_undoable(log)
    return [public(e, e is last) for e in reversed(log[-30:])]


# ── Retirement figures typed in on the Investments tab ────────────────────────

FIELDS = ("years", "invest", "pension_stay", "pension_leave", "cpp", "oas", "need")


def save_retirement(body):
    out = {}
    for k in FIELDS:
        v = body.get(k)
        if v is None or v == "":
            continue
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 <= v <= 10_000_000:
            raise Problem("Use positive numbers only.")
        out[k] = v
    write("retirement.json", out)
    return out


# ── Year ahead: planned costs, and the forecast ───────────────────────────────

def number(v, low=0, high=10_000_000):
    # abs() < inf also refuses NaN, which compares false with everything
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not abs(v) < float("inf") or not low <= v <= high:
        raise Problem("Use positive numbers only.")
    return v


def text(v, limit=80):
    return re.sub(r"[\x00-\x1f\x7f]+", " ", str(v if v is not None else "")).strip()[:limit]


def save_plans(body):
    costs = body.get("costs", [])
    if not isinstance(costs, list) or len(costs) > 60:
        raise Problem("At most 60 planned costs.")
    out = {"costs": []}
    for c in costs:
        if not isinstance(c, dict) or not re.fullmatch(r"20\d\d-(0[1-9]|1[0-2])", str(c.get("month", ""))) or c.get("every") not in ("once", "month", "year"):
            raise Problem("Each planned cost needs a month and how often it comes.")
        name, amount = text(c.get("name")), number(c.get("amount"))
        if not name or amount < 0.01:
            raise Problem("Each planned cost needs a name and an amount.")
        out["costs"].append({"name": name, "amount": amount, "month": c["month"], "every": c["every"]})
    for k in ("income", "save"):
        if body.get(k) not in (None, ""):
            out[k] = number(body[k])
    write("plans.json", out)
    return out


def make_forecast(body):
    big = 1_000_000_000
    try:
        asof = as_date(body["today"])
        rows = body["items"]
        if not isinstance(rows, list) or len(rows) > MAX_ITEMS or not 2000 <= asof.year <= 2100:
            raise ValueError
        items = []
        for d, k, g, c, p, a in rows:
            if k not in ("income", "spend", "save"):
                raise ValueError
            items.append({"d": as_date(d), "k": k, "g": text(g), "c": text(c), "p": text(p), "a": number(a, -big, big)})
        sched = [{"n": text(s["n"]) or "Scheduled payment", "p": text(s.get("p")), "d": as_date(s["d"]), "a": number(s["a"]),
                  "frequency": s.get("frequency"), "interval": min(max(int(s.get("interval") or 1), 1), 60)}
                 for s in body.get("schedules", [])[:500]]
        cash = number(body.get("cash", 0), -big, big)
    except (KeyError, TypeError, ValueError, AttributeError):
        raise Problem("Bad request.")
    plans = read("plans.json", {})
    out = forecast.forecast(items, asof, sched, plans.get("costs", []), cash, plans.get("income"), plans.get("save"))
    return {**out, "test": forecast.test(items, asof), "plans": plans}


# ── HTTP ──────────────────────────────────────────────────────────────────────

class Handler(BaseHTTPRequestHandler):
    server_version, sys_version = "dashboard-service", ""
    timeout = 120

    def log_message(self, fmt, *args):      # method, path and status only: no names or amounts
        sys.stderr.write(f"{self.log_date_time_string()} {fmt % args}\n")

    def send(self, status, value):
        b = json.dumps(value).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(b)

    def body(self, limit):
        try:
            n = int(self.headers.get("Content-Length", ""))
        except ValueError:
            raise Problem("Bad request.", 411)
        if not 0 < n <= limit:
            self.close_connection = True
            raise Problem("The file is empty or larger than 20 MB.", 413)
        return self.rfile.read(n)

    def handle_route(self, fn):
        try:
            self.send(200, fn())
        except Problem as e:
            self.send(e.status, {"error": str(e)})
        except (BrokenPipeError, ConnectionError, TimeoutError):
            self.close_connection = True
        except Exception as e:
            sys.stderr.write(f"error: {type(e).__name__} at line {e.__traceback__.tb_lineno}\n")
            self.send(500, {"error": "The Pi service hit an unexpected error."})

    def do_GET(self):
        routes = {"/health": lambda: {"version": VERSION},
                  "/data": lambda: {"statements": read("statements.json", []), "retirement": read("retirement.json", {})},
                  "/log": history}
        fn = routes.get(self.path)
        self.handle_route(fn) if fn else self.send(404, {"error": "Not found."})

    def do_POST(self):
        def run():
            # A page on another site cannot send this header, so it cannot make this browser apply anything
            if self.headers.get("X-Dashboard") != "1":
                self.close_connection = True
                raise Problem("Refused.", 403)
            if self.path == "/forecast":        # reads nothing that an import writes, so it does not wait for one
                try:
                    b = json.loads(self.body(MAX_FIGURES))
                except ValueError:
                    raise Problem("Bad request.")
                if not isinstance(b, dict):
                    raise Problem("Bad request.")
                return make_forecast(b)
            if self.path == "/upload":
                data = self.body(MAX_FILE)
                name = clean_name(self.headers.get("X-File-Name", "file"))
                with LOCK:
                    return upload(name, data)
            try:
                b = json.loads(self.body(MAX_JSON))
            except ValueError:
                raise Problem("Bad request.")
            if not isinstance(b, dict):
                raise Problem("Bad request.")
            with LOCK:
                if self.path == "/preview":
                    return make_plan(b.get("ids"), b.get("accounts", {}))[0]
                if self.path == "/apply":
                    return apply(b.get("ids"), b.get("accounts", {}), b.get("token"))
                if self.path == "/undo":
                    return undo(b.get("id"))
                if self.path == "/retirement":
                    return save_retirement(b)
                if self.path == "/plans":
                    return save_plans(b)
            raise Problem("Not found.", 404)
        self.handle_route(run)


def main():
    if not API_KEY:
        sys.exit("ACTUAL_API_KEY is not set.")
    if BUDGET == "YOUR-BUDGET-SYNC-ID-HERE":
        sys.exit("qfx_importer.py still has the example budget id.")
    write(".check", {})                     # fail now, not at the first import, if /data is not writable
    if "--check" in sys.argv:
        missing = [f for f in ("parse_statements", "resolve_account", "dedup_against_existing", "STMT_BLOCK_RE", "_tag") if not hasattr(qfx, f)]
        if missing:
            sys.exit("qfx_importer.py is too old. It has no " + ", ".join(missing))
        subprocess.run(["pdftotext", "-v"], check=True, capture_output=True)
        try:
            n = len(accounts())
        except Problem as e:
            sys.exit(f"Check failed: {e}")
        print(f"OK: Actual answered with {n} open accounts, the importer has {len(qfx.ACCOUNT_MAP)} linked bank accounts. Nothing was written.")
        return
    print(f"dashboard-service {VERSION} on 127.0.0.1:{PORT}", flush=True)
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
