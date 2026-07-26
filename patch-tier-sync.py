#!/usr/bin/env python3
# Copyright (C) 2026 Pushkar Purohit - AGPL-3.0
"""
Store tier assignments on the server instead of only in the browser.

The dashboard renders immediately from its local copy, then fetches
/config/tiers.json and re-applies if the server has a newer set. Saving
writes to the server as well as localStorage, so every device and every
fresh browser profile sees the same tiers.

Idempotent, backs up first, refuses to write if anchors are missing.
Run:  python3 patch-tier-sync.py /path/to/dashboard.html
"""
import sys, shutil, datetime, pathlib

MARK = "/* tier-sync */"

LOAD_ANCHOR = "loadTierState(); applyTierConfig();"
LOAD_NEW = """loadTierState(); applyTierConfig();
  // Server-stored tiers win over this browser's copy once they arrive
  syncTiersFromServer().then(changed=>{
    if(changed){ loadTierState(); applyTierConfig(); renderActiveTab(); }
  });"""

SAVE_ANCHOR = """  applyTierConfig(); renderActiveTab();
  const ov=$('tierOverlay'); if(ov) ov.classList.remove('open');"""
SAVE_NEW = """  pushTiersToServer();
  applyTierConfig(); renderActiveTab();
  const ov=$('tierOverlay'); if(ov) ov.classList.remove('open');"""

JS_ANCHOR = "async function loadAll(){"

JS = r'''/* tier-sync */
// Tier assignments live on the server at /config/tiers.json (written by nginx
// WebDAV PUT), with localStorage kept as an offline cache. This is what makes
// the configuration shared across devices and durable across cookie clears.
const TIER_CFG_URL = '/config/tiers.json';

async function syncTiersFromServer(){
  try{
    const r = await fetch(TIER_CFG_URL, {cache:'no-store'});
    if(!r.ok) return false;                 // 404 = nothing saved yet
    const s = await r.json();
    if(!s || !s.assignments || !s.labels) return false;
    const local = lsGet(TIER_LS_KEY);
    const incoming = JSON.stringify(s);
    if(local === incoming) return false;     // already identical, skip re-render
    lsSet(TIER_LS_KEY, incoming);
    tierState = null;                        // force reload from the new copy
    return true;
  }catch(e){ return false; }                 // offline: keep using local copy
}

async function pushTiersToServer(){
  try{
    const r = await fetch(TIER_CFG_URL, {
      method:'PUT',
      headers:{'Content-Type':'application/json'},
      body: JSON.stringify(tierState, null, 2)
    });
    if(!r.ok) throw new Error('HTTP '+r.status);
    return true;
  }catch(e){
    alert('Tiers saved in this browser, but NOT on the server ('+e.message+
          '). Other devices will not see this change.');
    return false;
  }
}

'''


def main():
    if len(sys.argv) != 2:
        sys.exit("Usage: python3 patch-tier-sync.py /path/to/dashboard.html")
    path = pathlib.Path(sys.argv[1])
    if not path.exists():
        sys.exit(f"ERROR: {path} not found")

    html = path.read_text()
    if MARK in html:
        print("Already patched - nothing to do.")
        return
    for anchor, label in ((LOAD_ANCHOR, "tier load call"),
                          (SAVE_ANCHOR, "saveTiers body"),
                          (JS_ANCHOR, "loadAll()")):
        if anchor not in html:
            sys.exit(f"ERROR: {label} not found - unexpected dashboard version")
    if html.count(LOAD_ANCHOR) != 1 or html.count(SAVE_ANCHOR) != 1:
        sys.exit("ERROR: anchors are not unique - aborting rather than guessing")

    backup = path.with_name(path.name + ".bak-tiersync-" + datetime.date.today().isoformat())
    shutil.copy(path, backup)

    out = html.replace(LOAD_ANCHOR, LOAD_NEW, 1)
    out = out.replace(SAVE_ANCHOR, SAVE_NEW, 1)
    out = out.replace(JS_ANCHOR, JS + JS_ANCHOR, 1)

    problems = []
    if out.count(MARK) != 1:
        problems.append("marker missing or duplicated")
    if "syncTiersFromServer" not in out or "pushTiersToServer" not in out:
        problems.append("sync functions missing")
    if out.count("syncTiersFromServer") < 2 or out.count("pushTiersToServer") < 2:
        problems.append("sync functions defined but never called")
    if problems:
        shutil.copy(backup, path)
        sys.exit("FAILED, restored backup: " + "; ".join(problems))

    path.write_text(out)
    print(f"OK: server-side tier sync added to {path}")
    print(f"Backup: {backup}")


if __name__ == "__main__":
    main()
