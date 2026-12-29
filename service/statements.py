# Copyright (C) 2026 Pushkar Purohit - AGPL-3.0
"""
Reads Questrade monthly PDF statements and IBKR activity statements (PDF or CSV).

parse(name, data) returns a list of statements, one per account:
  key, broker, last4, label, holder, start, end, open, close, deposits, withdrawals,
  dividends, interest, tax, fees, cash, usd_effect, holdings, warnings
Amounts are Canadian dollars as floats; withdrawals is a positive number.

A statement whose own totals do not add up is refused, never guessed at.
Files are untrusted: PDFs only ever go through pdftotext, in a separate process
with time and memory limits, and nothing in a file is run.
"""
import csv
import hashlib
import io
import re
import resource
import subprocess
from datetime import date, datetime

MAX_TEXT = 8_000_000
NUM = r"\(?-?[\d,]+(?:\.\d+)?\)?"
CELL = re.compile(r"\(-?[\d,]*\.?\d+\)|-?[\d,]*\d(?:\.\d+)?|(?<!\S)-(?!\S)")


class StatementError(Exception):
    """The message is shown to the person who uploaded the file."""


def num(s):
    s = s.strip().replace(",", "").replace("$", "")
    if s in ("", "-", "--"):
        return 0.0
    neg = s.startswith("(") and s.endswith(")")
    v = float(s.strip("()"))
    return -v if neg else v


def cells(line):
    return [num(m) for m in CELL.findall(line)]


def account_key(broker, number):
    """Stable id for an account that does not reveal its number."""
    number = re.sub(r"\W", "", number)
    h = hashlib.sha256(f"{broker}:{number}".encode()).hexdigest()[:10]
    return f"{broker.lower()}-{h}", number[-4:]


def _limits():
    resource.setrlimit(resource.RLIMIT_AS, (512 << 20, 512 << 20))
    resource.setrlimit(resource.RLIMIT_CPU, (20, 20))
    resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))


def pdf_text(data):
    try:
        r = subprocess.run(["pdftotext", "-layout", "-enc", "UTF-8", "-", "-"], input=data,
                           capture_output=True, timeout=40, preexec_fn=_limits)
    except subprocess.TimeoutExpired:
        raise StatementError("This PDF took too long to read.")
    if r.returncode != 0 or not r.stdout.strip():
        raise StatementError("This PDF could not be read. Password-protected and scanned PDFs do not work.")
    return r.stdout[:MAX_TEXT].decode("utf-8", "replace")


def finish(s):
    """The checks every statement must pass."""
    if not re.fullmatch(r"\d{4}-\d\d-\d\d", s["end"]) or s["start"] > s["end"]:
        raise StatementError("The dates on this statement could not be read.")
    if s["end"] > date.today().isoformat():
        raise StatementError(f"This statement ends in the future ({s['end']}).")
    held = sum(h["value"] for h in s["holdings"]) + s["cash"]
    tol = 0.005 if s["broker"] == "IBKR" else 0.0005      # IBKR's total includes dividends not yet paid
    if abs(held - s["close"]) > max(5, abs(s["close"]) * tol):
        s["warnings"].append("The holdings that could be read do not add up to the closing balance, "
                             "so the holdings list may be incomplete. The balance itself is fine.")
    for k in ("open", "close", "deposits", "withdrawals", "dividends", "interest", "tax", "fees", "cash"):
        s[k] = round(s[k], 2) or 0.0
    return s


# ── Questrade monthly PDF ─────────────────────────────────────────────────────

def _section(text, start, stop):
    i = text.find(start)
    if i < 0:
        return ""
    j = text.find(stop, i + len(start))
    return text[i:j if j > 0 else len(text)]


def _row(block, label):
    m = re.search(r"^[ \t]*" + label + r"[¹²³⁴]?[ \t]{2,}(.*)$", block, re.M)
    return cells(m.group(1)) if m else None


HOLD_Q = re.compile(r"^\s*([A-Z][A-Z0-9.\-]{0,11})\s{2,}(\S.*?)\s+(?:BK|HMVD?|ND)\s+(-?[\d(].*)$")


def person(name):
    """'ALEX B SMITH' or 'Alex B Smith' as 'Alex B Smith'; '' if it does not look like a name."""
    name = re.sub(r"\s+", " ", name or "").strip()
    return name.title()[:60] if re.fullmatch(r"[^\W\d_][^\d_:$]{2,60}", name) else ""


