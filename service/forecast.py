#!/usr/bin/env python3
# Copyright (C) 2026 Pushkar Purohit - AGPL-3.0
"""
Year ahead forecast v2.2.0. No network and no files: figures in, figures out.

The dashboard sends the money movements it already sorted into income, spending
and savings, so there is one definition of spending. Spending is split in three
parts, and each past payment feeds only one of them:

  planned   schedules in Actual, and costs typed in on the Year ahead tab
  seen      payments that repeat: weekly, every two weeks, monthly, ... yearly
  everyday  the rest: a blend of recent months, plus an allowance for big
            costs that come at no fixed time

test() makes the same forecast for past months, using only what was known then.
"""
import calendar
import re
from collections import defaultdict
from datetime import date, timedelta
from statistics import median

BIG = 500                # a single payment this large, outside a series, is an irregular cost
HISTORY = 24             # months used for irregular costs
# name, shortest and longest gap in days, payments needed, months between (or days, as a negative)
RHYTHMS = [("Every week", 6, 8, 5, -7), ("Every two weeks", 13, 15, 4, -14), ("Every month", 26, 35, 3, 1),
           ("Every two months", 55, 66, 3, 2), ("Every three months", 84, 98, 3, 3),
           ("Twice a year", 172, 193, 3, 6), ("Every year", 330, 400, 2, 12)]


def month_add(ym, n):
    y, m = divmod(ym[0] * 12 + ym[1] - 1 + n, 12)
    return y, m + 1


def month_of(d):
    return d.year, d.month


def key(ym):
    return f"{ym[0]}-{ym[1]:02}"


def days_in(ym):
    return calendar.monthrange(*ym)[1]


def step(first, months, n, dom):
    """The n-th date after first. Months keep the day of the month, so the 31st stays the last day."""
    if months < 0:
        return first + timedelta(days=-months * n)
    ym = month_add(month_of(first), months * n)
    return date(*ym, min(dom, days_in(ym)))


def payee_key(p):
    return re.sub(r"[^a-z]+", " ", (p or "").lower()).strip()


def rhythm(days):
    """days: sorted (date, amount), one row per day. Returns the series, or None."""
    if len(days) < 2:
        return None
    gaps = [(b[0] - a[0]).days for a, b in zip(days, days[1:])][-6:]
    for name, lo, hi, need, every in RHYTHMS:
        if len(days) < need or not lo <= median(gaps) <= hi:
            continue
        if sum(lo <= g <= hi for g in gaps) < 0.7 * len(gaps):
            continue
        yearly = every == 12
        recent = [a for _, a in days[-2 if yearly else -4:]]
        mid = median(recent)
        if sum(abs(a - mid) <= (0.3 if yearly else 0.15) * mid for a in recent) < (2 if yearly else 0.7 * len(recent)):
            return None
        amount = recent[-1] if abs(recent[-1] - mid) <= 0.15 * mid or yearly else mid
        return {"every": every, "why": name, "amount": round(amount, 2), "last": days[-1][0],
                "dom": max(d.day for d, _ in days[-3:]) if every > 0 and days[-1][0].day >= 28 else days[-1][0].day}
    return None


def by_day(spend, idx):
    out = defaultdict(float)
    for i in idx:
        out[spend[i]["d"]] += spend[i]["a"]
    return sorted(out.items())


def alive(s, asof):
    grace = 45 if s["every"] == 12 else 12
    return asof <= step(s["last"], s["every"], 1, s["dom"]) + timedelta(days=grace)


def find_series(spend, asof):
    """Repeating payments. By payee within a category first, then by category, for payees whose names vary."""
    found, used = [], set()
    for by_payee in (True, False):
        sets = defaultdict(list)
        for i, x in enumerate(spend):
            if i not in used and x["a"] >= 1 and (not by_payee or payee_key(x["p"])):
                sets[(x["g"], x["c"], payee_key(x["p"]) if by_payee else "")].append(i)
        for (g, c, _), idx in sets.items():
            s = rhythm(by_day(spend, idx))
            if not s:                       # a yearly bill next to a few small payments
                top = 0.4 * max(spend[i]["a"] for i in idx)
                large = [i for i in idx if spend[i]["a"] >= top]
                s = rhythm(by_day(spend, large)) if len(large) < len(idx) else None
                if s and s["every"] == 12:
                    idx = large
                else:
                    s = None
            if not s:
                continue
            used.update(idx)                # a bill that has ended is not everyday spending either
            if alive(s, asof):
                payee = spend[idx[-1]]["p"] if by_payee else ""
                found.append({**s, "g": g, "c": c, "p": payee, "n": c})
    return found, used


