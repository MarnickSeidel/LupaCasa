# Listing review agent

**Problem.** The deal score ranks listings by how far their asking price per m² sits below comparable listings. Data errors push listings to the top of that ranking: a terrace counted as built area, a missing zero, a rental posted as a sale, a project's "desde" price. So "Opportunities" is exactly where bad data collects. Deterministic rules catch some of it (`terrace_heavy_flag`, `area_mismatch_flag`). The rest needs someone to read the description and notice that it contradicts the numbers.

**Approach.** After each monthly scrape, an LLM agent reviews the top 10 listings per city by deal score (about 170 a month). It **proposes**; a human **approves**.

```mermaid
flowchart LR
  T["Top 10 per city<br/>by deal score"] --> D["Deterministic signals<br/>price vs median, distance to barrio,<br/>keywords, terrace in text"]
  D --> A["Agent loop<br/>tools: comparables,<br/>price history, duplicates"]
  A --> V["Validation in code<br/>fixed reasons, quote must exist,<br/>exclude needs evidence"]
  V --> R[("listing_reviews<br/>pending")]
  R -->|"approve / reject"| H["Human"]
  H -->|"exclude or fix area"| L[("listings")]
```

## How it works

1. **Selection** (`listing_review/data.py`). The top N per city by `deal_score`, active, not excluded. Listings already reviewed in their current version (same `source_fingerprint`) are skipped, so a monthly run only pays for new or changed listings.
2. **Deterministic signals** (`listing_review/signals.py`). Code computes the facts it can calculate exactly and hands them to the model as facts:
   - price/m² against the city median for the property type
   - distance from the barrio's typical coordinates, and placeholder coordinates shared by many listings
   - terrace share of the area, and a terrace area written in the text
   - keywords: rental, "desde", project, exchange (permuta), sold
   - possible duplicates
3. **Agent loop** (`listing_review/agent.py`). One loop per listing, at most 5 steps. The model gets three read-only tools (`get_comparables`, `get_price_history`, `find_possible_duplicates`) and must finish with `submit_review`. If it doesn't, a final call forces `submit_review`. The tools run fixed SQL queries, so the model never writes SQL. Seller names and contact details are never loaded.
4. **Validation** (`listing_review/schema.py`). The model's answer is checked in code before it is stored:
   - The reason must come from a fixed list.
   - A quote marked as listing text must really appear in that text.
   - `exclude` needs a verified quote or a deterministic signal of the matching kind. Otherwise it is downgraded to `suspect`.
   - Corrections are only accepted for area fields, with sane values.
5. **Storage.** Results go to `listing_reviews`, together with the signals and a snapshot of what the model saw. `ok` results are stored as `no_action`. `suspect` and `exclude` become `pending`.
6. **Approval** (`apply_reviews.py`, or Actions → *Listing review* → approve/reject). Approving applies the area correction and recomputes price/m², or sets `excluded_from_deals`, which hides the listing from Opportunities and from comparable pools without deleting it. Deal scores for the affected city are then refreshed.

## Design choices

- **The agent proposes, a human approves.** A wrong exclusion silently removes a real bargain. Auto-apply only makes sense once the evaluation shows high precision for a given reason.
- **Code computes, the LLM reads.** Ratios and distances are cheap and exact in code. The model's job is reading Spanish text and spotting contradictions.
- **Evidence is checked, not trusted.** A quote the model invents is caught by a substring match and the verdict is downgraded.
- **Cost guards.** A small model by default (`REVIEW_MODEL`), only new or changed listings, a 250-listing cap per run, and tokens logged per review.
- **Learning loop.** When the same error keeps coming back (as the terrace one did), it becomes a deterministic rule in the parser. The LLM finds a pattern once, and code fixes it from then on.
- **Corrections can be overwritten.** A correction is overwritten if the portal changes the listing (new fingerprint). The changed listing is then reviewed again.

## Evaluation

`python eval_listing_review.py` runs the agent on labeled cases without a database, and reports:
- **precision:** of the listings it flagged, how many were really wrong
- **recall:** of the really wrong listings, how many it flagged
- **reason accuracy**

- `listing_review/eval/cases.jsonl`: 16 synthetic cases written from error patterns seen in real data. Ten should be flagged: a terrace in the built area, a missing zero, a rental, a "desde" price, a lot listed as a house, a wrong location, a duplicate, an area typo, a sold listing, an exchange-only listing. Six are traps that should pass: a genuine urgent sale, a small balcony, a cheap old house, a terrace correctly excluded from the built area, "desde" used for a distance, and a low price backed by comparables.
- `export_review_labels.py` turns your approve/reject decisions into `real_cases.jsonl`, which is git-ignored because it contains real listing text. The evaluation set grows with every decision.
- CI runs the unit tests, an end-to-end test against a throwaway Postgres, and the evaluation harness with a stand-in model, so no API key is needed. The real evaluation needs `ANTHROPIC_API_KEY`: run it from Actions → *Listing review* → `eval`, or locally. Use `--min-precision` / `--min-recall` to gate a prompt change.

## Run it

```bash
cd scraper
python review_top_listings.py --city Pereira --per-city 5 --dry-run   # look, store nothing
python review_top_listings.py                                        # top 10 per city
python apply_reviews.py list
python apply_reviews.py approve 3f9a1c2b
python eval_listing_review.py --out eval.json
```

Needs `DATABASE_URL` and `ANTHROPIC_API_KEY`. Without the key, the monthly step prints `REVIEW_SKIPPED` and the pipeline carries on.
