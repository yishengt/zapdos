# Zapdos — Singapore QSR Queue-Analytics Prospecting

A lead-generation agent that finds **Singapore quick-service-restaurant (QSR) outlets**
likely to benefit from **camera-based queue & service-time analytics**, and scores them
into a ranked, evidence-backed prospect list.

It is built as **two deterministic stages with a single LLM touch-point**, so every
prospect traces back to a real source and the scoring is fully auditable.

---

## What it does

Given a list of QSR brands (McDonald's, KFC, Burger King, Popeyes, Jollibee, Subway,
Shake Shack), it:

1. searches the web for outlet-level operational-pain signals (long queues, slow
   service, crowding),
2. extracts structured, **sourced** evidence from each page,
3. scores each outlet 0–100 on how strong a prospect it is, and
4. emits a ranked CSV of the qualifying outlets.

The bar it holds to: **five well-supported prospects beat hundreds of restaurant names.**
It never guesses an email and never claims a camera exists without a source.

---

## Pipeline

```
        Stage 1 — scrape.py (evidence)                Stage 2 — score.py (ranking)

config.json ─▶ search ─▶ fetch ─▶ LLM extract ─▶ outlets.json ─▶ score ─▶ prospects.csv
(brands,       DDG/      Web-      structured      (sourced        deterministic
 weights)      Tavily    BaseLoader Pydantic        evidence)       arithmetic
```

Two deliberate boundaries:

- **The LLM is not the scraper.** Fetching is plain `requests` + BeautifulSoup (via
  LangChain's `WebBaseLoader`); the LLM only *reads already-fetched text* and returns
  structured fields. It cannot cite a page it never fetched — provenance is guaranteed.
- **Scoring is not the LLM.** `score.py` is pure arithmetic: reproducible, auditable,
  and tunable from `config.json` with no code change.

---

## Output

`prospects.csv` — ten columns, ranked by score:

`Company` · `Outlet` · `Signal detected` · `Evidence and source URL` · `Score` ·
`Estimated ROI angle` · `Relevant buyer and title` · `LinkedIn URL` ·
`Publicly verified email, or "not found"` · `Personalized outreach message`

---

## Scoring formula

Six signals, each normalized to **0–1**, combined as a weighted sum scaled to **0–100**.
All weights and lookup tables live in [`config.json`](config.json).

| Signal | Weight | 0–1 mapping |
|---|---|---|
| **queue_signal** | 0.35 | `strong 1.0 · moderate 0.6 · weak 0.3 · none/missing 0` |
| **footfall_venue** | 0.20 | `airport 1.0 · MRT-interchange 0.85 · mall 0.8 · CBD/tourist 0.7 · heartland 0.4 · other 0.3` |
| **operator_scale** | 0.15 | outlets run by operator: `≥100 →1.0 · ≥50 →0.8 · ≥20 →0.6 · ≥5 →0.4 · else 0.2` |
| **review_volume** | 0.15 | `log10(n) / log10(3000)`, capped at 1 |
| **hours** | 0.10 | `24h 1.0 · late 0.6 · standard/missing 0` |
| **camera_infra** | 0.05 | `1.0` only with sourced camera evidence, else `0` |

```
score      = 100 × Σ (weightᵢ × signalᵢ)
qualified  = score ≥ 60
```

Weights sum to 1.0 and every signal is 0–1, so the total is bounded 0–100 and reads like
"% of an ideal prospect."

**Two rules baked into the math:**

- **Review volume is log-scaled** (saturating at 3,000) so raw counts spanning three
  orders of magnitude can't swamp the other signals — crossing from *quiet* to *busy*
  matters far more than *busy* to *very busy*.
- **A missing signal contributes 0, never a guessed middle.** Gaps *depress* the score,
  so an outlet you know little about cannot accidentally qualify. This is the evidence
  discipline expressed as arithmetic.

**Worked example — McDonald's, Jewel Changi Airport (scores 95.0):**

```
queue strong    0.35 × 1.00 = 0.350
airport         0.20 × 1.00 = 0.200
135 outlets     0.15 × 1.00 = 0.150
4,200 reviews   0.15 × 1.00 = 0.150   (log10(4200)/log10(3000)=1.04 → capped 1.0)
24h             0.10 × 1.00 = 0.100
no camera       0.05 × 0.00 = 0.000
                          Σ = 0.950  × 100 = 95.0  → qualified
```

**Why these beat an ordinary restaurant lead:** a pleasant, low-traffic café with no
queue complaints scores near zero — *no queue signal (0)* and *standard hours (0)* alone
strip 0.45 of the possible score. The formula only rewards the buying signals the product
actually needs, so what surfaces is not "a restaurant" but "a busy, multi-outlet operator
with a documented queue problem."

---

## Install & run

```bash
python3 -m pip install -r requirements.txt
```

Stage 1 uses Claude for extraction (via `langchain-anthropic`); install it and set a key:

```bash
python3 -m pip install -U langchain-anthropic
export ANTHROPIC_API_KEY=sk-ant-...      # model defaults to claude-sonnet-5
```

**Dry run** — search + fetch only, no LLM or API key:

```bash
python3 scrape.py --dry-run --limit 4
```

**Full run** — scrape evidence, then score:

```bash
python3 scrape.py --config config.json --out outlets.json --limit 8
python3 score.py  --config config.json --outlets outlets.json --out prospects.csv
```

`prospects.csv` is written and a ranked summary is printed to the terminal.

---

## Configuration

Everything tunable is in [`config.json`](config.json): `target_brands`, the scoring
`weights`, `qualify_threshold`, the venue / hours / operator lookup maps, and
`review_volume_saturation`. Change a value and re-run — the math re-derives with no code
change.

---

## Running daily at scale (20 qualified/day, no repeats)

The demo runs on demand. A production daily version keeps the same two stages and adds
three pieces (design; the config carries a `dedup.window_days` placeholder):

1. **A dedup / state store** (e.g. Postgres) keyed on `(brand, specific outlet)`, holding
   the last date each outlet was surfaced plus a fingerprint of the evidence that
   triggered it.
2. **Delta detection** — before emitting an already-seen outlet, check whether the new
   evidence is *materially different* (a new complaint, a jump in review volume) rather
   than the same review resurfacing. Only genuinely new signal re-qualifies it.
3. **A scheduler** (cron / a scheduled cloud job) that runs the pipeline, applies the
   dedup gate, and pushes the day's qualified batch onward (CRM or a digest).

That is the mechanism behind "20 qualified prospects a day without repeating recent
results."

> **Compliance note:** this targets Singapore, so outreach is subject to the **PDPA**.
> Keep a human-approval checkpoint before any message sends — that is a legal gate, not
> just an engineering one.

---

## Project status

Honest state of the build:

| Area | Status |
|---|---|
| Deterministic scoring engine (`score.py`) | ✅ built, verified |
| Evidence scraper: search → fetch → LLM extract (`scrape.py`) | ✅ built |
| Evidence discipline (no guessed emails / unevidenced cameras) | ✅ enforced in code |
| Config-driven weights + CSV output | ✅ built |
| Signals the scraper fills: queue, venue, hours, camera | ⚠️ 4 of 6 |
| `review_count` + `operator_outlet_count` (→ `review_volume`, `operator_scale`) | ❌ not extracted; needs a data source (Places API / enrichment) |
| Contact enrichment: Company, buyer/title, LinkedIn, verified email | ❌ not built (columns read "not found") |
| ROI angle + personalized outreach generation | ❌ not built |
| Dedup / daily-run store | ❌ design only (`dedup.window_days` stub) |
| JS-rendered review sites (Google/Maps) | ⚠️ static fetch can't read them — use a JS loader or the Places API |

---

## Design standards

- **Never guess an email.** The extractor doesn't touch contacts at all; absent a
  verified public address the field is `"not found"`.
- **Never claim a camera without evidence.** `camera_infra` scores only when
  `camera_evidence` (carrying a source URL) is present.
- **Every prospect has outlet-specific evidence** with a source URL — no brand-level
  hand-waving.
- **Deterministic, auditable scoring** — plain arithmetic, no LLM judgment in the score.

---

## Repo layout

```
config.json       tunable weights, maps, target brands
scrape.py         Stage 1 — LangChain evidence gatherer  → outlets.json
score.py          Stage 2 — deterministic scorer         → prospects.csv
requirements.txt  dependencies
README.md         this file
```

`outlets.json` and `prospects.csv` are generated outputs (git-ignored).