def due(s, start, end):
    """Dates of a series within start..end. An overdue payment is expected on the first day."""
    out, n = [], 1
    while True:
        d = step(s["last"], s["every"], n, s["dom"])
        if d > end:
            return out
        if d >= start:
            out.append(d)
        elif n == 1:
            out.append(start)
        n += 1


def everyday(spend, used, asof, first):
    """Monthly amounts for everything that is not a series: usual small spending, and the irregular allowance."""
    this = month_of(asof)
    ends = [month_add(this, -n) for n in range(1, HISTORY + 1)]
    # the first month can be half recorded, so it counts only when little else exists
    months = [m for m in ends if m > first] or [m for m in ends if m >= first]
    if not months:
        return {}, 0.0
    small, big = defaultdict(lambda: defaultdict(float)), defaultdict(float)
    known = set(months)
    for i, x in enumerate(spend):
        m = month_of(x["d"])
        if i in used and x["a"] >= 1 or m not in known:
            continue
        if abs(x["a"]) >= BIG:
            big[(x["g"], x["c"])] += x["a"]
        else:
            small[(x["g"], x["c"])][m] += x["a"]
    out = {}
    for k, by in small.items():
        avg = lambda n: sum(by.get(m, 0) for m in months[:n]) / min(n, len(months))
        v = 0.5 * avg(6) + 0.5 * avg(12)
        if abs(v) > 0.5:                    # below zero: a refund for a repeating fee, which is counted elsewhere
            out[k] = v
    # a refund can cancel costs in its own category, never more than that
    return out, sum(max(0, v) for v in big.values()) / len(months)


def schedule_series(schedules, asof):
    out = []
    for s in schedules:
        every = {"weekly": -7, "monthly": 1, "yearly": 12}.get(s.get("frequency"))
        n = int(s.get("interval") or 1)
        out.append({"n": s["n"], "g": "", "c": "", "p": s.get("p", ""), "amount": s["a"], "next": s["d"],
                    "every": every * n if every else None, "why": "Planned in Actual", "dom": s["d"].day})
    return out


def merge(series, schedules):
    """A schedule and a series for the same payment count once. The schedule wins, but keeps the category.
    A schedule for a single date is only the next payment of its series, so there the series wins."""
    left = list(series)
    for s in list(schedules):
        for r in left:
            same = payee_key(s["p"]) and payee_key(s["p"]) == payee_key(r["p"])
            near = abs(s["amount"] - r["amount"]) / max(s["amount"], r["amount"], 1)
            if near <= (0.15 if same else 0.02) and s["every"] in (None, r["every"]):
                if s["every"] is None:
                    schedules.remove(s)
                else:
                    s.update(g=r["g"], c=r["c"], n=r["n"])
                    left.remove(r)
                break
    return left


def rows(series, schedules, plans, start, end):
    out = []
    for s in schedules:
        n = 0
        while True:
            d = s["next"] if n == 0 else step(s["next"], s["every"], n, s["dom"])
            if d > end:
                break
            if d >= start or n == 0:
                out.append({"d": max(d, start), "n": s["n"], "g": s["g"], "a": s["amount"], "k": "planned", "why": s["why"],
                            "monthly": s["every"] is not None and s["every"] <= 1})
            if not s["every"]:
                break
            n += 1
    for s in series:
        out += [{"d": d, "n": s["n"], "g": s["g"], "a": s["amount"], "k": "seen", "why": s["why"], "monthly": s["every"] <= 1}
                for d in due(s, start, end)]
    for p in plans:                         # no day is known, so the row belongs to the whole month
        first, every = date(*map(int, p["month"].split("-")), 1), {"month": 1, "year": 12}.get(p["every"])
        n = 0
        while True:
            d = step(first, every, n, 1) if n else first
            if d > end:
                break
            if d >= start or month_of(d) == month_of(start):
                out.append({"d": max(d, start), "n": p["name"], "g": "", "a": p["amount"], "k": "planned", "why": "Added by you",
                            "monthly": every == 1, "whole_month": True})
            if not every:
                break
            n += 1
    return sorted(out, key=lambda r: (r["d"], -r["a"]))