def questrade(text):
    m = re.search(r"Current month:\s*([A-Z][a-z]+ \d{1,2}, \d{4})", text)
    acct = re.search(r"Account #:\s*(\d{6,12})", text)
    fx = re.search(r"Current month FX rate:\s*\$1\.00 USD = \$([\d.]+)", text)
    pfx = re.search(r"Previous month FX rate:\s*\$1\.00 USD = \$([\d.]+)", text)
    if not (m and acct and fx and pfx):
        raise StatementError("This looks like a Questrade file, but not a monthly account statement.")
    end = datetime.strptime(m.group(1), "%B %d, %Y").date()
    fx, pfx = float(fx.group(1)), float(pfx.group(1))

    bal = _section(text, "Balance Changes", "02. PERFORMANCE")
    rows = {k: _row(bal, k) for k in ("Opening balance", "Deposits", "Withdrawals", "Change in balance", "Closing balance")}
    if any(not v for v in rows.values()):
        raise StatementError("The balance table on this Questrade statement could not be read.")
    opn, dep, wd, chg, close = (rows[k][0] for k in rows)
    wd = abs(wd)
    if abs(opn + dep - wd + chg - close) > 0.05:
        raise StatementError("The balances on this Questrade statement do not add up, so nothing was read from it.")

    # Columns: CAD, USD, combined for the month, then the same for the year
    flows = _section(text, "Cash changes", "Investment income")
    combined = lambda label: (lambda c: c[2] if c and len(c) >= 3 else 0.0)(_row(flows, label))
    income = _section(text, "Investment income", "Transactions")
    earned, paid = (income.split("Investment expenses", 1) + [""])[:2]
    pick = lambda block, label: (lambda c: c[2] if c and len(c) >= 3 else 0.0)(_row(block, label))
    tax = pick(paid, "Dividend")
    dividends = pick(earned, "Dividend") or combined("Dividends") + tax
    interest = pick(earned, "Interest") or combined("Interest")
    fees = -(combined("Commission") + combined("Fees And Rebates"))

    # "Owned" in the cash table: CAD, USD, combined now, then the same a month earlier
    cash = usd_before = 0.0
    m2 = re.search(r"^\s*Owned\s{2,}(.*)$", text[text.find("03 INVESTMENT"):] if "03 INVESTMENT" in text else "", re.M)
    c = cells(m2.group(1)) if m2 else []
    if len(c) >= 6:
        cash, usd_before = c[2], c[4]
    else:
        m3 = re.search(r"■ Cash\s{2,}(.*)$", text, re.M)
        cash = cells(m3.group(1))[0] if m3 else 0.0

    holdings, ccy = [], "CAD"
    held = _section(text, "03 INVESTMENT", "04. ACTIVITY")
    for line in held.split("\n"):
        k = re.search(r"Securities held in (CAD|USD)\b(?!.*Securities)", line)
        if k:
            ccy = k.group(1)
            continue
        h = HOLD_Q.match(line)
        if not h:
            continue
        v = cells(h.group(3))
        if len(v) < 6:
            continue
        qty, _seg, _cps, cost, price, value = v[:6]
        rate = fx if ccy == "USD" else 1.0
        holdings.append({"symbol": h.group(1).strip("."), "name": re.sub(r"\s+", " ", h.group(2))[:60],
                         "qty": qty, "ccy": ccy, "price": price, "value": round(value * rate, 2),
                         "cost": round(cost * rate, 2)})
    # USD assets a month earlier: 5th number of each "Market Value ($)" line (blank CAD cells shift it)
    for line in re.findall(r"^\s*Market Value \(\$\)\s+(.*)$", held, re.M):
        v = cells(line)
        if len(v) >= 6:
            usd_before += v[4]
        elif len(v) == 4 and abs(v[2] * pfx - v[3]) < 1:      # USD only
            usd_before += v[2]
    key, last4 = account_key("Questrade", acct.group(1))
    # The holder is printed beside the help line's phone number on the first page
    who = re.search(r"Call us at [\d.\-]+[ ]{3,}(\S[^\n]*?)(?:[ ]{3,}|[ ]*$)", text, re.M)
    kind = re.search(r"\b(TFSA|RRSP|FHSA|RESP|LIRA|RRIF|Margin)\b", text)
    return [finish({
        "key": key, "broker": "Questrade", "last4": last4, "label": f"Questrade {kind.group(1) if kind else 'account'} ending {last4}",
        "holder": person(who.group(1)) if who else "",
        "start": end.replace(day=1).isoformat(), "end": end.isoformat(),
        "open": opn, "close": close, "deposits": dep, "withdrawals": wd,
        "dividends": dividends, "interest": interest, "tax": tax, "fees": fees, "cash": cash,
        "usd_effect": round(usd_before * (fx - pfx), 2), "holdings": holdings, "warnings": []})]


# ── IBKR activity statement ───────────────────────────────────────────────────

def _ib_dates(s):
    d = re.findall(r"[A-Z][a-z]+ \d{1,2}, \d{4}", s)
    if not d:
        raise StatementError("The dates on this IBKR statement could not be read.")
    p = [datetime.strptime(x, "%B %d, %Y").date().isoformat() for x in d[:2]]
    return p[0], p[-1]


