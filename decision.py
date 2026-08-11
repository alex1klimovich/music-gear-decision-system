"""Shared economics, evidence scoring, and actionable deal tiers."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

import config
from margin import net_margin


STRONG_CANDIDATE = "strong_candidate"
LIKELY_PROFITABLE = "likely_profitable"
NEGOTIATE = "negotiate"
NEEDS_VERIFICATION = "needs_verification"
REJECTED = "rejected"

PRICE_FIXABLE = "PRICE_FIXABLE"
EVIDENCE_FIXABLE = "EVIDENCE_FIXABLE"
REPAIR_RISK = "REPAIR_RISK"
IDENTITY_RISK = "IDENTITY_RISK"
TRANSACTION_RISK = "TRANSACTION_RISK"
STRUCTURALLY_UNPROFITABLE = "STRUCTURALLY_UNPROFITABLE"


@dataclass(frozen=True)
class EvidenceScore:
    total: float
    match: float
    sample_size: float
    dispersion: float
    source_agreement: float
    freshness: float
    advisor: float
    liquidity: float
    effective_n: float
    liquidity_unknown: bool
    notes: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "total": self.total,
            "match": self.match,
            "sample_size": self.sample_size,
            "dispersion": self.dispersion,
            "source_agreement": self.source_agreement,
            "freshness": self.freshness,
            "advisor": self.advisor,
            "liquidity": self.liquidity,
            "effective_n": self.effective_n,
            "liquidity_unknown": self.liquidity_unknown,
            "notes": list(self.notes),
        }


@dataclass(frozen=True)
class GateDiagnostic:
    name: str
    label: str
    actual: Any
    threshold: Any
    passed: bool
    distance: float
    unit: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "label": self.label,
            "actual": self.actual,
            "threshold": self.threshold,
            "passed": self.passed,
            "distance": self.distance,
            "unit": self.unit,
        }

    def summary(self) -> str:
        if self.unit == "%":
            return f"{self.label} {float(self.actual):.1f}% vs {float(self.threshold):.1f}%"
        if self.unit == "$":
            return f"{self.label} ${float(self.actual):.2f} vs ${float(self.threshold):.2f}"
        if self.unit == "boolean":
            return f"{self.label}: {self.actual} (need {self.threshold})"
        return f"{self.label} {float(self.actual):.1f} vs {float(self.threshold):.1f}"


@dataclass(frozen=True)
class DealDecision:
    tier: str
    label: str
    evidence: EvidenceScore
    reasons: tuple[str, ...] = ()
    target_tier: Optional[str] = None
    failed_gates: tuple[GateDiagnostic, ...] = ()
    closest_failed_gate: Optional[GateDiagnostic] = None
    strategy: str = "legacy"
    near_miss_classification: Optional[str] = None

    def diagnostics_dict(self) -> dict[str, Any]:
        return {
            "target_tier": self.target_tier,
            "failed_gates": [gate.as_dict() for gate in self.failed_gates],
            "closest_failed_gate": (
                self.closest_failed_gate.as_dict()
                if self.closest_failed_gate is not None
                else None
            ),
            "strategy": self.strategy,
            "near_miss_classification": self.near_miss_classification,
        }


@dataclass(frozen=True)
class DealEconomics:
    resale: float
    profit: float
    roi_pct: float
    purchase_tax: float
    transaction_cost: float
    exit_channel: str
    exit_options: dict[str, dict[str, float]] = field(default_factory=dict)


@dataclass(frozen=True)
class RepairExpectedValue:
    strategy: str
    p_success: float
    success_profit: float
    failure_profit: float
    expected_cash_profit: float
    expected_roi_pct: float
    labor_hours: float
    labor_cost: float
    economic_profit: float
    cash_at_risk: float
    salvage_value: float


def target_search_query(target: dict) -> str:
    """Shared marketplace alias selection for all execution paths."""
    return str(
        target.get("search_query") or target.get("web_query") or target["query"]
    )


def is_local_classified(source: str) -> bool:
    return source.startswith("web:craigslist")


def _money_amount(value: Any) -> Optional[float]:
    if not isinstance(value, dict):
        return None
    for key, divisor in (("amount", 1.0), ("amount_cents", 100.0)):
        if value.get(key) is None:
            continue
        try:
            return float(value[key]) / divisor
        except (TypeError, ValueError):
            pass
    return None


def inbound_shipping(
    listing: dict,
    product_type: Optional[str],
    source: str,
    fallback_shipping: Optional[float] = None,
) -> float:
    """Return acquisition freight not already included in asking price."""
    if source == "ebay" or is_local_classified(source):
        return 0.0
    shipping = listing.get("shipping") or {}
    if not isinstance(shipping, dict):
        shipping = {}
    if shipping.get("free_expedited_shipping") is True:
        return 0.0
    region = shipping.get("user_region_rate") or {}
    amount = _money_amount(region.get("rate"))
    if amount is None:
        amount = _money_amount(region.get("incremental_rate"))
    if amount is not None and amount >= 0:
        return float(amount)
    if fallback_shipping is not None:
        return float(fallback_shipping)
    return float(
        config.SHIPPING_BY_TYPE.get(
            product_type or "", config.DEFAULT_SHIPPING_COST
        )
    )


def calculate_economics(
    *,
    listing: dict,
    source: str,
    product_type: str,
    asking: float,
    resale: float,
    repair: float,
    outbound_shipping: Optional[float] = None,
    optimize_exit: bool = False,
) -> DealEconomics:
    """Apply identical acquisition and exit assumptions in both entry points."""
    outbound = float(
        outbound_shipping
        if outbound_shipping is not None
        else config.SHIPPING_BY_TYPE.get(product_type, config.DEFAULT_SHIPPING_COST)
    )
    inbound = inbound_shipping(
        listing,
        product_type,
        source,
        fallback_shipping=outbound_shipping,
    )
    online_cost = round(inbound + outbound, 2)
    taxable = asking if source == "ebay" else asking + inbound
    if is_local_classified(source):
        taxable = 0.0
    purchase_tax = round(taxable * config.PURCHASE_TAX_PCT, 2)
    exit_options: dict[str, dict[str, float]] = {}
    for channel in ("ebay", "reverb", "local"):
        channel_resale = (
            resale * config.LOCAL_RESALE_DISCOUNT if channel == "local" else resale
        )
        channel_cost = (
            inbound + config.LOCAL_TRANSACTION_COST
            if channel == "local" else online_cost
        )
        profit, roi = net_margin(
            channel_resale,
            asking,
            repair,
            channel_cost,
            purchase_tax,
            resale_channel=channel,
        )
        exit_options[channel] = {
            "resale": round(channel_resale, 2),
            "profit": profit,
            "roi_pct": roi,
            "transaction_cost": round(channel_cost, 2),
        }

    preferred_channel = config.DEFAULT_RESALE_CHANNEL
    if preferred_channel not in exit_options:
        preferred_channel = "ebay"
    if optimize_exit or is_local_classified(source):
        preferred_channel = max(
            exit_options,
            key=lambda channel: exit_options[channel]["profit"],
        )
    selected = exit_options[preferred_channel]
    return DealEconomics(
        resale=selected["resale"],
        profit=selected["profit"],
        roi_pct=selected["roi_pct"],
        purchase_tax=purchase_tax,
        transaction_cost=selected["transaction_cost"],
        exit_channel=preferred_channel,
        exit_options=exit_options,
    )


def calculate_repair_expected_value(
    *,
    listing: dict,
    source: str,
    product_type: str,
    asking: float,
    resale: float,
    repair: Any,
    economics: DealEconomics,
    outbound_shipping: Optional[float] = None,
) -> RepairExpectedValue:
    """Blend repaired and failed/salvage outcomes, including a labor shadow."""
    faults = tuple(getattr(repair, "faults", ()) or ())
    strategy = "repair" if faults or float(getattr(repair, "cost", 0.0) or 0.0) > 0 else "working"
    if strategy == "working":
        p_success = 1.0
        failure_profit = economics.profit
        salvage_value = economics.resale
    else:
        p_success = max(
            0.0,
            min(float(getattr(repair, "p_repair_success", 0.5) or 0.0), 1.0),
        )
        salvage_value = round(
            resale * float(getattr(repair, "salvage_ratio_if_failure", 0.30) or 0.0),
            2,
        )
        failure_economics = calculate_economics(
            listing=listing,
            source=source,
            product_type=product_type,
            asking=asking,
            resale=salvage_value,
            repair=float(getattr(repair, "diagnostic_cost_if_failure", 10.0) or 0.0),
            outbound_shipping=outbound_shipping,
            optimize_exit=True,
        )
        failure_profit = failure_economics.profit
    expected_cash = p_success * economics.profit + (1.0 - p_success) * failure_profit
    inbound = inbound_shipping(
        listing, product_type, source, fallback_shipping=outbound_shipping
    )
    cash_at_risk = asking + economics.purchase_tax + inbound
    if strategy == "repair":
        cash_at_risk += float(getattr(repair, "repair_cost_if_success", repair.cost) or 0.0)
    expected_roi = expected_cash / cash_at_risk * 100.0 if cash_at_risk else 0.0
    labor_hours = float(getattr(repair, "labor_hours", 0.0) or 0.0)
    labor_cost = labor_hours * config.INTERNAL_LABOR_RATE
    return RepairExpectedValue(
        strategy=strategy,
        p_success=round(p_success, 3),
        success_profit=round(economics.profit, 2),
        failure_profit=round(failure_profit, 2),
        expected_cash_profit=round(expected_cash, 2),
        expected_roi_pct=round(expected_roi, 2),
        labor_hours=round(labor_hours, 2),
        labor_cost=round(labor_cost, 2),
        economic_profit=round(expected_cash - labor_cost, 2),
        cash_at_risk=round(cash_at_risk, 2),
        salvage_value=salvage_value,
    )


def maximum_buy_price(
    asking: float,
    expected_value: RepairExpectedValue,
    source: str,
) -> float:
    """Maximum ask that still clears the configured strategy profit floor."""
    target_profit = (
        config.REPAIR_BUY_MIN_EV_PROFIT
        if expected_value.strategy == "repair"
        else config.WORKING_BUY_MIN_PROFIT
    )
    tax_factor = 0.0 if is_local_classified(source) else config.PURCHASE_TAX_PCT
    adjustment = (expected_value.expected_cash_profit - target_profit) / (1.0 + tax_factor)
    return round(max(0.0, asking + adjustment), 2)


def required_discount_pct(asking: float, max_buy_price: float) -> float:
    """Discount from the displayed ask needed to reach the walk-away price."""
    if asking <= 0:
        return 0.0
    return round(max(0.0, (asking - max_buy_price) / asking * 100.0), 1)


def negotiation_band(discount_pct: float) -> str:
    """Human action band based on negotiation distance, independent of ROI."""
    if discount_pct <= 0:
        return "ready_at_ask"
    if discount_pct <= 5:
        return "small_gap"
    if discount_pct <= config.OFFER_MAX_REQUIRED_DISCOUNT_PCT:
        return "credible_offer"
    if discount_pct <= config.AGGRESSIVE_OFFER_MAX_REQUIRED_DISCOUNT_PCT:
        return "aggressive_offer"
    return "price_drop_watch"


def recommended_offer_price(
    asking: float,
    max_buy_price: float,
    source: str,
) -> float:
    """Opening offer that never exceeds the economically valid walk-away."""
    del source  # Reserved for measured marketplace acceptance rates.
    discount = required_discount_pct(asking, max_buy_price)
    if max_buy_price >= asking:
        return round(max(0.0, asking * 0.90), 2)
    if discount <= 5:
        return round(max(0.0, max_buy_price), 2)
    if discount <= config.OFFER_MAX_REQUIRED_DISCOUNT_PCT:
        return round(max(0.0, min(max_buy_price * 0.97, asking * 0.90)), 2)
    return round(max(0.0, min(max_buy_price * 0.95, asking * 0.80)), 2)


def _match_points(score: float) -> float:
    if score >= 95:
        return 20.0
    if score >= 90:
        return 18.0
    if score >= 85:
        return 16.0
    if score >= 80:
        return 12.0
    if score >= 70:
        return 7.0
    return 0.0


def _sample_points(effective_n: float) -> float:
    if effective_n >= 25:
        return 15.0
    if effective_n >= 15:
        return 13.0
    if effective_n >= 8:
        return 11.0
    if effective_n >= 5:
        return 8.0
    if effective_n >= 3:
        return 5.0
    return 0.0


def _dispersion_points(ratio: Optional[float]) -> float:
    if ratio is None:
        return 7.5
    if ratio <= 0.10:
        return 15.0
    if ratio <= 0.20:
        return 12.0
    if ratio <= 0.30:
        return 8.0
    if ratio <= 0.45:
        return 4.0
    return 0.0


def _agreement_points(ratio: Optional[float], source_count: int) -> float:
    if source_count < 2:
        return 7.0 if source_count == 1 else 0.0
    if ratio is None:
        return 7.0
    if ratio <= 0.10:
        return 15.0
    if ratio <= 0.20:
        return 12.0
    if ratio <= 0.30:
        return 8.0
    return 2.0


def _freshness_points(age_days: Optional[float]) -> float:
    if age_days is None:
        return 5.0
    if age_days <= 7:
        return 10.0
    if age_days <= 14:
        return 9.0
    if age_days <= 30:
        return 7.0
    if age_days <= 60:
        return 3.0
    return 0.0


def _advisor_points(ratio: Optional[float], available: bool) -> float:
    if not available:
        return 5.0
    if ratio is None:
        return 5.0
    if ratio <= 0.10:
        return 10.0
    if ratio <= 0.20:
        return 8.0
    if ratio <= 0.30:
        return 5.0
    return 1.0


def _weighted_metric(val: Any, key: str) -> Optional[float]:
    values: list[tuple[float, int]] = []
    for market in (val.market_inventory or {}).values():
        raw = market.get(key)
        n = int(market.get("n") or 0)
        if raw is not None and n > 0:
            values.append((float(raw), n))
    if not values:
        return None
    total_n = sum(n for _, n in values)
    return sum(value * n for value, n in values) / total_n


def score_evidence(val: Any, advisor: Optional[dict], liquidity: Any) -> EvidenceScore:
    """Score only evidence the running bot can obtain today."""
    reverb_n = int(getattr(val, "reverb_market_n", 0) or 0)
    ebay_n = int(getattr(val, "ebay_n", 0) or 0)
    high_n, low_n = max(reverb_n, ebay_n), min(reverb_n, ebay_n)
    effective_n = high_n + 0.5 * low_n
    source_estimates = [
        float(value)
        for value in (
            getattr(val, "reverb_active_estimate", None),
            getattr(val, "ebay_active_estimate", None),
        )
        if value is not None
    ]
    agreement_ratio = getattr(val, "active_source_agreement", None)
    dispersion_ratio = _weighted_metric(val, "dispersion_ratio")
    median_age = _weighted_metric(val, "median_age_days")

    advisor_available = bool(advisor and advisor.get("sell_fast"))
    advisor_ratio = getattr(val, "advisor_agreement", None)
    liquidity_is_measured = bool(
        liquidity
        and liquidity.score is not None
        and "observed_exits_not_confirmed_sales" in str(liquidity.source)
    )
    liquidity_points = (
        15.0 * max(0.0, min(float(liquidity.score), 1.0))
        if liquidity_is_measured
        else 7.5
    )
    notes: list[str] = []
    if not liquidity_is_measured:
        notes.append("liquidity history insufficient; scored neutral")
    if len(source_estimates) < 2:
        notes.append("single-market valuation evidence")
    if not advisor_available:
        notes.append("no configured advisor; scored neutral")

    components = {
        "match": _match_points(float(getattr(val, "match_score", 0.0) or 0.0)),
        "sample_size": _sample_points(effective_n),
        "dispersion": _dispersion_points(dispersion_ratio),
        "source_agreement": _agreement_points(
            agreement_ratio, len(source_estimates)
        ),
        "freshness": _freshness_points(median_age),
        "advisor": _advisor_points(advisor_ratio, advisor_available),
        "liquidity": liquidity_points,
    }
    return EvidenceScore(
        total=round(sum(components.values()), 1),
        effective_n=round(effective_n, 1),
        liquidity_unknown=not liquidity_is_measured,
        notes=tuple(notes),
        **{key: round(value, 1) for key, value in components.items()},
    )


def valuation_basis_available(val: Any, advisor: Optional[dict]) -> bool:
    """Whether current obtainable evidence is sufficient to price the item."""
    if int(getattr(val, "comp_n", 0) or 0) >= config.MIN_SOLD_COMPS_FOR_VALUATION:
        return True
    reverb_n = int(getattr(val, "reverb_market_n", 0) or 0)
    ebay_n = int(getattr(val, "ebay_n", 0) or 0)
    return bool(
        reverb_n >= 5
        or ebay_n >= 5
        or (reverb_n >= 2 and ebay_n >= 2 and reverb_n + ebay_n >= 6)
        or (advisor and advisor.get("sell_fast") and reverb_n + ebay_n >= 2)
    )


def _minimum_gate(
    name: str,
    label: str,
    actual: float,
    threshold: float,
    unit: str = "",
    *,
    strict: bool = False,
) -> GateDiagnostic:
    passed = actual > threshold if strict else actual >= threshold
    gap = max(threshold - actual, 0.0) if not passed else 0.0
    return GateDiagnostic(
        name=name,
        label=label,
        actual=round(float(actual), 2),
        threshold=round(float(threshold), 2),
        passed=passed,
        distance=round(gap / max(abs(float(threshold)), 1.0), 4),
        unit=unit,
    )


def _maximum_gate(
    name: str,
    label: str,
    actual: float,
    threshold: float,
    unit: str = "",
) -> GateDiagnostic:
    passed = actual < threshold
    gap = max(actual - threshold, 0.0) if not passed else 0.0
    return GateDiagnostic(
        name=name,
        label=label,
        actual=round(float(actual), 2),
        threshold=round(float(threshold), 2),
        passed=passed,
        distance=round(gap / max(abs(float(threshold)), 1.0), 4),
        unit=unit,
    )


def _boolean_gate(
    name: str, label: str, actual: bool, expected: bool
) -> GateDiagnostic:
    passed = bool(actual) is expected
    return GateDiagnostic(
        name=name,
        label=label,
        actual=bool(actual),
        threshold=expected,
        passed=passed,
        distance=0.0 if passed else 1.0,
        unit="boolean",
    )


def _eligibility_gates(
    *, val: Any, profit: float, repair: Any, listing_active: bool
) -> tuple[GateDiagnostic, ...]:
    return (
        _boolean_gate("listing_active", "listing active", listing_active, True),
        _minimum_gate("positive_margin", "net profit", profit, 0.0, "$", strict=True),
        _minimum_gate(
            "match_floor",
            "product match",
            float(getattr(val, "match_score", 0.0) or 0.0),
            config.MIN_GUIDE_MATCH_FLOOR,
        ),
        _boolean_gate(
            "repairable",
            "repair economically serviceable",
            bool(getattr(repair, "repairable", True)),
            True,
        ),
    )


def _tier_gates(
    tier: str,
    *,
    val: Any,
    evidence: EvidenceScore,
    profit: float,
    roi_pct: float,
    repair: Any,
) -> tuple[GateDiagnostic, ...]:
    if tier == STRONG_CANDIDATE:
        evidence_floor = config.STRONG_EVIDENCE_SCORE
        roi_floor = config.MARGIN_THRESHOLD_PCT
        profit_floor = config.STRONG_MIN_PROFIT
        match_floor = config.MIN_MATCH_SCORE
        repairability_floor = config.MIN_REPAIRABILITY_SCORE_FOR_BUY * 100.0
    else:
        evidence_floor = config.LIKELY_EVIDENCE_SCORE
        roi_floor = config.LIKELY_MARGIN_THRESHOLD_PCT
        profit_floor = config.LIKELY_MIN_PROFIT
        match_floor = 80.0
        repairability_floor = 45.0
    gates = [
        _minimum_gate("evidence", "evidence score", evidence.total, evidence_floor),
        _minimum_gate("roi", "ROI", roi_pct, roi_floor, "%"),
        _minimum_gate("profit", "net profit", profit, profit_floor, "$"),
        _minimum_gate(
            "match",
            "product match",
            float(getattr(val, "match_score", 0.0) or 0.0),
            match_floor,
        ),
        _minimum_gate(
            "repairability",
            "bounded-repair score",
            float(getattr(repair, "repairability_score", 0.0) or 0.0) * 100.0,
            repairability_floor,
            "%",
        ),
        _boolean_gate(
            "repair_cost_uncapped",
            "repair estimate uncapped",
            not bool(getattr(repair, "cost_capped", False)),
            True,
        ),
        _maximum_gate(
            "plausible_roi",
            "ROI below mismatch ceiling",
            roi_pct,
            config.MARGIN_SUSPICIOUS_PCT,
            "%",
        ),
    ]
    if tier == STRONG_CANDIDATE:
        gates.append(
            _boolean_gate(
                "valuation_not_suspect",
                "valuation confidence not suspect",
                getattr(val, "confidence", "none") != "suspect",
                True,
            )
        )
    return tuple(gates)


def _decision(
    tier: str,
    label: str,
    evidence: EvidenceScore,
    reasons: list[str],
    target_tier: Optional[str],
    gates: tuple[GateDiagnostic, ...],
    strategy: str = "legacy",
    near_miss_classification: Optional[str] = None,
) -> DealDecision:
    failed = tuple(gate for gate in gates if not gate.passed)
    closest = min(failed, key=lambda gate: (gate.distance, gate.name)) if failed else None
    return DealDecision(
        tier=tier,
        label=label,
        evidence=evidence,
        reasons=tuple(reasons),
        target_tier=target_tier,
        failed_gates=failed,
        closest_failed_gate=closest,
        strategy=strategy,
        near_miss_classification=near_miss_classification,
    )


def classify_near_miss(
    gates: tuple[GateDiagnostic, ...],
    *,
    strategy: str,
    required_discount: Optional[float],
    expected_value: RepairExpectedValue,
) -> str:
    """Explain why a priced listing is not currently acquisition-ready."""
    failed = {gate.name for gate in gates if not gate.passed}
    if failed & {
        "match", "match_floor", "complete_product", "plausible_roi",
        "valuation_not_suspect",
    }:
        return IDENTITY_RISK
    if failed & {"listing_active", "transaction_risk", "downside_loss"}:
        return TRANSACTION_RISK
    repair_failures = failed & {
        "repairable", "repair_success", "repairability",
        "repair_cost_uncapped", "economic_profit",
    }
    if strategy == "repair" and repair_failures:
        if expected_value.success_profit <= 0:
            return STRUCTURALLY_UNPROFITABLE
        return REPAIR_RISK
    if (
        required_discount is not None
        and 0.0 < required_discount
        <= config.NEGOTIATE_MAX_REQUIRED_DISCOUNT_PCT
    ):
        return PRICE_FIXABLE
    if failed & {"evidence", "valuation_basis", "liquidity"}:
        return EVIDENCE_FIXABLE
    return STRUCTURALLY_UNPROFITABLE


def _expected_value_decision(
    *,
    val: Any,
    evidence: EvidenceScore,
    profit: float,
    roi_pct: float,
    repair: Any,
    expected_value: RepairExpectedValue,
    entity_probability: float,
    listing_active: bool,
    transaction_risk: float,
    required_discount: Optional[float],
    downside_profit: Optional[float],
) -> DealDecision:
    """Apply distinct working-arbitrage and repair-arbitrage policies."""
    strategy = expected_value.strategy
    action_entity_floor = (
        config.MIN_COMPLETE_PRODUCT_PROBABILITY_FOR_ACTION * 100.0
    )
    eligibility = (
        _boolean_gate("listing_active", "listing active", listing_active, True),
        _minimum_gate(
            "match_floor", "product match",
            float(getattr(val, "match_score", 0.0) or 0.0),
            config.MIN_GUIDE_MATCH_FLOOR,
        ),
        _boolean_gate(
            "repairable", "repair economically serviceable",
            bool(getattr(repair, "repairable", True)), True,
        ),
        _minimum_gate(
            "complete_product", "complete-product probability",
            entity_probability * 100.0, 70.0, "%",
        ),
    )
    if any(not gate.passed for gate in eligibility):
        return _decision(
            REJECTED, "IGNORE", evidence, ["failed basic eligibility"],
            "eligibility", eligibility, strategy,
        )

    common = [
        _minimum_gate("evidence", "evidence score", evidence.total, config.STRONG_EVIDENCE_SCORE),
        _minimum_gate(
            "match", "product match",
            float(getattr(val, "match_score", 0.0) or 0.0), config.MIN_MATCH_SCORE,
        ),
        _minimum_gate(
            "complete_product", "complete-product probability",
            entity_probability * 100.0, action_entity_floor, "%",
        ),
        _maximum_gate(
            "plausible_roi", "ROI below mismatch ceiling", roi_pct,
            config.MARGIN_SUSPICIOUS_PCT, "%",
        ),
        _maximum_gate(
            "transaction_risk", "transaction risk",
            transaction_risk * 100.0, 50.0, "%",
        ),
    ]
    downside_gate = (
        _minimum_gate(
            "downside_loss",
            "downside profit",
            downside_profit,
            -expected_value.cash_at_risk * config.MAX_DOWNSIDE_LOSS_PCT / 100.0,
            "$",
        )
        if downside_profit is not None
        else None
    )
    if strategy == "repair":
        buy_gates = tuple(common + [
            _minimum_gate(
                "ev_profit", "expected cash profit",
                expected_value.expected_cash_profit,
                config.REPAIR_BUY_MIN_EV_PROFIT, "$",
            ),
            _minimum_gate(
                "ev_roi", "expected ROI", expected_value.expected_roi_pct,
                config.REPAIR_BUY_MIN_EV_ROI_PCT, "%",
            ),
            _minimum_gate(
                "success_profit", "profit if repaired",
                expected_value.success_profit,
                config.REPAIR_BUY_MIN_SUCCESS_PROFIT, "$",
            ),
            _minimum_gate(
                "repair_success", "repair success probability",
                expected_value.p_success * 100.0,
                config.REPAIR_BUY_MIN_SUCCESS_PCT, "%",
            ),
            _minimum_gate(
                "repairability", "bounded-repair score",
                float(getattr(repair, "repairability_score", 0.0) or 0.0) * 100.0,
                config.MIN_REPAIRABILITY_SCORE_FOR_BUY * 100.0, "%",
            ),
            _minimum_gate(
                "economic_profit", "profit after labor shadow",
                expected_value.economic_profit, 0.0, "$", strict=True,
            ),
            _boolean_gate(
                "repair_cost_uncapped", "repair estimate uncapped",
                not bool(getattr(repair, "cost_capped", False)), True,
            ),
        ] + ([downside_gate] if downside_gate is not None else []))
        legacy_offer_gates = (
            _minimum_gate("evidence", "evidence score", evidence.total, 60.0),
            _minimum_gate("ev_profit", "expected cash profit", expected_value.expected_cash_profit, 50.0, "$"),
            _minimum_gate("ev_roi", "expected ROI", expected_value.expected_roi_pct, 25.0, "%"),
            _minimum_gate("success_profit", "profit if repaired", expected_value.success_profit, 90.0, "$"),
            _minimum_gate("repair_success", "repair success probability", expected_value.p_success * 100.0, 55.0, "%"),
            _minimum_gate("match", "product match", float(getattr(val, "match_score", 0.0) or 0.0), 80.0),
            _minimum_gate("complete_product", "complete-product probability", entity_probability * 100.0, action_entity_floor, "%"),
            _maximum_gate("transaction_risk", "transaction risk", transaction_risk * 100.0, 75.0, "%"),
        )
        offer_gates = legacy_offer_gates
        negotiate_gates = tuple(eligibility + (
            _minimum_gate("match", "product match", float(getattr(val, "match_score", 0.0) or 0.0), config.MIN_MATCH_SCORE),
            _minimum_gate("complete_product", "complete-product probability", entity_probability * 100.0, action_entity_floor, "%"),
            _maximum_gate("transaction_risk", "transaction risk", transaction_risk * 100.0, 75.0, "%"),
            _minimum_gate("success_profit", "profit if repaired", expected_value.success_profit, 0.0, "$", strict=True),
            _minimum_gate("repair_success", "repair success probability", expected_value.p_success * 100.0, 55.0, "%"),
            _minimum_gate("repairability", "bounded-repair score", float(getattr(repair, "repairability_score", 0.0) or 0.0) * 100.0, 50.0, "%"),
            _boolean_gate("repair_cost_uncapped", "repair estimate uncapped", not bool(getattr(repair, "cost_capped", False)), True),
            _maximum_gate("required_discount", "required discount", required_discount or 0.0, config.NEGOTIATE_MAX_REQUIRED_DISCOUNT_PCT, "%"),
        )) if required_discount is not None else ()
    else:
        buy_gates = tuple(common + [
            _minimum_gate("profit", "net profit", profit, config.WORKING_BUY_MIN_PROFIT, "$"),
            _minimum_gate("roi", "ROI", roi_pct, config.WORKING_BUY_MIN_ROI_PCT, "%"),
        ] + ([downside_gate] if downside_gate is not None else []))
        legacy_offer_gates = (
            _minimum_gate("evidence", "evidence score", evidence.total, 60.0),
            _minimum_gate("profit", "net profit", profit, 40.0, "$"),
            _minimum_gate("roi", "ROI", roi_pct, 15.0, "%"),
            _minimum_gate("match", "product match", float(getattr(val, "match_score", 0.0) or 0.0), 80.0),
            _minimum_gate("complete_product", "complete-product probability", entity_probability * 100.0, action_entity_floor, "%"),
            _maximum_gate("transaction_risk", "transaction risk", transaction_risk * 100.0, 75.0, "%"),
        )
        offer_gates = legacy_offer_gates
        negotiate_gates = tuple(eligibility + (
            _minimum_gate("match", "product match", float(getattr(val, "match_score", 0.0) or 0.0), config.MIN_MATCH_SCORE),
            _minimum_gate("complete_product", "complete-product probability", entity_probability * 100.0, action_entity_floor, "%"),
            _maximum_gate("transaction_risk", "transaction risk", transaction_risk * 100.0, 75.0, "%"),
            _maximum_gate("required_discount", "required discount", required_discount or 0.0, config.NEGOTIATE_MAX_REQUIRED_DISCOUNT_PCT, "%"),
        )) if required_discount is not None else ()

    if all(gate.passed for gate in buy_gates):
        return _decision(
            STRONG_CANDIDATE, "BUY NOW", evidence, [], None, (), strategy
        )
    if all(gate.passed for gate in offer_gates):
        return _decision(
            LIKELY_PROFITABLE, "OFFER", evidence, [],
            STRONG_CANDIDATE, buy_gates, strategy,
        )
    if negotiate_gates and all(gate.passed for gate in negotiate_gates):
        return _decision(
            NEGOTIATE,
            "NEGOTIATE",
            evidence,
            ["economics work only at or below the walk-away price"],
            LIKELY_PROFITABLE,
            offer_gates,
            strategy,
            PRICE_FIXABLE,
        )

    positive_measure = (
        expected_value.expected_cash_profit if strategy == "repair" else profit
    )
    diagnostic_gates = negotiate_gates or offer_gates
    near_miss = classify_near_miss(
        diagnostic_gates,
        strategy=strategy,
        required_discount=required_discount,
        expected_value=expected_value,
    )
    if positive_measure > 0:
        reasons = []
        if entity_probability < config.MIN_COMPLETE_PRODUCT_PROBABILITY_FOR_ACTION:
            reasons.append("complete product requires verification")
        return _decision(
            NEEDS_VERIFICATION, "VERIFY", evidence, reasons,
            LIKELY_PROFITABLE, diagnostic_gates, strategy, near_miss,
        )
    if positive_measure >= -25.0:
        return _decision(
            NEEDS_VERIFICATION, "WATCH", evidence,
            ["close enough for a price-drop alert"],
            LIKELY_PROFITABLE, diagnostic_gates, strategy, near_miss,
        )
    if (
        required_discount is not None
        and required_discount <= config.AGGRESSIVE_OFFER_MAX_REQUIRED_DISCOUNT_PCT
    ):
        return _decision(
            NEEDS_VERIFICATION, "WATCH", evidence,
            ["requires an aggressive negotiated discount"],
            LIKELY_PROFITABLE, diagnostic_gates, strategy, near_miss,
        )
    return _decision(
        REJECTED, "IGNORE", evidence, ["negative expected economics"],
        LIKELY_PROFITABLE, diagnostic_gates, strategy, near_miss,
    )


def classify_deal(
    *,
    val: Any,
    evidence: EvidenceScore,
    profit: float,
    roi_pct: float,
    repair: Any,
    listing_active: bool = True,
    expected_value: Optional[RepairExpectedValue] = None,
    entity_probability: float = 1.0,
    transaction_risk: float = 0.0,
    required_discount: Optional[float] = None,
    downside_profit: Optional[float] = None,
) -> DealDecision:
    """Convert economics and evidence into reachable, honest action tiers."""
    if expected_value is not None:
        return _expected_value_decision(
            val=val,
            evidence=evidence,
            profit=profit,
            roi_pct=roi_pct,
            repair=repair,
            expected_value=expected_value,
            entity_probability=entity_probability,
            listing_active=listing_active,
            transaction_risk=max(0.0, min(float(transaction_risk), 1.0)),
            required_discount=required_discount,
            downside_profit=downside_profit,
        )
    reasons: list[str] = []
    eligibility = _eligibility_gates(
        val=val, profit=profit, repair=repair, listing_active=listing_active
    )
    failed_eligibility = [gate for gate in eligibility if not gate.passed]
    if failed_eligibility:
        reason_by_gate = {
            "listing_active": "listing expired",
            "positive_margin": "nonpositive margin",
            "match_floor": "weak product match",
            "repairable": "uneconomic repair",
        }
        reasons.extend(reason_by_gate[gate.name] for gate in failed_eligibility)
        return _decision(
            REJECTED, "REJECTED", evidence, reasons, "eligibility", eligibility
        )

    if evidence.liquidity_unknown:
        reasons.append("liquidity unknown; verify demand manually")
    if getattr(repair, "cost_capped", False):
        reasons.append("repair estimate capped; true cost may be higher")
    if roi_pct >= config.MARGIN_SUSPICIOUS_PCT:
        reasons.append("implausibly high ROI; verify product match")

    strong_gates = _tier_gates(
        STRONG_CANDIDATE,
        val=val,
        evidence=evidence,
        profit=profit,
        roi_pct=roi_pct,
        repair=repair,
    )
    if all(gate.passed for gate in strong_gates):
        return _decision(
            STRONG_CANDIDATE,
            "STRONG CANDIDATE",
            evidence,
            reasons,
            None,
            (),
        )

    likely_gates = _tier_gates(
        LIKELY_PROFITABLE,
        val=val,
        evidence=evidence,
        profit=profit,
        roi_pct=roi_pct,
        repair=repair,
    )
    if all(gate.passed for gate in likely_gates):
        return _decision(
            LIKELY_PROFITABLE,
            "LIKELY PROFITABLE",
            evidence,
            reasons,
            STRONG_CANDIDATE,
            strong_gates,
        )
    return _decision(
        NEEDS_VERIFICATION,
        "NEEDS VERIFICATION",
        evidence,
        reasons,
        LIKELY_PROFITABLE,
        likely_gates,
    )
