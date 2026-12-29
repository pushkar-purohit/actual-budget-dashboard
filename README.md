# Actual Budget — Self-Hosted Dashboard & QFX Auto-Importer

A two-part toolkit for [Actual Budget](https://actualbudget.org/) self-hosters:

1. **`dashboard.html`** — a single-file, client-side household finance dashboard with tabs for where you stand, spending, regular bills, income v expense, net worth and investment growth. No backend needed beyond [`actual-http-api`](https://github.com/jhonderson/actual-http-api).
2. **`qfx_importer.py`** — a watcher script that auto-imports QFX/OFX files dropped into a folder, using each transaction's bank-assigned FITID for reliable deduplication.

Built for a Raspberry Pi running Actual Budget in Docker, but works on any Linux host running Actual Budget self-hosted.

---

## Why this exists

Actual Budget's built-in reports are solid but limited for households juggling many accounts across multiple institutions (joint + individual chequing/savings/credit, TFSA/RRSP/margin investment accounts, mortgage). This dashboard adds:

- **Liquid vs semi-liquid vs retirement net worth tiers**, with sequential liquidity-runway modeling (cash, then margin, then TFSA) under two scenarios: total income loss, and continuing at your current burn rate
- **Income/expense classification that matches Actual Budget's own logic** — a transaction is income only if tagged with an `is_income` category, not based on amount sign (this avoids miscounting refunds as income)
- **On-budget to off-budget transfers (mortgage payments, TFSA/RRSP contributions) counted as real expenses**, grouped under their actual category (Bills, Savings, etc.) rather than hidden in a generic transfer bucket
- **An Income vs Expense table** with collapsible category groups, deviation highlighting, and negative-net-month highlighting — closer to YNAB's reporting style
- **A custom date range picker** and account filter, so any tab can be sliced by period or by specific accounts
- **Upload statements from any device** -- an "Upload QFX" button on the dashboard PUTs files straight to the server over the same TLS/VPN connection, so no SFTP client or file-manager step is needed. Works from phones. Uploaded files are collected into the importer inbox on the next run; nginx accepts only `.qfx`/`.ofx` and refuses to serve them back over HTTP
- **Light/dark theme toggle** on the dashboard itself, persisted per browser (defaults to your OS preference)
- **Skew-proof period presets**: 3 months / 6 months / 1 year always select *complete* months (on July 10, "6 months" means Jan 1 - Jun 30), so a partial current month never dilutes your monthly averages. "This month" gives explicit month-to-date.
- **A runtime tier configurator** (the "Settings" button) -- assign every account to liquidity Tier 1/2/3, Retirement, Home, or Mortgage through dropdowns instead of editing code. Tier labels are editable (rename "TFSA" to "Roth IRA" or anything else -- only the depletion *order* matters to the runway model). New accounts automatically surface as "Unassigned" so they can't silently fall out of net worth. Settings persist per-browser in localStorage with JSON export/import to move them between devices or bake them back into the file's CONFIG defaults
- **All computation happens client-side** in the browser; one API call fetches your full transaction history once, everything else is array filtering in JavaScript. No backend logic beyond what `actual-http-api` already exposes.

---

## Architecture

```
Your server (e.g. Raspberry Pi)
- actualbudget          (Docker, port 5006)  -- Actual Budget itself
- actualhttpapi         (Docker, port 5007)  -- community REST wrapper
- nginx                 (reverse proxy, TLS) -- serves dashboard.html and proxies API
- qfx_importer.py       (cron, every 5 min)  -- watches a folder, imports QFX files
```

The dashboard is a static HTML file. It calls `actual-http-api` directly from the browser via a same-origin nginx proxy path (`/api/`), so the API key never needs CORS exceptions.

---

## Prerequisites

- Actual Budget running self-hosted (Docker recommended)
- Docker, for running `actual-http-api`
- nginx (or any reverse proxy capable of TLS plus a simple proxy_pass)
- Python 3.10+ with `requests` installed, for the QFX importer
- A way to reach your server remotely if desired (Tailscale, VPN, or just LAN-only)

---

## Setup

### 1. Deploy `actual-http-api`

```bash
docker run -d \
  --name actualhttpapi \
  --restart=unless-stopped \
  -p 127.0.0.1:5007:5007 \
  --add-host=host.docker.internal:host-gateway \
  -e ACTUAL_SERVER_URL="https://host.docker.internal:5006/" \
  -e ACTUAL_SERVER_PASSWORD="your-actual-budget-password" \
  -e API_KEY="generate-a-random-key-here" \
  -e NODE_ENV="production" \
  -e NODE_TLS_REJECT_UNAUTHORIZED="0" \
  jhonderson/actual-http-api:latest
```

> **Why `-p 127.0.0.1:5007:5007` and not `--network host`:** in testing (July 2026 image),
> `actual-http-api` did **not** enforce its `API_KEY` — requests without a key, and with a
> wrong key, were served in full. Do not rely on the wrapper's API key as a security boundary.
> Binding the port to loopback means only processes on the server itself (your reverse proxy
> and the importer) can reach it; nothing on your LAN can. If your Actual Budget server runs
> on a different host, put an authenticating reverse proxy in front of this API instead.
> (`host.docker.internal` lets the bridged container reach Actual Budget on the host; adjust
> `ACTUAL_SERVER_URL` if AB runs elsewhere.)

Generate a random key with: `python3 -c "import secrets; print(secrets.token_urlsafe(30))"`

Verify it's working:
```bash
curl -s -H "x-api-key: YOUR_KEY" http://localhost:5007/v1/budgets
```

### 2. Find your Budget Sync ID

In Actual Budget: **Settings -> Advanced -> Sync ID**. It's a UUID like `a1b2c3d4-e5f6-7890-abcd-ef1234567890`.

### 3. Get your account IDs and names

```bash
curl -s -H "x-api-key: YOUR_KEY" \
  http://localhost:5007/v1/budgets/YOUR_SYNC_ID/accounts | python3 -m json.tool
```

This gives you the exact `id` and `name` for every account, which you'll need for the dashboard config.

### 4. Configure nginx

Add a server block that serves the dashboard and proxies API calls through the same origin (this avoids CORS entirely):

```nginx
server {
    listen 3445 ssl;
    server_name your-hostname-here;
    ssl_certificate /path/to/cert.crt;
    ssl_certificate_key /path/to/cert.key;

    location /api/ {
        proxy_pass http://127.0.0.1:5007/;
        proxy_set_header x-api-key "YOUR_API_KEY";
        # No CORS header needed — the dashboard is served from the same origin.
    }

    location / {
        root /path/to/dashboard-folder;
        index dashboard.html;
        add_header Cache-Control "no-cache";
    }
}
```

> Security note: this nginx config injects the API key server-side via `proxy_set_header`, so it never appears in the dashboard's HTML source -- safer than putting the key directly in `dashboard.html`'s `CONFIG.KEY`. If you do put it in the JS config (simpler, but the key becomes visible to anyone who views page source), make sure the dashboard is only reachable over a private network or VPN (Tailscale, WireGuard, etc.), never exposed to the public internet.

### 5. Configure `dashboard.html`

Open the file and edit the `CONFIG` block near the top:

```javascript
const C = {
  API   : 'https://your-hostname:3445/api/v1',
  KEY   : 'your-api-key',          // only if not using server-side injection (see above)
  BID   : 'your-budget-sync-id',
  START : '2024-01-01',            // earliest date you want history for

  OB_ACCOUNTS: { /* your account id: name pairs */ },
  CASH_ACCOUNTS: [ /* seed defaults only -- the in-app Tiers panel supersedes these */ ],
  MARGIN_ACCOUNTS: [ /* taxable investment/margin accounts */ ],
  TFSA_ACCOUNTS: [ /* or your country's equivalent tax-free account */ ],
  PERSON1_RET: [ /* one person's RRSP/401k/retirement accounts */ ],
  PERSON2_RET: [ /* the other person's retirement accounts */ ],
  // see the file for the full set of fields to fill in
};
```

The shipped file contains a fictional worked example ("Alex" and "Sam", with fake all-zero UUIDs) -- replace the entire CONFIG block with your own account names and IDs.

### 6. Set up the QFX importer (optional but recommended)

```bash
bash setup.sh
```

This walks you through folder paths, installs dependencies, and registers a cron job. Before running, edit `qfx_importer.py`'s `BUDGET_SYNC_ID` and `ACCOUNT_MAP`.

Workflow once set up: download a QFX/OFX file from your bank and drop it in the inbox folder -- **any filename, no renaming**. The importer reads the account number(s) embedded in the file and routes transactions to the mapped Actual Budget account. Files containing multiple accounts (some banks export combined statements) are split and routed automatically. Within 5 minutes it's imported -- duplicates are skipped via FITID matching, the same mechanism Actual Budget's own QFX import uses, so re-dropping a file or overlapping date ranges is always safe.

To build your `ACCOUNT_MAP` (a one-time step), download one statement per account and run:

```bash
python3 qfx_importer.py --inspect ~/Downloads/*.qfx
```

It prints the account id found in each file plus a ready-to-paste map line -- fill in your AB account names and you're done.

---

### 7. Set up the upload service (optional)

The service lets the dashboard upload QFX/OFX files and Questrade or IBKR statements, preview the changes and apply them. It needs Docker Compose and a configured `qfx_importer.py` (step 6), whose account map and duplicate protection it uses.

```bash
cd service
bash install.sh /path/to/nginx/default.conf      # as your normal user; builds, checks, starts
sudo python3 ../patch-nginx-service.py /path/to/nginx/default.conf 3445
# then test and reload nginx
```

- It runs as your user in a read-only container without extra privileges, and listens on 127.0.0.1:5008 only.
- Uploaded files are read and then discarded. The figures from investment statements stay in `service/data/`, which is git-ignored.
- An investment statement brings the Actual balance to the statement balance with one dated adjustment. If the account was already updated after that date, the balance is left alone.
- **Anyone who can open the dashboard can apply and undo imports.** Keep it on a private network, and add a password with `patch-nginx-lockdown.py`; it covers `/svc/` too.
- A zip of statements or bank files works too: up to 60 files, 20 MB for the zip and for each file in it.
- **From a phone's share sheet:** send the file with `POST /svc/upload`, with the header `X-Dashboard: 1` and the file as the body. Put `link` from the answer after `#upload=` in the dashboard's address and open it: the preview appears. Nothing is written until Apply is pressed. An iPhone Shortcut can do this with "Get Contents of URL".
- After editing `qfx_importer.py`, run `docker restart dashboard-service`.

## Security notes

- **The wrapper's API key is not a real boundary.** As noted above, `actual-http-api` was observed serving requests without any key. The loopback binding in the setup command is what actually protects you -- verify it with `ss -tlnp | grep 5007` (should show `127.0.0.1:5007`) and a keyless `curl` from another machine (should refuse to connect).
- **Keep the dashboard on a private network.** It exposes read/write access to your entire budget via the API key. Tailscale/WireGuard-only is the intended deployment; never port-forward it to the public internet.
- **Prefer nginx-side API key injection** (`proxy_set_header`, shown above) over putting the key in `dashboard.html`'s `CONFIG.KEY` -- the key then never appears in page source.
- **`NODE_TLS_REJECT_UNAUTHORIZED=0`** in the `actual-http-api` container disables TLS certificate verification for that container's outbound connections. It's needed because Actual Budget serves a self-signed cert on localhost, and the connection never leaves the host -- but be aware of what it does. If your Actual Budget instance serves plain HTTP internally, point `ACTUAL_SERVER_URL` at that and drop the flag.
- **Container env vars are visible via `docker inspect`** to anyone in the `docker` group on the host. On a single-user Pi this is fine; on shared hosts, use Docker secrets or an env file with restricted permissions instead of `-e` flags.
- **Nothing loads from outside** (since 2.0.0): the page is one file, with its font embedded and no chart library. Versions 1.4.0 to 1.x needed `vendor/chart.umd.js`; keep it only if you may roll back.
- **Lock the dashboard down** (since 1.4.0) with `patch-nginx-lockdown.py`: a password prompt over everything on the dashboard port, and a read-only API (GET plus `run-query`, `/export` refused). Without it, anyone who can reach the dashboard can read and *write* your whole budget without the Actual Budget password.

## Changelog
- **2.2.1** -- Dashboard only; the service stays at 2.2.0. Money transferred in from a loan, a mortgage or another account outside the budget (not savings) no longer lowers spending, even if it carries a spending category. It is not income either; a note under the totals says how much came in. Where we stand: "What would close the gap?" and "What changed in your spending" are gone. They repeated what the top of the page and Income v expense already show.
- **2.2.0** -- Year ahead forecast. For each of the next 12 months: planned costs (schedules in Actual, and costs you add on the tab), payments that repeat in your history, and an estimate of everyday spending, with cash at the end of each month. It also shows what the same method would have said for past months. The service works it out (`service/forecast.py`, `POST /svc/forecast`) from the figures the page sends; it does not store them. Planned costs are kept in `service/data/plans.json` and never written to Actual. Needs service 2.2.0.
- **2.1.5** -- Dashboard only; the service stays at 2.1.4. On the Investments tab, "Value today" and "Prices as of" always show the latest figures; the period only affects money put in and growth. Growth is measured only between days on which an account's value is known (a balance update, or either end of a statement). If an account had not been updated for more than 45 days before the period, the catch-up is shown as "Old balances brought up to date" and no longer counts as growth.
- **2.1.4** -- Uploads show whose statement it is, from the name printed on it, and suggest that person's accounts first. A warning appears if the account you choose carries someone else's name, or already belongs to another broker account. Statements for the same account are shown as one block. The holder's name is used for the preview only and is not kept with the figures.
- **2.1.3** -- Dashboard only; the service stays at 2.1.2. Choosing an account for an upload: likely accounts are shown as buttons, and any other can be found by typing part of its name. A file's account is asked once, not once per statement. On the Investments tab, "Updated" is now "Prices as of": the date of the newest statement or balance update. It used to move forward with every deposit, which also hid accounts whose prices were out of date.
- **2.1.2** -- Closed accounts are no longer listed on the Investments tab. If one was open during the period, a single line keeps what moved out and its growth, so totals still add up; closed accounts no longer count in cash and biggest holdings. Uploads accept zip files. The file picker no longer filters by extension, because iPhones cannot match QFX files that way. A file sent from a phone's share sheet can open straight in the preview.
- **2.1.1** -- Questrade statements: funds with long names were left out of the holdings list, because the name runs up to the next column. Balances were not affected. For Questrade, the check that holdings add up to the closing balance is ten times stricter, so a small missing holding is now reported too.
- **2.1.0** -- Upload bank files and investment statements from the dashboard. A small service on the Pi (`service/`) reads QFX/OFX, Questrade monthly PDFs and IBKR activity statements (PDF or CSV), shows exactly what would change, and writes to Actual only after Apply. Import history with undo for the last import. The Investments tab gains dividends, price and US dollar effects, withdrawals, cash not invested, biggest holdings and income at 65. Without the service the dashboard works as in 2.0 and QFX uploads go through the importer as before.
- **2.0.1** -- Fix "Couldn't load your budget" (HTTP 500). `actual-http-api` reopens the budget for each request on one shared client, so 2.0.0's parallel requests broke each other. Requests now go one at a time, and a server error is retried. `upgrade-to-2.0.py` accepts settings from before `TIER_LABELS`.
- **2.0.0** -- New front end. Six tabs (Where we stand, Overview, Year ahead, Income v expense, Net worth, Investments), each with a short explanation and "How to read this" notes. One period setting shared by the tabs that use it, now with year to date and 365 days. Spending drills down from group to category to transactions. Unusual months are called out. Money moved to savings and investments is shown apart from spending. Runway uses spending only, and "At today's pace" shows how long money lasts with income continuing. Investment growth is separated from money put in. Fixes: dates follow the device's own time zone instead of UTC (the wrong month could show in the evening); periods that start mid-month are averaged over the time they cover, not the number of calendar months touched; opening balances no longer count as income. Balances are added up from transactions, which loads faster, then checked against Actual. No external requests: the font is embedded and Chart.js is no longer used. Income v expense replaces the Spending Trends tab. Upgrade with `upgrade-to-2.0.py`, which keeps your CONFIG block.
- **1.4.0** -- Security lockdown. `patch-nginx-lockdown.py` adds a password prompt (HTTP basic auth) over the dashboard, `/api/`, `/upload/` and `/config/`, makes the proxied API read-only (GET only, plus the `run-query` POST the dashboard needs) and refuses `/export`, so a device that can reach the dashboard can no longer modify or download the budget. Chart.js is now served from the dashboard's own `vendor/` folder with a Subresource Integrity hash instead of a public CDN.
- **1.3.6** -- Documentation fixes: licence section now matches the AGPL-3.0 LICENSE file, duplicate 1.2.4 entry removed, tier-storage limitation updated for 1.3.1, and `setup.sh` no longer tells you to rename downloads (obsolete since 1.2.0). No code changes.
- **1.3.5** -- "History only" can be set on mortgage and home-value accounts. A paid-off, closed mortgage stays in net-worth history for the months it was real but no longer counts toward today's net worth. Includes `patch-mortgage-history-only.py`.
- **1.3.4** -- Home value and mortgage can each span several accounts (e.g. after switching lenders the paid-off mortgage sits beside the new one); balances and net-worth history are summed across every account with the role. Income v Expense outlier highlighting now compares magnitudes, so it also works on negated expense rows. Footer version string brought up to date. Includes `patch-multi-mortgage.py`.
- **1.3.3** -- Fix double minus signs in the Income v Expense table. Expense magnitudes are now negated into the number formatter rather than having a sign prepended, so a category with a net inflow (a withdrawal exceeding that month's contributions) displays as $17 instead of --$17. Includes `patch-expense-sign-fix.py`.
- **1.3.2** -- Transfers are never counted as income. Money returning from an off-budget account (a TFSA withdrawal, a HELOC draw) now nets against the category it was contributed under instead of inflating income. Includes `patch-transfer-income-fix.py`.
- **1.3.1** -- Tier assignments are stored on the server (`config/tiers.json` via nginx WebDAV PUT) instead of only in browser localStorage, so they are shared across devices and survive clearing site data. localStorage is kept as an offline cache; a failed server save is reported rather than silently succeeding. Includes `patch-tier-sync.py` and `patch-nginx-tiersync.py`.
- **1.3.0** -- Web upload: dashboard "Import QFX" button uploads statements via nginx WebDAV PUT into the webroot's `upload/` folder; the importer collects them into the inbox each run (`UPLOAD_DIR`, set to None to disable). Includes `patch-nginx-upload.py` and `patch-dashboard-upload.py` to apply the change to an existing install. Uploads are restricted to `.qfx`/`.ofx`, capped at 20 MB, and cannot be downloaded back over HTTP.
- **1.2.4** -- Audit correctly ignores transactions supplied by a different export batch of the same bank (exporters such as TD embed the export window in the transaction id), and never reports a lone Actual Budget row as a duplicate. Fixes false positives when a file's date range abuts an earlier import.
- **1.2.3** -- Skip zero-amount informational transactions (e.g. RBC line-of-credit interest notices, where the figure sits in the memo and the real charge is debited elsewhere); configurable via `SKIP_ZERO_AMOUNT`, and skipped rows are logged with their memo. Audit: partial handling of rows imported from a different file — when auditing a file whose range abuts an earlier import, rows supplied by that earlier file may still be listed; check the `imported_id` before deleting.

- **1.2.2** -- Import reliability release: count-aware (date, amount) pre-import dedup, immune to banks that regenerate FITIDs between downloads (observed with RBC); read-only `--audit` duplicate report with payee names; tombstone-aware retry (Actual Budget silently drops re-imports of deleted FITIDs); transfer-linked rows recognised on date-shifted legs in both import and audit.

- **1.2.0** -- QFX importer v2: files are routed by the account number embedded in the file (`<ACCTID>`) instead of filename conventions -- no more renaming downloads. Multi-account files (several statement blocks in one QFX) are split and imported to each mapped account. New `--inspect` mode prints the account ids in a file with suggested map lines. `.ofx` extension also accepted. Account numbers are masked in logs and emails.

- **1.1.0** -- Light/dark theme toggle; complete-month period presets (partial current month no longer skews averages); off-budget accounts selectable in the account filter (drives net worth views; income/expense stays on-budget); "history only" flag extended to all tiers (closed chequing/margin/TFSA accounts stay in net-worth history, auto-defaulted for closed accounts); visual refresh; version shown in footer.
- **1.0.0** -- Initial public release: dashboard (Overview, Income v Expense, Net Worth, Spending Trends, liquidity runway, tier configurator) + QFX auto-importer + setup script.

## Known limitations

- **Net worth history reconstruction** walks forward through your transaction history from the earliest record. If an account has incomplete history (e.g. you started tracking it partway through, with no opening-balance transaction), its contribution to net worth will show as $0 until its first recorded transaction, even if you held a real balance before that. Workaround: ensure every account has an opening-balance transaction dated at when you started tracking it. Exception: the home-value account is anchored to its live balance, so it degrades to a flat (current) value for months before its first transaction rather than $0 -- reconcile adjustments to it (e.g. revaluing your home) step the history at the date they were recorded.
- **`actual-http-api`'s `run-query` endpoint silently ignores date-range filters** (`$gte`/`$lte` on the `date` field) in the version this was built against. The dashboard works around this by fetching all transactions once (unfiltered) and doing date filtering client-side -- this is actually faster anyway, but means initial load fetches your entire transaction history regardless of the period you have selected.
- Tier assignments are shared across devices through `config/tiers.json` on the server (since 1.3.1). If the nginx WebDAV location for it is not configured, they fall back to per-browser localStorage; use the panel's Export/Import to move them between devices in that case.
- No mobile app -- it's a responsive web page, tested on Safari iOS and Chrome Android down to about 375px width.

---

## Tech stack

- Vanilla JavaScript, no build step, no framework
- Charts are plain HTML, CSS and SVG, no chart library (since 2.0.0)
- [Hanken Grotesk](https://github.com/marcologous/hanken-grotesk) typeface, embedded, under the SIL Open Font License 1.1
- [`actual-http-api`](https://github.com/jhonderson/actual-http-api) as the only backend dependency beyond Actual Budget itself

---

## License

GNU AGPL-3.0 -- see [LICENSE](LICENSE). You may use, modify and share it; if you run a modified version as a network service, you must make your source available under the same licence. Pull requests are welcome.