def _ib_build(number, alias, holder, base, start, end, nav, cash, holdings, usd):
    if base != "CAD":
        raise StatementError(f"This IBKR statement is in {base or 'an unknown currency'}. Only statements in Canadian dollars work.")
    if "Starting Value" not in nav or "Ending Value" not in nav:
        raise StatementError("The value table on this IBKR statement could not be read.")
    opn, close = nav["Starting Value"], nav["Ending Value"]
    parts = sum(v for k, v in nav.items() if k not in ("Starting Value", "Ending Value"))
    if abs(opn + parts - close) > 0.10:
        raise StatementError("The values on this IBKR statement do not add up, so nothing was read from it.")
    moved = [nav.get(k, 0.0) for k in ("Deposits & Withdrawals", "Deposits", "Withdrawals", "Account Transfers",
                                       "Position Transfers", "Internal Transfers")]
    key, last4 = account_key("IBKR", number)
    return finish({
        "key": key, "broker": "IBKR", "last4": last4, "label": f"IBKR {alias or 'account'} ending {last4}", "holder": person(holder),
        "start": start, "end": end, "open": opn, "close": close,
        # one net figure when IBKR gives only that
        "deposits": sum(v for v in moved if v > 0), "withdrawals": -sum(v for v in moved if v < 0),
        "dividends": nav.get("Dividends", 0.0) + nav.get("Payment In Lieu Of Dividends", 0.0),
        "interest": nav.get("Interest", 0.0) + nav.get("Broker Interest Paid and Received", 0.0),
        "tax": -nav.get("Withholding Tax", 0.0),
        "fees": -sum(nav.get(k, 0.0) for k in ("Commissions", "Other Fees", "Transaction Fees", "Sales Tax", "Advisor Fees")),
        "cash": cash, "usd_effect": round(usd, 2), "holdings": holdings, "warnings": []})


NAV_LABELS = ("Starting Value|Ending Value|Mark-to-Market|Deposits & Withdrawals|Deposits|Withdrawals|Account Transfers|"
              "Position Transfers|Internal Transfers|Dividends|Payment In Lieu Of Dividends|Withholding Tax|"
              "Change in Dividend Accruals|Change in Interest Accruals|Interest|Broker Interest Paid and Received|"
              "Commissions|Other Fees|Transaction Fees|Sales Tax|Advisor Fees|Other FX Translations|"
              "Corporate Actions|Change in Unrealized P/L|Realized P/L|Other")


def ibkr_pdf(text):
    period = re.search(r"([A-Z][a-z]+ \d{1,2}, \d{4}) - ([A-Z][a-z]+ \d{1,2}, \d{4})", text)
    single = re.search(r"Activity Statement\s+([A-Z][a-z]+ \d{1,2}, \d{4})", text)
    start, end = _ib_dates(period.group(0) if period else single.group(1) if single else "")
    out = []
    for part in text.split("Account Information")[1:]:
        get = lambda label: (lambda m: m.group(1).strip() if m else "")(re.search(rf"^\s*{label}\s{{2,}}(\S.*)$", part, re.M))
        nav_block = _section(part, "Net Asset Value", "Performance Summary")
        nav = {}
        for m in re.finditer(rf"(?:^|\s{{2,}})({NAV_LABELS})\s{{2,}}(-?[\d,]+\.\d+)\s*$", nav_block, re.M):
            nav[m.group(1)] = num(m.group(2))
        m = re.search(r"^\s*Ending Cash\s+(-?[\d,]+\.\d+)", part, re.M)
        cash = num(m.group(1)) if m else 0.0
        m = re.search(r"^\s*Total Forex\s+(.*)$", part, re.M)
        fxr = cells(m.group(1)) if m else []
        usd = fxr[0] if fxr else 0.0
        out.append(_ib_build(get("Account"), get("Account Alias"), get("Name"), get("Base Currency"), start, end, nav, cash,
                             _ib_pdf_holdings(part), usd))
    if not out:
        raise StatementError("This looks like an IBKR file, but not an activity statement.")
    return out


