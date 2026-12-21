# Monthly scrape — runbook for Claude (GitHub Actions)

This file is the **instruction set** for Claude Code when it runs inside `.github/workflows/monthly-scrape.yml`. If you are Claude: read this whole file, then follow §4 in order.

---

## 1. What the job is

LupaCasa (`web/`, Next.js) shows Colombian residential **listing asking prices** from [Finca Raíz](https://www.fincaraiz.com.co). The Python scraper in `scraper/` reads Finca Raíz listing pages (plain HTTP + the page's `__NEXT_DATA__` JSON, no browser) and writes rows into the production **PostgreSQL database on Supabase**. The website reads that same database.

Each month every city in `CITIES` (`scraper/run_all_cities_venta_refresh.py`) is re-scraped for all *venta* property types. When a city **finishes**, listings that weren't seen are marked inactive and a monthly price snapshot is saved, **unless the deactivation guard trips**: if any page of any property type failed to fetch (403/429/5xx/timeout/missing `__NEXT_DATA__`; `scrape.py` exits 3), or fewer than 70% (`MIN_SEEN_RATIO`) of the city's active listings were seen, the city logs `>>> <City>: SKIPPED_DEACTIVATION (<reason>)` and nothing is deactivated or snapshotted. New and changed listings are still saved. Afterwards, deal scores and the `zone_list_aggregates` materialized view are refreshed, old inactive rows are shrunk, and listings inactive for over 90 days are archived.

---

## 2. How the workflow works

The **workflow does the scraping**. **Claude runs last** to review the logs, fix problems, and report.

| Step | What it does | Output in `.scrape-logs/` (env `LOG`) |
|------|--------------|----------------------------------------|
| Find cities due | `scraper/cities_due.py`: cities not refreshed in the last 7 days. If none are due, everything else is skipped. | `cities_due.txt` |
| Record before numbers | Listing counts per city | `before.txt` |
| Smoke test | Scrapes 20 Pereira apartments (no deactivation) | `smoke.log`; `SMOKE_OK` / `SMOKE_FAILED` in `status.txt` |
| Scrape due cities | One city at a time. Stops if a city looks blocked (≥4 of its 8 property types fail on page 1). Won't start a new city after 3.5 h. | `<city>.log`; `START` / `DONE` / `GUARDED` / `BLOCKED` / `TIME_UP` / `ALL_DONE` in `status.txt` |
| Maintenance | `refresh_derived_data.py --soft-shrink`, then `archive_inactive_listings.py --apply --days 90` | `maintenance.log` |
| **Claude reviews and reports** | §4 below | report + GitHub issue |

Schedule: `0 6 1-4 * *` (days 1–4, 06:00 UTC). Cities that didn't finish are due again the next day. Manual run: **Actions → Monthly scrape (Claude) → Run workflow** (`stale_days` `0` = every city).

Env available to Claude: `DATABASE_URL` (secret), `LOG`, `GH_TOKEN` (for `gh issue create`), `GITHUB_STEP_SUMMARY`, `GITHUB_WORKSPACE`, `GITHUB_REPOSITORY`. Python deps are installed; use `python`.

### One-time setup (repo owner)

1. Repo secrets (**Settings → Secrets and variables → Actions**):
   - `DATABASE_URL`: Supabase **Session pooler** URI (`postgresql://postgres.<ref>:<password>@aws-0-<region>.pooler.supabase.com:5432/postgres?sslmode=require`). The direct `db.<ref>.supabase.co` host is IPv6-only and fails on GitHub runners.
   - **One** of `CLAUDE_CODE_OAUTH_TOKEN` (Claude Pro/Max, from `claude setup-token`) or `ANTHROPIC_API_KEY` (console.anthropic.com).
2. Workflow, `scraper/cities_due.py`, and this file pushed to `main`.

---

## 3. Hard rules for Claude

- **Never print or write `DATABASE_URL`** (or any secret) into files, the step summary, or the issue.
- **Do not scrape.** Don't run `scrape.py`, `run_all_cities_venta_refresh.py`, or `run_monthly_refresh.py`. The workflow already did that.
- **Do not edit code, commit, push, or open pull requests.** Describe needed fixes in the issue (§6).
- **Do not run `archive_inactive_listings.py --vacuum`.** It locks tables on the live site.
- Read logs with `cat` / `grep` / `tail` via Bash. Write files only inside `$LOG`.
- Data is **listing asking prices**, not appraisals or closed sales. Use that wording in the report.

---

## 4. Steps for Claude

### Step 0 — Did the run get started?

```bash
cat "$LOG/status.txt" 2>/dev/null || echo "NO_STATUS"
cat "$LOG/db.log" 2>/dev/null
```

The database step is automatic: it waits, restores the project if Supabase reports it as **paused**, and waits again. You only report what it did.

- `RESTORED waited=...` in `db.log`, then `DB_OK`: the project was paused and was restored automatically. Continue normally, and mention it in the report.
- `DB_UNAVAILABLE ...`: the database is still down. Nothing was scraped and nothing changed. Skip steps 1–3 and write a **Failed** report. Use `db.log` to say why:
  - `PROJECT_STATUS status=<X>`: Supabase reports the project as `<X>` (for example unhealthy or over quota). The owner must check the Supabase dashboard (Usage and Settings → General) and re-run this workflow once it shows Healthy.
  - `RESTORE_SKIPPED`: the `SUPABASE_ACCESS_TOKEN` secret is not set, so a paused project could not be restored. The owner must restore it in the dashboard (or add the secret) and re-run.
  - `RESTORE_FAILED`: the restore call failed or timed out. Quote the reason; the owner restores it in the dashboard and re-runs.

  To re-run: Actions → Monthly scrape → Run workflow → `stale_days` 7.
- `DB_AUTH_FAILED ...`: the `DATABASE_URL` secret is wrong or the password was reset. Same **Failed** report; the owner must update the secret.
- `NO_STATUS`, or the step log shows a traceback before scraping (for example in `cities_due.py`): the run failed before scraping. Report **Failed** with the last lines of the error from the run log, and say which step failed.
- Otherwise continue with Step 1.

Do not try to restart, restore or reconfigure the database yourself; the workflow already did what is safe to automate.

### Step 1 — Read what happened

```bash
cd "$GITHUB_WORKSPACE/scraper"
cat "$LOG/cities_due.txt" "$LOG/status.txt" "$LOG/before.txt"
tail -n 20 "$LOG/smoke.log"
for f in "$LOG"/*.log; do echo "== $f"; grep -E "^>>> |^Page 1: failed|Traceback|Error" "$f" | tail -n 30; done
tail -n 20 "$LOG/maintenance.log"
```

How to read `status.txt`:

| Line | Meaning |
|------|---------|
| `SMOKE_FAILED` | Nothing was scraped. Look at `smoke.log`: HTTP 403/429/captcha = blocked (nothing was deactivated, nothing to undo); `__NEXT_DATA__ script not found` or a traceback = scraper broken (§6). |
| `DONE <city> fails=N` | City finished. N = property types whose page 1 failed (0 is healthy, 1–3 is worth mentioning). |
| `GUARDED <city>` | The deactivation guard tripped (reason in the city log's `SKIPPED_DEACTIVATION` line). Listings were **not** marked inactive; nothing to undo. Report the reason. If it says "only X of Y seen" with no fetch failures, the scraper may be missing pages: say so in Problems. |
| `START <city>` with no matching `DONE` | City was cut off by the time limit. Harmless (nothing marked inactive); it will be retried tomorrow. |
| `BLOCKED <city>` | ≥4 types failed on page 1, so the remaining cities were not started. The guard should also have logged `SKIPPED_DEACTIVATION` for this city (nothing to undo). Only if it did **not** → §5. |
| `TIME_UP before <city>` | Remaining cities will run tomorrow. Normal. |
| `ALL_DONE` | Every due city finished. |
| `DB_OK attempts=N waited=Ss` | Database was reachable. A long wait means the project was paused or restarting; mention it if `waited` > 60s. |

Also check each finished city's `>>> <City>: marked N listings inactive` line. The guard should prevent mass deactivation, so if N is still more than about **a third** of that city's active count in `before.txt`, something slipped past it: treat the city as blocked (§5) and say so in Problems.

### Step 2 — Fix blocked cities (only if needed)

For each city that needs §5 (rare now), follow it. If you reactivated anything, refresh deal scores again so the reactivated listings are scored:

```bash
cd "$GITHUB_WORKSPACE/scraper" && python -u refresh_derived_data.py
```

If `maintenance.log` shows `refresh_derived_data.py` failed, run the same command once. If it fails again, report it. Listings are fresh, but deal scores and zone pages stay stale until it succeeds.

### Step 3 — After numbers

```bash
cd "$GITHUB_WORKSPACE/scraper"
python - <<'PY'
import os, psycopg2
c = psycopg2.connect(os.environ["DATABASE_URL"]); cur = c.cursor()
cur.execute("SELECT COUNT(*), COUNT(*) FILTER (WHERE is_active) FROM listings")
print("listings total/active:", cur.fetchone())
cur.execute("""SELECT city, COUNT(*) FILTER (WHERE is_active), MAX(last_seen_at)
               FROM listings GROUP BY city ORDER BY 2 DESC LIMIT 25""")
for r in cur.fetchall(): print(r)
c.close()
PY
python cities_due.py --days 7   # cities still left for the next run
```

### Step 4 — Report (always, even if everything failed)

Write `$LOG/report.md` (use a Bash heredoc) in this format:

```markdown
## LupaCasa monthly scrape — <YYYY-MM-DD>
**Result:** Success / Partial / Failed — one sentence why.

| City | Active before | Active after | Marked inactive | Page-1 failures | Status |
|------|---------------|--------------|-----------------|-----------------|--------|
| …    | …             | …            | …               | …               | done / guarded (not deactivated) / blocked / reactivated / cut off / not reached |

- Total listings: before → after. Active: before → after.
- Maintenance: deal refresh ✅/❌, zone aggregates ✅/❌, soft-shrink N rows, archived N rows.
- Cities left for the next run: … (or "none").
- Listing review: N reviewed, N waiting for approval (or "skipped: no API key" / "failed").
- Problems / what the owner must do: …
```

For the listing-review line, read the `REVIEW_SUMMARY` or `REVIEW_SKIPPED` line at the end of `$LOG/review.log`. If `$LOG/review.md` exists, append it to the report under the bullet list (`cat "$LOG/review.md" >> "$LOG/report.md"`). Don't approve or reject proposals yourself: that's the owner's call (Actions → Listing review → approve/reject, or `python apply_reviews.py`).

**Success** = `ALL_DONE`, no blocks, maintenance OK. **Partial** = some cities cut off, guarded, blocked, or not reached. **Failed** = smoke test failed, nothing scraped, or maintenance failed twice.

Publish it:

```bash
cat "$LOG/report.md" >> "$GITHUB_STEP_SUMMARY"
gh issue create --repo "$GITHUB_REPOSITORY" \
  --title "Monthly scrape $(date -u +%F): <Success|Partial|Failed>" \
  --body-file "$LOG/report.md"
```

---

## 5. City wrongly deactivated (fallback, should be rare)

Normally the deactivation guard prevents this. Use this section only when a city was marked inactive en masse **without** a `SKIPPED_DEACTIVATION` line. The DB city name is the third value in the city's `CITIES` tuple (e.g. `bogota` → `Bogota`, `santa-marta` → `Santa Marta`):

```bash
cd "$GITHUB_WORKSPACE/scraper"
python reactivate_listings.py --city "<DB city name>" --lookback-days 40          # dry run: shows count
python reactivate_listings.py --apply --city "<DB city name>" --lookback-days 40
```

`--lookback-days 40` limits it to listings seen in the previous monthly run; the default 90 would also revive listings correctly deactivated in earlier months. The Maintenance step's soft-shrink has already cleared the detail fields of these rows; they come back on the next scrape. Mention this in the report.

Then do Step 2's deal refresh. Mark the result **Partial**. Don't retry the scrape; the next scheduled day retries remaining cities once.

---

## 6. Scraper broken

Signs: `__NEXT_DATA__ script not found`, Python tracebacks in `scrape.py` / `db.py`, or every type returning 0 rows without HTTP errors.

Don't edit code. In the report's "Problems" section, include the failing URL, the error text (no secrets), the file and function that probably need changing, and a suggested fix. Mark the result **Failed**.

---

## 7. Reference

| File | Purpose |
|------|---------|
| `.github/workflows/monthly-scrape.yml` | Schedule, secrets, scrape + maintenance steps, Claude step |
| `scraper/cities_due.py` | Lists city ids not refreshed in N days |
| `scraper/run_all_cities_venta_refresh.py` | `CITIES` list + one-city refresh (`--only <id>`) |
| `scraper/venta_runner_common.py` | Multi-pass per property type; marks inactive + monthly snapshot when a city finishes |
| `scraper/scrape.py` | Scrapes one listing URL |
| `scraper/refresh_derived_data.py` | Deal scores + zone materialized view (+ `--soft-shrink`) |
| `scraper/archive_inactive_listings.py` | Archive inactive > N days to `listing_market_facts` |
| `scraper/reactivate_listings.py` | Undo accidental deactivation |
| `scraper/run_monthly_refresh.py` / `automation_run.sh` | All-in-one manual run (no per-city block guard) |

Per-type caps: 3000 for Casas/Apartamentos, 1000 for other types. Pagination for a type stops after 3 pages without new or changed rows.

### Running by hand on Windows (owner, optional)

`scraper/.env` needs the same Session pooler `DATABASE_URL`.

```powershell
cd C:\FlutterProjects\transparancy\scraper
python -m venv .venv
.\.venv\Scripts\pip.exe install -r requirements.txt
.\.venv\Scripts\python.exe cities_due.py
.\.venv\Scripts\python.exe run_monthly_refresh.py --only pereira
```

## 8. Database size, backups and VACUUM

Free plan limit is 0.5 GB and there are no Supabase backups, so:

- **`db-backup.yml`** — weekly (Sun 07:17 UTC) and manual. `pg_dump` of the `public` schema, verified (size, `listings` table + data in the TOC, row count), encrypted with `age` to the repo variable `BACKUP_AGE_RECIPIENT`, uploaded as an artifact kept 30 days. The repo is public, so the job refuses to run without that public key. Keep the private key (`age-keygen` output) offline.
- **`db-maintenance.yml`** — manual only. Type `VACUUM FULL listings` to confirm. Runs a fresh backup first, then `vacuum (full, verbose, analyze) listings`, with before/after sizes and the index/column report (`scraper/sql/*.sql`) in the run summary. Locks `listings` for a few minutes; shares the `monthly-scrape` concurrency group so it never overlaps a scrape.
- Every scrape prints `WRITE_SUMMARY inserted= updated= rewritten_same_fingerprint= seen_only=`, and the deal refresh prints `DEAL_REFRESH scored= changed= unchanged=`. `seen_only` rows are still a full row rewrite (last_seen_at), see the Phase 4 proposal.
