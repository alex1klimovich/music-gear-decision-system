"""Liquidity evidence derived from sales or longitudinal inventory turnover.

Availability is supply. It is never used as a proxy for demand. When sold-event
data is unavailable, repeated complete inventory snapshots can provide a weaker
"observed exit" signal. Exits remain explicitly labeled because a listing may
have been withdrawn rather than sold.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timezone
from statistics import median
from typing import Optional

import config
import store


@dataclass(frozen=True)
class LiquidityEvidence:
    score: Optional[float]
    label: str
    source: str
    availability_n: int
    observed_exits: int = 0
    observation_days: float = 0.0
    snapshots: int = 0
    monthly_turnover: Optional[float] = None
    median_observed_days: Optional[float] = None
    confidence: str = "none"


def _dt(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def assess_liquidity(conn, product_key: str) -> LiquidityEvidence:
    history = store.market_history(conn, product_key)
    sources = sorted({row["source"] for row in history["observations"]})
    evidence = [
        _assess_source(
            source,
            [
                row for row in history["observations"]
                if row["source"] == source and row["complete"]
            ],
            [row for row in history["inventory"] if row["source"] == source],
        )
        for source in sources
    ]
    evidence = [item for item in evidence if item is not None]
    evidence.extend(
        _assess_advisor(row) for row in history.get("advisors", [])
    )
    if not evidence:
        return LiquidityEvidence(
            score=None,
            label="liquidity unknown (no complete history)",
            source="unknown",
            availability_n=0,
        )
    total_availability = sum(item.availability_n for item in evidence)
    measured = [item for item in evidence if item.score is not None]
    selected = max(
        measured or evidence,
        key=lambda item: (
            item.score is not None,
            item.confidence == "medium",
            item.observation_days,
        ),
    )
    return LiquidityEvidence(
        **{
            **selected.__dict__,
            "availability_n": total_availability,
            "label": f"{selected.source}: {selected.label}; total availability={total_availability}",
        }
    )


def _assess_advisor(row: dict) -> LiquidityEvidence:
    low = max(int(row.get("days_low") or 0), 1)
    high = max(int(row.get("days_high") or low), low)
    midpoint = (low + high) / 2.0
    # A 5-10 day vendor-modeled sale window maps near 0.8. This is useful but
    # intentionally below transaction-level evidence because sample size and
    # methodology are not disclosed.
    score = math.exp(-midpoint / 35.0)
    return LiquidityEvidence(
        score=round(score, 3),
        label=(
            f"vendor sales-history model estimates {low}-{high}d at "
            f"${float(row['sell_fast']):.0f}; sample count undisclosed"
        ),
        source=f"{row['source']}:price_advisor_sales_model",
        availability_n=0,
        median_observed_days=round(midpoint, 1),
        confidence="medium",
    )


def _assess_source(
    market_source: str,
    observations: list[dict],
    inventory: list[dict],
) -> Optional[LiquidityEvidence]:
    if not observations:
        return None

    first = _dt(observations[0]["observed_at"])
    last = _dt(observations[-1]["observed_at"])
    days = max(0.0, (last - first).total_seconds() / 86400.0)
    availability = int(observations[-1]["availability_n"])
    if (
        len(observations) < config.LIQUIDITY_MIN_SNAPSHOTS
        or days < config.LIQUIDITY_MIN_OBSERVATION_DAYS
    ):
        return LiquidityEvidence(
            score=None,
            label=(
                f"liquidity collecting ({len(observations)} snapshots, "
                f"{days:.0f}d); availability={availability}"
            ),
            source=market_source,
            availability_n=availability,
            observation_days=round(days, 1),
            snapshots=len(observations),
        )

    exits = [
        row for row in inventory
        if row.get("gone_at") and first <= _dt(row["gone_at"]) <= last
    ]
    average_supply = sum(int(row["availability_n"]) for row in observations) / len(
        observations
    )
    monthly_turnover = (
        len(exits) / max(average_supply, 1.0) * (30.0 / max(days, 1.0))
    )
    # One complete inventory replacement per month maps near 0.63. Very rapid
    # markets approach 1.0 without a discontinuous cap.
    score = 1.0 - math.exp(-max(monthly_turnover, 0.0))
    lifetimes = [
        max(0.0, (_dt(row["gone_at"]) - _dt(row["first_seen_at"])).total_seconds() / 86400)
        for row in exits
    ]
    median_days = median(lifetimes) if lifetimes else None
    confidence = "medium" if days >= 30 and len(exits) >= 5 else "low"
    if len(exits) == 0:
        label = f"no observed exits over {days:.0f}d; availability={availability}"
    else:
        label = (
            f"{len(exits)} observed exits/{days:.0f}d, "
            f"{monthly_turnover:.2f}x monthly turnover; availability={availability}"
        )
    return LiquidityEvidence(
        score=round(score, 3),
        label=label,
        source=f"{market_source}:observed_exits_not_confirmed_sales",
        availability_n=availability,
        observed_exits=len(exits),
        observation_days=round(days, 1),
        snapshots=len(observations),
        monthly_turnover=round(monthly_turnover, 3),
        median_observed_days=round(median_days, 1) if median_days is not None else None,
        confidence=confidence,
    )