def _ib_pdf_holdings(part):
    block = _section(part, "Open Positions", "Forex Balances")
    if not block:
        return []
    names = {}
    for m in re.finditer(r"^\s*([A-Z][A-Z0-9. ]{0,9}?)\s{2,}(\S.*?)\s{2,}\d{6,}\s", _section(part, "Financial Instrument Information", "Codes"), re.M):
        names[m.group(1)] = m.group(2)
    rows, ccy, group = [], "CAD", []
    for line in block.split("\n"):
        t = line.strip()
        if re.fullmatch(r"[A-Z]{3}", t):
            ccy, group = t, []
            continue
        m = re.match(r"^\s*Total in CAD\s+(.*)$", line)
        if m:
            tot = cells(m.group(1))
            raw = sum(r["value"] for r in group)
            if len(tot) >= 2 and raw:
                rate = tot[1] / raw
                for r in group:
                    r["value"], r["cost"] = round(r["value"] * rate, 2), round(r["cost"] * rate, 2)
            group = []
            continue
        m = re.match(r"^\s*([A-Z][A-Z0-9. ]{0,11}?)\s{2,}(" + NUM + r"\s+\d+\s+.*)$", line)
        if m and not t.startswith("Total"):
            v = cells(m.group(2))
            if len(v) >= 6:
                r = {"symbol": m.group(1), "name": names.get(m.group(1), m.group(1))[:60], "qty": v[0], "ccy": ccy,
                     "price": v[4], "value": v[5], "cost": v[3]}
                rows.append(r)
                group.append(r)
    return rows


def ibkr_csv(text):
    """IBKR's own CSV: every line is Section,Header|Data,columns…"""
    accounts, cur, head = [], None, {}
    for r in csv.reader(io.StringIO(text.lstrip("\ufeff"))):
        if len(r) < 3:
            continue
        sec, kind, rest = r[0], r[1], r[2:]
        if sec == "Statement" and kind == "Header":
            cur = {"nav": {}, "info": {}, "cash": 0.0, "pos": [], "names": {}, "usd": 0.0, "period": "", "rates": {}}
            accounts.append(cur)
        if cur is None:
            continue
        if kind == "Header":
            head[sec] = rest
            continue
        row = dict(zip(head.get(sec, []), rest))
        if sec == "Statement" and rest[0] == "Period":
            cur["period"] = rest[1]
        elif sec == "Account Information" and len(rest) > 1:
            cur["info"][rest[0]] = rest[1]
        elif sec == "Change in NAV" and kind == "Data" and len(rest) > 1:
            cur["nav"][rest[0]] = num(rest[1])
        elif sec == "Cash Report" and kind == "Data" and rest[0] == "Ending Cash" and rest[1] == "Base Currency Summary":
            cur["cash"] = num(rest[2])
        elif sec == "Open Positions" and kind == "Data" and row.get("DataDiscriminator") == "Summary":
            cur["pos"].append({"symbol": row["Symbol"], "qty": num(row["Quantity"]), "ccy": row["Currency"],
                               "price": num(row["Close Price"]), "value": num(row["Value"]), "cost": num(row["Cost Basis"])})
        elif sec == "Financial Instrument Information" and kind == "Data" and "Description" in row:
            cur["names"][row.get("Symbol", "")] = row["Description"]
        elif sec == "Mark-to-Market Performance Summary" and rest[0] == "Forex" and len(rest) > 8:
            t = row.get("Mark-to-Market P/L Total") or row.get("Mark-to-Market P/L Position") or "0"
            cur["usd"] += num(t)
        elif sec == "Base Currency Exchange Rate" and kind == "Data" and len(rest) > 1:
            cur["rates"][rest[0]] = num(rest[1])
    out = []
    for a in accounts:
        start, end = _ib_dates(a["period"])
        for p in a["pos"]:
            rate = 1.0 if p["ccy"] == "CAD" else a["rates"].get(p["ccy"])
            if rate is None:
                raise StatementError(f"This IBKR file has no exchange rate for {p['ccy']}. In IBKR, include the section "
                                     "Base Currency Exchange Rate, or upload the PDF instead.")
            p["value"], p["cost"] = round(p["value"] * rate, 2), round(p["cost"] * rate, 2)
            p["name"] = a["names"].get(p["symbol"], p["symbol"])[:60]
        out.append(_ib_build(a["info"].get("Account", ""), a["info"].get("Account Alias", ""), a["info"].get("Name", ""),
                             a["info"].get("Base Currency", ""), start, end, a["nav"], a["cash"], a["pos"], a["usd"]))
    if not out:
        raise StatementError("This CSV is not an IBKR activity statement.")
    return out


def parse(data):
    if data[:5] == b"%PDF-":
        text = pdf_text(data)
        if "Questrade, Inc." in text:
            return questrade(text)
        if "Interactive Brokers" in text and "Net Asset Value" in text:
            return ibkr_pdf(text)
        raise StatementError("This PDF is not a Questrade monthly statement or an IBKR activity statement.")
    text = data[:MAX_TEXT].decode("utf-8", "replace")
    if text.lstrip("\ufeff").startswith("Statement,"):
        return ibkr_csv(text)
    raise StatementError("This file type is not supported. Use QFX or OFX from a bank, a Questrade PDF, or an IBKR PDF or CSV.")
