# Music Gear Decision System

I buy and repair music gear, and the difficult part is rarely finding a cheap listing. It is deciding whether the listing is the exact product, whether the described fault is repairable, and whether any margin remains after fees, shipping, labor, and a failed repair.

This Python project turns that process into a repeatable review pipeline. It monitors Reverb, eBay, and configured public sources; normalizes each listing; estimates a conservative exit price; models repair success and failure; and sends the strongest candidates to a private ntfy topic.

It is a decision aid, not an automatic purchasing bot. Nothing in the repository places an order.

```mermaid
flowchart LR
    A["Marketplace adapters"] --> B["Product + condition gate"]
    B --> C["Conservative valuation"]
    C --> D["Repair outcome model"]
    D --> E["Evidence + margin checks"]
    E --> F["Review alert"]
    E --> G["Outcome history"]
```

## Why I built it

Used-gear listings mix together complete products, accessories, single speakers from a pair, empty boxes, and broken units. A low asking price is meaningless until the product and quantity are clear. Repair listings add another branch: a cheap external power-supply fault and an unavailable custom DSP are not comparable risks.

The system therefore answers four questions in order:

1. Is this the exact product and a complete unit?
2. What is a conservative fast-sale value supported by current evidence?
3. What happens financially if the repair succeeds, and if it fails?
4. Is the remaining margin large enough for the uncertainty and time involved?

## Current behavior

- Searches 251 configured models and symptom queries across fast, discovery, and repair lanes.
- Maps Reverb listings to canonical products and cross-checks active inventory across markets.
- Keeps active asking prices separate from transaction evidence.
- Rejects cross-category and incomplete-product matches before valuation.
- Detects seller-reported faults with a hand-tuned taxonomy and estimates parts, bench time, repair probability, and salvage.
- Calculates separate eBay, Reverb, and local-sale exits after platform-specific fees and shipping.
- Stores listing outcomes, offer results, completed flips, and forecast error for later calibration.
- Sends `BUY NOW`, `OFFER`, and `VERIFY` candidates to separate review paths.
- Produces per-scan diagnostics showing rejection reasons and near misses.

## Decision model

For repair candidates, the ranking is based on both possible outcomes:

```text
expected profit = P(success) × repaired profit
                + P(failure) × salvage profit
```

The alert keeps cash profit, labor-adjusted profit, failed-repair downside, estimated bench hours, and valuation evidence visible. A capped repair estimate or ambiguous product can never receive the strongest action tier.

The valuation stage exposes three different numbers instead of one optimistic resale estimate:

- `market_value`: a patient-sale reference
- `fast_sale_value`: the basis for offer and purchase math
- `liquidation_value`: the downside reference if the item needs to move quickly

When only active listings are available, the fast-sale and liquidation estimates receive additional haircuts. Cross-market disagreement uses the lower estimate.

## Repair model

`repair_costs.py` works from seller symptoms rather than pretending to diagnose a board remotely. It recognizes faults such as no power, no audio, bad controls or jacks, corrosion, display failures, transport faults, and units that will not boot.

Each estimate includes:

- likely parts and diagnostic spend
- expected bench time
- repair difficulty and parts availability
- a bounded probability of success
- salvage value after an unsuccessful attempt
- the source and confidence of the estimate

The cost table is meant to be recalibrated from actual repairs recorded through `store.log_purchase(...)` and `store.close_flip(...)`.

## Optional Gemini classifier

The deterministic keyword engine handles known seller language. If `GEMINI_API_KEY` is configured, `llm_faults.py` can classify ambiguous product identity and fault descriptions from listing text and the primary image.

Gemini is used only as a cached classification sensor. The local repair table still supplies costs, the normal eligibility gates still apply, and an API failure falls back to the keyword engine. This keeps the economics reproducible while making unusual seller phrasing easier to review.

## Evidence score

The decision engine scores evidence separately from profit:

| Input | Points |
|---|---:|
| Product match | 20 |
| Effective active-market sample | 15 |
| Price dispersion | 15 |
| Cross-market agreement | 15 |
| Listing freshness | 10 |
| Independent advisor agreement | 10 |
| Measured liquidity | 15 |

Availability is not treated as liquidity. The database needs at least three complete snapshots across seven days before estimating an observed exit rate, and a disappeared listing is not labeled as a sale.

## Setup

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

Add only the credentials for the sources you intend to use. Start with dry-run notifications and a low purchase cap while checking the output.

## Run

```bash
python main.py --once                       # one monitor pass
python main.py                              # continuous polling
python scan_deals.py --lane fast --deep     # liquid exact models
python scan_deals.py --lane discovery       # broad and long-tail search
python scan_deals.py --lane repair --deep   # symptom-driven repair search
python scan_deals.py --list-targets         # inspect configured models
```

Manual listing intake is also supported. It accepts facts copied from a native marketplace alert and runs them through the same valuation and repair logic without fetching the marketplace page.

## Tests

```bash
.venv/bin/python -m pytest -q
```

Current verification: **192 tests passed**.

The suite covers product matching, repair estimates, expected-value decisions, fees, marketplace normalization, liquidity history, source failures, and database behavior.

## Repository map

| File | Responsibility |
|---|---|
| `main.py` | Monitor loop and scheduling |
| `scan_deals.py` | One-shot research, ranking, and diagnostics |
| `decision.py` | Action tiers, repair EV, evidence, and maximum purchase price |
| `valuation.py` | Product matching and conservative market estimates |
| `repair_costs.py` | Symptom taxonomy and repair-outcome estimates |
| `entity_classifier.py` | Complete unit, pair, bundle, component, and accessory gate |
| `reverb_client.py` | Reverb listings and canonical product mapping |
| `ebay_browse.py` | eBay Browse API adapter |
| `web_sources.py` | Rate-limited JSON-LD, RSS, and configured CSS sources |
| `llm_faults.py` | Optional cached Gemini classifier |
| `store.py` | SQLite deduplication, observations, offers, and flip outcomes |
| `notifier.py` | ntfy review notifications |

Marketplace support and access constraints are documented in [`MARKETPLACES.md`](MARKETPLACES.md). The public-source adapter honors `robots.txt`, rate-limits requests, and does not bypass logins, CAPTCHAs, or access controls.

## Limits

The output is only as good as the listing, market evidence, and repair assumptions. Returns, taxes, shipping damage, hidden faults, withdrawn listings, and changing platform fees can erase a modeled margin. Every candidate still needs manual inspection before money changes hands.