def usual(items, kind, asof, n=6):
    """The middle one of the last n complete months, so one bonus or one skipped month does not move it."""
    this = month_of(asof)
    by = defaultdict(float)
    for x in items:
        if x["k"] == kind:
            by[month_of(x["d"])] += x["a"]
    first = min((month_of(x["d"]) for x in items), default=this)
    ms = [m for m in (month_add(this, -i) for i in range(1, n + 1)) if m >= first]
    return median([by.get(m, 0) for m in ms]) if ms else 0.0


def split(items):
    return [x for x in items if x["k"] == "spend"]


def forecast(items, asof, schedules=(), plans=(), cash=0.0, income=None, save=None):
    items = sorted((x for x in items if x["d"] <= asof), key=lambda x: x["d"])
    spend = split(items)
    series, used = find_series(spend, asof)
    sched = schedule_series(schedules, asof)
    series = merge(series, sched)
    day, irregular = everyday(spend, used, asof, month_of(items[0]["d"]) if items else month_of(asof))
    ev = sum(day.values()) + irregular
    inc_est, save_est = usual(items, "income", asof), usual(items, "save", asof)
    inc, sav = inc_est if income is None else income, save_est if save is None else save

    this, ld = month_of(asof), days_in(month_of(asof))
    so_far = lambda k: sum(x["a"] for x in items if x["k"] == k and month_of(x["d"]) == this)
    tomorrow = asof + timedelta(days=1)
    final = month_add(this, 12)
    coming = rows(series, sched, plans, tomorrow, date(*final, days_in(final)))
    rest = [r for r in coming if month_of(r["d"]) == this]
    rest_total = sum(r["a"] for r in rest) + ev * (ld - asof.day) / ld
    cash += max(0, inc - so_far("income")) - max(0, sav - so_far("save")) - rest_total
    start_cash = cash

    months = []
    for i in range(1, 13):
        ym = month_add(this, i)
        rs = [r for r in coming if month_of(r["d"]) == ym]
        p, s = (sum(r["a"] for r in rs if r["k"] == k) for k in ("planned", "seen"))
        cash += inc - sav - p - s - ev
        months.append({"ym": key(ym), "planned": p, "seen": s, "everyday": ev, "total": p + s + ev, "cash": cash,
                       "rows": [{**r, "d": r["d"].isoformat()} for r in rs]})
    bills = []
    for s in series + sched:
        if s["every"] is None or s["every"] > 1:
            continue
        b = {"n": s["n"], "g": s["g"], "p": s["p"], "a": s["amount"], "why": s["why"], "each": None}
        if s["every"] < 0:                  # shown as an average month
            b.update(each=s["amount"], a=s["amount"] * 365.25 / 12 / -s["every"])
        bills.append(b)
    bills += [{"n": p["name"], "g": "", "a": p["amount"], "why": "Added by you", "from": p["month"]} for p in plans if p["every"] == "month"]
    return {"months": months, "income": inc, "save": sav, "income_est": inc_est, "save_est": save_est, "irregular": irregular,
            "everyday": sorted(({"g": g, "c": c, "a": v} for (g, c), v in day.items()), key=lambda r: -r["a"]), "bills": bills, "cash_start": start_cash}


def test(items, asof, n=6):
    """What the forecast would have said on the last day before each of the last n complete months."""
    this, out = month_of(asof), []
    if not items:
        return out
    first = month_of(min(x["d"] for x in items))
    for i in range(n, 0, -1):
        ym = month_add(this, -i)
        if ym < month_add(first, 12):       # a yearly bill cannot be known before it was seen
            continue
        start, end = date(*ym, 1), date(*ym, days_in(ym))
        f = forecast(items, start - timedelta(days=1))
        month = [x["a"] for x in split(items) if start <= x["d"] <= end]
        refunds = sum(a for a in month if a <= -BIG)
        out.append({"ym": key(ym), "forecast": f["months"][0]["total"], "spent": sum(month) - refunds, "refunds": -refunds})
    return out
