#!/usr/bin/env python3
# Copyright (C) 2026 Pushkar Purohit - AGPL-3.0
"""
Add an "Import QFX" button to dashboard.html. Files are PUT to /upload/ over
the same origin (so Tailscale + TLS already protect them) and collected into
the importer inbox on the next cron run.

Idempotent, backs up first, refuses to write if anchors are missing.
Run:  python3 patch-dashboard-upload.py /path/to/dashboard.html
"""
import sys, shutil, datetime, pathlib

MARK = "/* qfx-upload */"

BTN_ANCHOR = '''<button class="btn" id="themeBtn" onclick="toggleTheme()">'''

BTN_HTML = '''<button class="btn" id="uploadBtn" onclick="pickQfx()">\u21ea Import QFX</button>
  <input type="file" id="qfxFile" accept=".qfx,.ofx,.QFX,.OFX" multiple
         style="display:none" onchange="uploadQfx(this)">
  <span id="uploadStatus" style="font-size:12px;color:var(--text3);margin-left:6px"></span>
  '''

JS_ANCHOR = "async function loadAll(){"

JS = r'''/* qfx-upload */
// Uploads statements straight from any device on the tailnet. nginx accepts
// PUT of .qfx/.ofx into the webroot's upload/ folder; the importer moves them
// to the inbox on its next run (within 5 minutes) and emails the result.
function pickQfx(){ $('qfxFile').click(); }

async function uploadQfx(input){
  const files=[...input.files]; input.value='';
  if(!files.length) return;
  const st=$('uploadStatus'), btn=$('uploadBtn');
  const ok=[], failed=[];
  btn.disabled=true;
  for(let i=0;i<files.length;i++){
    const f=files[i];
    // Keep only characters the server-side filename pattern allows
    const safe=f.name.replace(/[^A-Za-z0-9._ ()@-]/g,'_');
    if(!/\.(qfx|ofx)$/i.test(safe)){ failed.push(f.name+' — not a .qfx/.ofx file'); continue; }
    if(f.size>20*1024*1024){ failed.push(f.name+' — larger than 20 MB'); continue; }
    st.textContent=`Uploading ${i+1}/${files.length}: ${f.name}…`;
    try{
      const r=await fetch('/upload/'+encodeURIComponent(safe),{method:'PUT',body:f});
      if(r.ok) ok.push(safe);
      else failed.push(`${f.name} — server said HTTP ${r.status}`);
    }catch(e){ failed.push(`${f.name} — ${e.message}`); }
  }
  btn.disabled=false;
  let msg='';
  if(ok.length)     msg=`✓ ${ok.length} file(s) uploaded — importing within 5 minutes`;
  if(failed.length) msg=(msg?msg+' · ':'')+`✗ ${failed.join('; ')}`;
  st.textContent=msg;
  if(ok.length&&!failed.length) setTimeout(()=>{ st.textContent=''; }, 20000);
}

'''


def main():
    if len(sys.argv) != 2:
        sys.exit("Usage: python3 patch-dashboard-upload.py /path/to/dashboard.html")
    path = pathlib.Path(sys.argv[1])
    if not path.exists():
        sys.exit(f"ERROR: {path} not found")

    html = path.read_text()
    if MARK in html:
        print("Already patched - nothing to do.")
        return
    if BTN_ANCHOR not in html:
        sys.exit("ERROR: theme button not found - is this the v1.1.0+ dashboard?")
    if JS_ANCHOR not in html:
        sys.exit("ERROR: loadAll() not found - unexpected dashboard structure")

    backup = path.with_name(path.name + ".bak-upload-" + datetime.date.today().isoformat())
    shutil.copy(path, backup)

    out = html.replace(BTN_ANCHOR, BTN_HTML + BTN_ANCHOR, 1)
    out = out.replace(JS_ANCHOR, JS + JS_ANCHOR, 1)

    problems = []
    if out.count("uploadQfx") < 2 or 'id="qfxFile"' not in out:
        problems.append("upload handler not wired")
    if "async function uploadQfx" not in out or "function pickQfx" not in out:
        problems.append("upload functions missing")
    if out.count(MARK) != 1:
        problems.append("marker missing or duplicated")
    if problems:
        shutil.copy(backup, path)
        sys.exit("FAILED, restored backup: " + "; ".join(problems))

    path.write_text(out)
    print(f"OK: Import QFX button added to {path}")
    print(f"Backup: {backup}")


if __name__ == "__main__":
    main()
