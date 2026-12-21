# LupaCasa

[![CI](https://github.com/MarnickSeidel/LupaCasa/actions/workflows/ci.yml/badge.svg)](https://github.com/MarnickSeidel/LupaCasa/actions/workflows/ci.yml)

Colombian property portals show asking prices but no context. A buyer in Pereira can't easily tell if 450M COP for a 70 m² apartment is fair, cheap or optimistic, and there is no public data on closed sales. LupaCasa collects listings from Finca Raíz every month and compares each asking price per m² with similar listings in the same area. It is for buyers and small investors who want a quick sense of whether an asking price is in line with the market.

All numbers are **asking prices**, not appraisals or closed sales.

## Status

In development, not public yet. No users, traffic or revenue.

What works today:
- Monthly data pipeline on GitHub Actions: about 95,000 listings across 17 cities (as of 2026-12).
- Next.js app (Spanish/English): listing explorer, zone pages, price-per-m² trends, a heatmap, price drops and "opportunities" (listings priced below comparable ones).
- Analyze a single listing by pasting a Finca Raíz or Metrocuadrado URL.
- Weekly encrypted database backups.

## Architecture

```mermaid
flowchart LR
  subgraph GA["GitHub Actions (monthly cron)"]
    S["Python scraper<br/>HTTP + __NEXT_DATA__"]
    M["Maintenance<br/>deal scoring, zone aggregates,<br/>shrink + archive old listings"]
    RV["LLM listing review<br/>top 10 per city"]
    A["Claude agent<br/>reviews logs per runbook"]
  end
  FR["Finca Raíz<br/>listing pages"] --> S
  S -->|"parse, resolve barrio,<br/>fingerprint diff, upsert"| DB[("PostgreSQL<br/>Supabase")]
  M <--> DB
  DB --> RV
  RV -->|"proposals"| P[("listing_reviews<br/>pending")]
  P -->|"human approves"| DB
  DB --> W["Next.js 14 app<br/>Prisma"]
  U["Pasted listing URL"] -->|"analyze-url"| W
  A --> R["GitHub issue<br/>run report"]
```

| Path | What it is |
|------|------------|
| `scraper/` | Python scraper and the monthly maintenance jobs. `scrape.py` extracts, `parse_fields.py` and `neighborhood_resolver.py` transform, `db.py` loads. |
| `scraper/listing_review/`, `review_top_listings.py`, `apply_reviews.py` | LLM review agent for top-scored listings, approval CLI, evaluation |
| `scraper/deal_engine.py`, `web/lib/dealEngine.ts` | Deal scoring (Python for the batch job, TypeScript for on-demand analysis, kept aligned) |
| `web/` | Next.js App Router, Prisma, Tailwind. Public pages and API routes. |
| `web/data/neighborhoods/` | Barrio catalogs, shared by the web app and the scraper |
| `.github/workflows/` | CI, monthly scrape, weekly backup, manual DB maintenance |

## How AI is used

**In the data: a listing review agent.** Deterministic scoring has a blind spot: data errors look like bargains. A terrace counted as built area, a missing zero or a rental posted as a sale lands at the top of "Opportunities". After each monthly scrape, an agent reviews the top 10 listings per city ([`docs/LISTING_REVIEW.md`](docs/LISTING_REVIEW.md)):
- Code first computes the facts it can calculate exactly: price against the city median, distance from the barrio, terrace size written in the text, keywords.
- The agent reads the Spanish listing and decides which read-only tools it needs (comparables, price history, possible duplicates). It answers with structured output: verdict, reason from a fixed list, verbatim evidence, and an optional area correction.
- Code checks that answer. A quote must really appear in the listing, and `exclude` needs a verified quote or a matching signal; otherwise it is downgraded. The model never writes SQL and never sees seller contact details.
- It **proposes, a human approves** (`apply_reviews.py`, or the *Listing review* workflow). Approved items are excluded from deals or get their area corrected; nothing is deleted.
- Labeled cases measure precision, recall and reason accuracy (`eval_listing_review.py`). Your approve/reject decisions grow the labeled set.

**In operations: a scheduled log-review agent.** The monthly workflow (`.github/workflows/monthly-scrape.yml`) runs the scrape as plain, deterministic steps: pick cities due for a refresh, run a 20-listing smoke test, scrape one city at a time, then run maintenance. Its last step starts Claude (Sonnet, via `anthropics/claude-code-action`), which follows a written runbook, [`docs/SCRAPER_AUTOMATION.md`](docs/SCRAPER_AUTOMATION.md):
- It reads the run logs and compares before/after counts.
- It sorts each city into done, blocked (403/429), guarded or failed.
- It writes the step summary and opens a GitHub issue with the report and any fixes needed.
- It also runs when the pipeline fails early (database unavailable, crash before scraping), so a broken run is always reported.

The agent can't change the system:
- The runbook forbids scraping, editing code, committing or opening PRs.
- Its tools are limited to `Bash`, `Read`, `Write`, `Glob` and `Grep`, with a 60-turn cap.
- Secrets must never appear in its output.

Any fix it proposes goes through a human and CI.

**In development: agents with written context.** I build with Claude Code and Cursor, steered by:
- [`AGENTS.md`](AGENTS.md): architecture, invariants ("do not fight these"), high-impact files, what not to do.
- [`.cursor/rules/`](.cursor/rules/): web, API and component conventions. `CLAUDE.md` imports them.
- Runbooks in [`docs/`](docs/) for the scrape, email digests and the roadmap.

Agent-written changes are reviewed by me, and CI must pass (ESLint, `tsc --noEmit`, `next build` against a throwaway Postgres, pytest including an end-to-end test of the review flow) before they land on `main`.

**Not AI:** price scoring and anything with one known fix (waking a paused database, retries) are deterministic. See the next section.

## Key decisions and trade-offs

- **LLM where reading is needed, code everywhere else.** The review agent only handles what code can't: reading a description and spotting that it contradicts the numbers. Its output is constrained and checked, and it only proposes changes. Cost stays small: a small model, about 170 listings a month, and only new or changed listings.
- **Deterministic scoring, not an LLM.** A listing is compared with a pool of comparables (same city, barrio or zone, property type, estrato, construction state, size band). The score comes with a confidence level and reasons. Price judgments need to be reproducible and explainable, and cost nothing per listing. In 2026-12 I found that the results depended on the database's row order, so two identical runs could disagree. I fixed it by sorting the pool.
- **Monthly batch, not continuous scraping.** Asking prices move slowly, a monthly run is polite to the source, and the whole pipeline fits in free GitHub Actions minutes. Runs are resumable: the cron fires on days 1–4 and only scrapes cities that are due.
- **Never deactivate on partial data.** If any page fails to fetch, or fewer than 70% of a city's active listings were seen, the run skips marking unseen listings inactive. A blocked scrape must not wipe a city off the site.
- **Supabase Free plan, with its limits designed in.** Managed Postgres at 0 cost, with backups handled by a workflow. Free projects pause after a week of low activity, so a keep-alive pings the database and API every 3 days. If the project is paused anyway, the pipeline restores it through the Supabase Management API before scraping. That's a plain script, because a known failure with one safe fix doesn't need an LLM. The 0.5 GB limit drives the data lifecycle: old inactive listings lose their detail fields after 14 days, and after 90 days they move to a slim `listing_market_facts` table that keeps trends intact.
- **2026-12 database bloat fix.** The database reached 667 MB (133% of the limit). The scraper already skipped unchanged listings by content fingerprint. The real churn was the deal refresh rewriting every active row each run, multiplied by 27 indexes. Updates are now conditional (`IS DISTINCT FROM`), and a gated `VACUUM FULL` workflow brought the database to 292 MB, with a verified backup taken first. Moving the "last seen" timestamp to its own table is next (see below).
- **Backups encrypted because the repo is public.** Anyone signed in to GitHub can download Actions artifacts, so the weekly `pg_dump` is encrypted with `age` before upload, and the workflow refuses to run without a key.

## Run it locally

Needs Docker, Node 20+ and Python 3.11+.

```bash
# 1. Database
docker compose up -d postgres          # Postgres 16 on localhost:5433

# 2. Web app
cp web/.env.example web/.env           # point DATABASE_URL / DIRECT_URL at localhost:5433
cd web && npm install && npm run prisma:migrate && npm run dev   # http://localhost:3000

# 3. Scraper (small Pereira run)
cp scraper/.env.example scraper/.env   # same database
cd scraper && python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
MAX_LISTINGS_PER_RUN=50 python scrape.py
python refresh_derived_data.py         # deal scores + zone aggregates
```

All environment variables are listed in [`web/.env.example`](web/.env.example) and [`scraper/.env.example`](scraper/.env.example). More detail: [`web/README.md`](web/README.md).

## What I'd do next

1. Grow the review agent's evaluation set from real approve/reject decisions. Once precision is proven for a reason (for example the terrace correction), apply that kind automatically.
2. Move `last_seen_at` / `times_seen` to a narrow `listing_seen` table. That stops the monthly rewrite of every unchanged listing, which is the remaining source of database growth.
3. Drop unused indexes and slim the JSON columns (`facilities`, `quality_flags`, `technical_sheet`), based on the index-usage report.
4. Run the Playwright smoke test in CI against a seeded database.
5. Before going public: rate limiting that works across instances, error tracking and privacy-respecting analytics.
6. A second listing source, so comparables don't depend on one portal.

## Responsible use

The scraper uses plain HTTP with randomized delays, checks `robots.txt` before fetching, and stops the run when a city is blocked. Use of scraped data is subject to the source site's terms and local law.
