"""Human-readable evidence packet for listings worth manual attention."""

from __future__ import annotations

from typing import Any

import config


def build_escalation_report(
    *,
    valuation: Any,
    evidence: Any,
    liquidity: Any,
    repair: Any,
    required_discount_pct: float,
    discount_band: str,
    entity: Any = None,
    expected_value: Any = None,
) -> dict:
    grade = "high" if evidence.total >= 72 else "medium" if evidence.total >= 55 else "low"
    bullets: list[str] = []
    if valuation.comp_n:
        bullets.append(
            f"{valuation.comp_n} sold-price observations support the valuation"
        )
    else:
        bullets.append("no transaction-level sold sample; valuation uses active-market evidence")
    active = int(valuation.reverb_market_n or 0) + int(valuation.ebay_n or 0)
    bullets.append(
        f"{active} exact-product active asks across available marketplaces"
    )
    if valuation.active_source_agreement is not None:
        bullets.append(
            f"active-market estimates differ by {valuation.active_source_agreement:.0%}"
        )
    if valuation.retail_used_ask is not None:
        bullets.append(
            f"{valuation.retail_used_source} used ask ${valuation.retail_used_ask:.2f} "
            "is supporting evidence after dealer-price discount"
        )
    liquidity_label = (
        liquidity.label if liquidity is not None else "liquidity unavailable"
    )
    bullets.append(liquidity_label)
    if repair.seller_symptoms:
        bullets.append(
            "seller symptoms: " + ", ".join(repair.seller_symptoms)
        )
    bullets.append(
        f"parts basis: {repair.parts_source} ({repair.parts_confidence:.0%} confidence)"
    )
    complete_probability = float(
        getattr(entity, "complete_probability", 0.0) or 0.0
    )
    entity_ready = (
        entity is not None
        and bool(getattr(entity, "valuation_allowed", False))
        and complete_probability
        >= config.MIN_COMPLETE_PRODUCT_PROBABILITY_FOR_ACTION
    )
    active_sources = sum(
        1 for count in (valuation.reverb_market_n, valuation.ebay_n)
        if int(count or 0) > 0
    )
    source_corroborated = bool(
        valuation.comp_n >= 3
        or active_sources >= 2
        or valuation.advisor_sell_fast is not None
        or valuation.retail_used_ask is not None
    )
    liquidity_measured = bool(
        liquidity is not None
        and getattr(liquidity, "confidence", "none") != "none"
    )
    strategy = str(getattr(expected_value, "strategy", "working") or "working")
    repair_ready = bool(
        strategy == "working"
        or (
            getattr(repair, "diagnosis_confidence", "none") in {"medium", "high"}
            and float(getattr(repair, "parts_confidence", 0.0) or 0.0) >= 0.50
            and expected_value is not None
            and getattr(expected_value, "salvage_value", None) is not None
        )
    )
    blockers: list[str] = []
    if not entity_ready:
        blockers.append("complete-product identity below action threshold")
    if not source_corroborated:
        blockers.append("valuation lacks independent source corroboration")
    if valuation.comp_n <= 0:
        blockers.append("no transaction-level sold sample")
    if not liquidity_measured:
        blockers.append("liquidity still collecting")
    if not repair_ready:
        blockers.append("repair/parts basis needs manual underwriting")
    valuation_basis = (
        "sold_transactions"
        if valuation.comp_n > 0
        else "active_asks_only"
        if active > 0
        else "advisor_or_guide_only"
    )
    return {
        "underwriting_status": "ready" if not blockers else "manual_required",
        "underwriting_blockers": blockers,
        "valuation_basis": valuation_basis,
        "sold_comp_confidence": (
            "strong" if valuation.comp_n >= 5
            else "limited" if valuation.comp_n > 0
            else "none"
        ),
        "identity_ready_for_action": entity_ready,
        "source_corroborated": source_corroborated,
        "liquidity_measured": liquidity_measured,
        "repair_underwritten": repair_ready,
        "evidence_grade": grade,
        "market_value": valuation.market_value,
        "fast_sale_value": valuation.fast_sale_value,
        "downside_value": valuation.downside_value,
        "liquidation_value": (
            valuation.liquidation_value or valuation.downside_value
        ),
        "required_discount_pct": required_discount_pct,
        "discount_band": discount_band,
        "sold_comp_n": valuation.comp_n,
        "reverb_active_n": valuation.reverb_market_n,
        "ebay_active_n": valuation.ebay_n,
        "advisor_sell_fast": valuation.advisor_sell_fast,
        "retail_used_ask": valuation.retail_used_ask,
        "retail_used_source": valuation.retail_used_source,
        "retail_used_url": valuation.retail_used_url,
        "liquidity_source": liquidity.source if liquidity is not None else "unknown",
        "liquidity_confidence": liquidity.confidence if liquidity is not None else "none",
        "seller_symptoms": list(repair.seller_symptoms),
        "fault_hypotheses": list(repair.fault_hypotheses),
        "parts": {
            "estimate": repair.parts_estimate,
            "source": repair.parts_source,
            "confidence": repair.parts_confidence,
            "available_now": repair.parts_available_now,
        },
        "failure_case": {
            "salvage_value": getattr(expected_value, "salvage_value", None),
            "failure_profit": getattr(expected_value, "failure_profit", None),
        },
        "evidence_bullets": bullets,
    }
