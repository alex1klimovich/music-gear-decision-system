"""One-shot research scan that ranks current marketplace opportunities.

Unlike main.py, this does not dedupe against seen_listings or send alerts. It
re-evaluates current inventory and prints a ranked report suitable for manual
buy decisions.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from typing import Optional

import config
import store
from acquisition import (
    alias_identity_conflict,
    expected_query_for_target,
    search_strategy_for_target,
    with_search_provenance,
)
from candidate_escalator import build_escalation_report
from decision import (
    LIKELY_PROFITABLE,
    NEGOTIATE,
    NEEDS_VERIFICATION,
    PRICE_FIXABLE,
    REJECTED,
    STRONG_CANDIDATE,
    calculate_economics,
    calculate_repair_expected_value,
    classify_deal,
    maximum_buy_price,
    negotiation_band,
    recommended_offer_price,
    required_discount_pct,
    score_evidence,
    target_search_query,
    valuation_basis_available,
)
from due_diligence import build_due_diligence
from liquidity import assess_liquidity
from ebay_browse import EbayAuthError, EbayBrowseClient
from entity_classifier import assess_entity
from llm_faults import (
    GeminiFaultClassifier,
    assess_repair_llm,
    should_deep_classify_repair,
)
from manual_source import load_manual_listings
from main import (
    _asking_price,
    _condition_slug,
    _is_allowed_country,
    _is_local_pickup_only,
    _listing_id,
    _seller_country,
    _web_url,
)
from market_advisors import SweetwaterAdvisorClient, refresh_price_advisor
from opportunity import (
    fee_drag,
    report_category,
    seller_opportunity,
    specialist_advantage,
    target_scan_lane,
    target_scan_priority,
)
from repair_costs import RepairEstimate, apply_diagnostic_reserve, assess_repair
from reverb_client import ReverbClient
from valuation import (
    Valuation,
    _not_actual_item,
    apply_advisor_ceiling,
    apply_retail_used_crosscheck,
    calibrate_underwriting_values,
    estimate_resale,
    matches_exact_target,
)
from web_sources import GeneralWebClient, load_sources


@dataclass
class RankedDeal:
    score: float
    source: str
    listing_id: int
    title: str
    asking: float
    purchase_tax: float
    shipping_both_ways: float
    resale: float
    market_value: float
    fast_sale_value: float
    downside_value: float
    liquidation_value: float
    repair: float
    profit: float
    roi_pct: float
    comp_n: int
    confidence: str
    match_score: float
    guide_title: str
    difficulty: str
    repair_summary: str
    repairability_score: float
    repair_path: str
    availability_n: int
    liquidity_score: Optional[float]
    liquidity_label: str
    country: str
    url: str
    notes: str
    exit_channel: str
    decision_tier: str
    decision_target: Optional[str]
    failed_gates: list[dict]
    closest_failed_gate: Optional[dict]
    evidence_score: float
    evidence_details: dict
    repair_cost_capped: bool
    repair_uncapped_cost: float
    category: str
    specialist_advantage: float
    fault_skill_score: float
    category_advantage: float
    seller_opportunity_score: float
    seller_signal_matches: list[str]
    flat_fee: float
    fee_drag_pct: Optional[float]
    fee_drag_flagged: bool
    fee_drag_penalty: float
    entity_type: str
    complete_probability: float
    entity_source: str
    entity_reasons: list[str]
    strategy: str
    repair_source: str
    diagnosis_confidence: str
    p_repair_success: float
    success_profit: float
    failure_profit: float
    expected_profit: float
    expected_roi_pct: float
    salvage_value: float
    labor_hours: float
    labor_cost: float
    economic_profit: float
    cash_at_risk: float
    max_buy_price: float
    offer_target: float
    required_discount_pct: float
    discount_band: str
    downside_profit: float
    expected_days_to_exit: Optional[float]
    capital_velocity: Optional[float]
    exit_options: dict
    transaction_risk: float
    seller_risk_matches: list[str]
    due_diligence: list[str]
    seller_symptoms: list[str]
    fault_hypotheses: list[dict]
    parts_estimate: float
    parts_source: str
    parts_confidence: float
    parts_available_now: Optional[bool]
    escalation_report: dict
    near_miss_classification: Optional[str]
    search_strategy: str
    search_query: str
    canonical_query: Optional[str]
    retrieval_alias: Optional[str]


@dataclass
class CategoryStats:
    evaluated: int = 0
    filtered: int = 0
    fully_priced: int = 0
    actionable: int = 0
    near_misses: int = 0
    evidence_total: float = 0.0
    repairability_total: float = 0.0
    sources: Counter = field(default_factory=Counter)

    def as_dict(self) -> dict:
        priced = max(self.fully_priced, 1)
        source_counts = dict(sorted(self.sources.items()))
        return {
            "evaluated": self.evaluated,
            "filtered": self.filtered,
            "fully_priced": self.fully_priced,
            "actionable": self.actionable,
            "win_rate_pct": round(
                100.0 * self.actionable / self.fully_priced, 1
            ) if self.fully_priced else 0.0,
            "near_misses": self.near_misses,
            "average_evidence": round(self.evidence_total / priced, 1),
            "average_repairability_pct": round(
                100.0 * self.repairability_total / priced, 1
            ),
            "reverb_evaluated": self.sources.get("reverb", 0),
            "ebay_evaluated": self.sources.get("ebay", 0),
            "other_source_evaluated": sum(
                count for source, count in self.sources.items()
                if source not in {"reverb", "ebay"}
            ),
            "sources": source_counts,
        }


def _matches_exact_target(listing: dict, query: str) -> bool:
    return matches_exact_target(listing, query)


def _matches_target_retrieval(
    listing: dict,
    canonical_query: str,
    retrieval_alias: Optional[str] = None,
) -> bool:
    if _matches_exact_target(listing, canonical_query):
        return True
    if alias_identity_conflict(listing, canonical_query, retrieval_alias):
        return False
    return bool(
        retrieval_alias
        and _matches_exact_target(listing, retrieval_alias)
    )


def _rank(
    profit: float,
    roi: float,
    comps: int = 0,
    difficulty: str = "easy",
    confidence: str = "fuzzy",
    active_only: bool = False,
    liquidity_score: Optional[float] = None,
    repairability_score: Optional[float] = None,
    evidence_score: Optional[float] = None,
    specialist_score: Optional[float] = None,
    seller_score: float = 0.0,
    fee_drag_penalty: float = 0.0,
    transaction_risk: float = 0.0,
    capital_velocity: Optional[float] = None,
) -> float:
    # Preserve the legacy call contract for scripts importing this helper.
    # Availability and comp count provide no liquidity credit; turnover can.
    del comps, confidence, active_only
    if evidence_score is None:
        evidence_score = 40.0
        if liquidity_score is not None:
            evidence_score = min(100.0, 40.0 + 80.0 * liquidity_score)
    effort = {"easy": 1.0, "moderate": 0.65, "hard": 0.25, "uneconomic": 0.0}.get(
        difficulty, 0.4
    )
    profit_score = min(max(profit, 0.0) / 250.0, 1.0)
    roi_score = min(max(roi, 0.0) / 100.0, 1.0)
    evidence = max(0.0, min(evidence_score / 100.0, 1.0))
    repairability = max(
        0.0,
        min(repairability_score if repairability_score is not None else effort, 1.0),
    )
    specialist = max(0.0, min(
        specialist_score if specialist_score is not None else 0.5, 1.0
    ))
    seller = max(0.0, min(seller_score, 1.0))
    raw = 100 * (
        0.28 * profit_score
        + 0.14 * roi_score
        + 0.20 * evidence
        + 0.14 * repairability
        + 0.16 * specialist
        + 0.05 * effort
        + 0.03 * seller
    )
    if capital_velocity is not None:
        raw += min(max(capital_velocity, 0.0) / 0.02, 1.0) * 8.0
    raw -= max(0.0, min(transaction_risk, 1.0)) * 10.0
    return round(max(raw - max(fee_drag_penalty, 0.0), 0.0), 1)


def _record_gate_audit(audit: Optional[Counter], decision) -> None:
    if audit is None or not decision.target_tier:
        return
    audit[f"gate_target::{decision.target_tier}"] += 1
    for gate in decision.failed_gates:
        audit[f"gate_failed::{decision.target_tier}::{gate.name}"] += 1
    if decision.closest_failed_gate is not None:
        audit[
            f"closest_gate::{decision.target_tier}::"
            f"{decision.closest_failed_gate.name}"
        ] += 1


def _candidate(
    listing: dict,
    source: str,
    product_type: str,
    reverb: ReverbClient,
    ebay: Optional[EbayBrowseClient],
    classifier: Optional[GeminiFaultClassifier],
    cache_conn,
    audit: Optional[Counter] = None,
    near_misses: Optional[list[RankedDeal]] = None,
    rejection_log: Optional[list[dict]] = None,
    decision_log: Optional[list[dict]] = None,
    expected_query: Optional[str] = None,
    retrieval_alias: Optional[str] = None,
    asking_limit: Optional[float] = None,
    outbound_shipping: Optional[float] = None,
    diagnostic_reserve: Optional[float] = None,
    category_stats: Optional[CategoryStats] = None,
    require_repair_fault: bool = False,
) -> Optional[RankedDeal]:
    def reject(
        reason: str,
        *,
        log_rejection: bool = True,
        count_as_filter: bool = True,
    ) -> None:
        if audit is not None:
            audit[reason] += 1
        if category_stats is not None and count_as_filter:
            category_stats.filtered += 1
        if rejection_log is not None and log_rejection:
            rejection_log.append({
                "kind": "hard_filter",
                "reason": reason,
                "source": source,
                "listing_id": _listing_id(listing),
                "title": listing.get("title") or "",
                "url": _web_url(listing) or "",
                "search_strategy": listing.get("_search_strategy"),
                "search_query": listing.get("_search_query"),
                "canonical_query": listing.get("_canonical_query") or expected_query,
                "retrieval_alias": listing.get("_retrieval_alias") or retrieval_alias,
            })

    if expected_query and not _matches_target_retrieval(
        listing, expected_query, retrieval_alias
    ):
        reject("target_mismatch")
        return None

    listing_id = _listing_id(listing)
    if source == "reverb" and listing_id is not None:
        full = reverb.get_listing(listing_id)
        if full:
            listing = {**listing, **full}
    asking = _asking_price(listing)
    asking_limit = asking_limit or config.MAX_ASKING_PRICE
    if listing_id is None or asking is None or asking > asking_limit:
        reject("invalid_or_over_price")
        return None
    if not _is_allowed_country(listing):
        reject("international")
        return None
    if source == "ebay" and ebay is not None and listing.get("ebay_item_id"):
        details = ebay.get_item_details(listing["ebay_item_id"])
        if details:
            listing = {**listing, **details}
    if expected_query and not _matches_target_retrieval(
        listing, expected_query, retrieval_alias
    ):
        reject("hydrated_target_mismatch")
        return None
    if expected_query:
        listing = {
            **listing,
            "_expected_query": expected_query,
            "_retrieval_alias": retrieval_alias,
        }
    if (
        not config.ALLOW_LOCAL_PICKUP_ONLY
        and _is_local_pickup_only(listing)
    ):
        reject("local_pickup_only")
        return None
    if _not_actual_item(listing):
        reject("component_or_accessory")
        return None
    entity = assess_entity(
        listing,
        expected_query=expected_query,
        classifier=classifier,
        store_conn=cache_conn,
    )
    if not entity.valuation_allowed:
        reject(f"entity_rejected::{entity.entity_type}")
        if rejection_log is not None:
            rejection_log.append({
                "kind": "entity_gate",
                "reason": "; ".join(entity.reasons),
                "source": source,
                "listing_id": listing_id,
                "title": listing.get("title") or "",
                "url": _web_url(listing) or "",
                "search_strategy": listing.get("_search_strategy"),
                "search_query": listing.get("_search_query"),
                "canonical_query": listing.get("_canonical_query") or expected_query,
                "retrieval_alias": listing.get("_retrieval_alias") or retrieval_alias,
                **entity.as_dict(),
            })
        return None

    val = estimate_resale(reverb, listing, browse_client=ebay)
    product_key = expected_query or val.guide_id or val.guide_title or ""
    advisor = None
    if product_key:
        advisors = store.market_history(cache_conn, str(product_key)).get(
            "advisors", []
        )
        advisor = next(iter(advisors), None)
        val = apply_advisor_ceiling(val, advisor)
        val = apply_retail_used_crosscheck(
            val, config.RETAIL_USED_CROSSCHECKS.get(expected_query or "")
        )
        for market_source, market in val.market_inventory.items():
            if store.market_snapshot_due(
                cache_conn,
                str(product_key),
                source=market_source,
                min_hours=0.1,
            ):
                store.record_market_snapshot(
                    cache_conn,
                    str(product_key),
                    market_source,
                    market.get("inventory") or [],
                    complete=bool(market.get("complete")),
                )
        liquidity = assess_liquidity(cache_conn, str(product_key))
    else:
        liquidity = assess_liquidity(cache_conn, "")
    val = calibrate_underwriting_values(val)
    evidence = score_evidence(val, advisor, liquidity)
    if val.est_resale is None:
        reject("no_product_valuation")
        return None
    if not valuation_basis_available(val, advisor):
        reject("insufficient_obtainable_evidence")
        return None

    condition = _condition_slug(listing)
    keyword_repair = assess_repair(product_type, condition, listing)
    use_deep_repair = should_deep_classify_repair(
        condition=condition,
        asking=asking,
        fast_sale_value=float(val.fast_sale_value or val.est_resale),
        keyword_estimate=keyword_repair,
        force=require_repair_fault,
    )
    if audit is not None:
        audit[
            "deep_repair_analysis" if use_deep_repair
            else "deterministic_repair_prefilter"
        ] += 1
    repair_est: RepairEstimate = assess_repair_llm(
        product_type,
        condition,
        listing,
        classifier if use_deep_repair else None,
        store_conn=cache_conn,
    )
    repair_est = apply_diagnostic_reserve(
        repair_est, condition, diagnostic_reserve
    )
    if require_repair_fault and not repair_est.faults:
        reject("repair_hunter_no_fault")
        return None
    if not repair_est.repairable:
        reject("not_repairable")
        return None
    if (
        config.REQUIRE_SPECIFIC_FAULT
        and condition == "non-functioning"
        and not repair_est.faults
    ):
        reject("no_specific_fault")
        return None

    fast_sale_value = float(val.fast_sale_value or val.est_resale)
    downside_value = float(
        val.liquidation_value or val.downside_value or fast_sale_value
    )
    economics = calculate_economics(
        listing=listing,
        source=source,
        product_type=product_type,
        asking=asking,
        resale=fast_sale_value,
        repair=repair_est.cost,
        outbound_shipping=outbound_shipping,
        optimize_exit=True,
    )
    expected_value = calculate_repair_expected_value(
        listing=listing,
        source=source,
        product_type=product_type,
        asking=asking,
        resale=fast_sale_value,
        repair=repair_est,
        economics=economics,
        outbound_shipping=outbound_shipping,
    )
    due_diligence = build_due_diligence(
        listing, product_type, repair_est, entity
    )
    seller_signal = seller_opportunity(listing, source)
    profit, roi = economics.profit, economics.roi_pct
    max_buy = maximum_buy_price(asking, expected_value, source)
    required_discount = required_discount_pct(asking, max_buy)
    discount_band = negotiation_band(required_discount)
    offer_target = recommended_offer_price(asking, max_buy, source)
    downside_economics = calculate_economics(
        listing=listing,
        source=source,
        product_type=product_type,
        asking=asking,
        resale=downside_value,
        repair=repair_est.cost,
        outbound_shipping=outbound_shipping,
        optimize_exit=True,
    )
    decision = classify_deal(
        val=val,
        evidence=evidence,
        profit=profit,
        roi_pct=roi,
        repair=repair_est,
        listing_active=listing.get("listing_active") is not False,
        expected_value=expected_value,
        entity_probability=entity.complete_probability,
        transaction_risk=seller_signal.transaction_risk,
        required_discount=required_discount,
        downside_profit=downside_economics.profit,
    )
    specialist = specialist_advantage(
        repair_est, product_type, listing=listing
    )
    drag = fee_drag(expected_value.expected_cash_profit, economics.exit_channel)
    expected_days = liquidity.median_observed_days
    capital_velocity = (
        expected_value.expected_cash_profit
        / max(expected_value.cash_at_risk * expected_days, 1.0)
        if expected_days is not None and expected_days > 0 else None
    )
    if category_stats is not None:
        category_stats.fully_priced += 1
        category_stats.evidence_total += evidence.total
        category_stats.repairability_total += repair_est.repairability_score
        if (
            decision.target_tier in {STRONG_CANDIDATE, LIKELY_PROFITABLE}
            and len(decision.failed_gates) == 1
        ):
            category_stats.near_misses += 1
    _record_gate_audit(audit, decision)
    decision_record = {
        "source": source,
        "listing_id": listing_id,
        "title": listing.get("title") or "",
        "url": _web_url(listing) or "",
        "decision_tier": decision.tier,
        "asking": round(asking, 2),
        "resale": economics.resale,
        "market_value": val.market_value,
        "fast_sale_value": fast_sale_value,
        "downside_value": downside_value,
        "repair": repair_est.cost,
        "profit": round(profit, 2),
        "roi_pct": round(roi, 1),
        "evidence_score": evidence.total,
        "category": specialist.category,
        "repairability_score": repair_est.repairability_score,
        "repair_source": repair_est.source,
        "diagnosis_confidence": repair_est.diagnosis_confidence,
        "entity_type": entity.entity_type,
        "complete_probability": entity.complete_probability,
        "entity_source": entity.source,
        "entity_reasons": list(entity.reasons),
        "strategy": expected_value.strategy,
        "p_repair_success": expected_value.p_success,
        "success_profit": expected_value.success_profit,
        "failure_profit": expected_value.failure_profit,
        "expected_profit": expected_value.expected_cash_profit,
        "expected_roi_pct": expected_value.expected_roi_pct,
        "economic_profit": expected_value.economic_profit,
        "max_buy_price": max_buy,
        "required_discount_pct": required_discount,
        "discount_band": discount_band,
        "offer_target": offer_target,
        "downside_profit": downside_economics.profit,
        "specialist_advantage": specialist.score,
        "fault_skill_score": specialist.fault_skill,
        "category_advantage": specialist.category_advantage,
        "seller_opportunity_score": seller_signal.score,
        "seller_signal_matches": list(seller_signal.matches),
        "transaction_risk": seller_signal.transaction_risk,
        "seller_risk_matches": list(seller_signal.risk_matches),
        "due_diligence": due_diligence,
        "fee_drag_pct": (
            round(drag.profit_ratio * 100.0, 2)
            if drag.profit_ratio is not None else None
        ),
        "fee_drag_flagged": drag.flagged,
        "search_strategy": str(listing.get("_search_strategy") or "unknown"),
        "search_query": str(listing.get("_search_query") or ""),
        "canonical_query": listing.get("_canonical_query") or expected_query,
        "retrieval_alias": listing.get("_retrieval_alias"),
        **decision.diagnostics_dict(),
    }
    if decision_log is not None:
        decision_log.append(decision_record)
    if decision.tier == REJECTED and rejection_log is not None:
        rejection_log.append({
            "kind": "decision",
            "reason": "; ".join(decision.reasons),
            **decision_record,
        })
    if decision.tier == REJECTED and expected_value.expected_cash_profit > 0:
        reject(
            "decision_rejected",
            log_rejection=False,
            count_as_filter=False,
        )
        return None
    notes = val.notes
    if decision.reasons:
        decision_notes = "; ".join(decision.reasons)
        notes = f"{notes}; {decision_notes}" if notes else decision_notes
    if repair_est.cost_capped:
        cap_note = (
            f"repair estimate capped at ${repair_est.cost:.0f}; "
            f"uncapped model ${repair_est.uncapped_cost:.0f}"
        )
        notes = f"{notes}; {cap_note}" if notes else cap_note
    if economics.transaction_cost > val.est_resale * config.SHIPPING_DRAG_RATIO:
        shipping_note = (
            f"transaction/shipping cost is "
            f"{economics.transaction_cost / val.est_resale:.0%} of resale"
        )
        notes = f"{notes}; {shipping_note}" if notes else shipping_note
    if roi >= config.MARGIN_SUSPICIOUS_PCT:
        warning = "implausibly high ROI; verify match"
        notes = f"{notes}; {warning}" if notes else warning
    if seller_signal.matches:
        signal_note = "information asymmetry: " + ", ".join(seller_signal.matches)
        notes = f"{notes}; {signal_note}" if notes else signal_note
    if seller_signal.risk_matches:
        risk_note = "transaction risk: " + ", ".join(seller_signal.risk_matches)
        notes = f"{notes}; {risk_note}" if notes else risk_note
    if drag.flagged:
        drag_note = (
            f"flat fee is {drag.profit_ratio:.1%} of expected profit"
        )
        notes = f"{notes}; {drag_note}" if notes else drag_note

    escalation_report = build_escalation_report(
        valuation=val,
        evidence=evidence,
        liquidity=liquidity,
        repair=repair_est,
        required_discount_pct=required_discount,
        discount_band=discount_band,
        entity=entity,
        expected_value=expected_value,
    )

    result = RankedDeal(
        score=_rank(
            expected_value.expected_cash_profit,
            expected_value.expected_roi_pct,
            0,
            repair_est.difficulty,
            val.confidence,
            evidence_score=evidence.total,
            repairability_score=repair_est.repairability_score,
            specialist_score=specialist.score,
            seller_score=seller_signal.score,
            fee_drag_penalty=drag.rank_penalty,
            transaction_risk=seller_signal.transaction_risk,
            capital_velocity=capital_velocity,
        ),
        source=source,
        listing_id=listing_id,
        title=listing.get("title") or "",
        asking=round(asking, 2),
        purchase_tax=economics.purchase_tax,
        shipping_both_ways=economics.transaction_cost,
        resale=economics.resale,
        market_value=float(val.market_value or fast_sale_value),
        fast_sale_value=fast_sale_value,
        downside_value=downside_value,
        liquidation_value=downside_value,
        repair=repair_est.cost,
        profit=round(profit, 2),
        roi_pct=round(roi, 1),
        comp_n=val.comp_n,
        confidence=val.confidence,
        match_score=round(val.match_score, 1),
        guide_title=val.guide_title or "",
        difficulty=repair_est.difficulty,
        repair_summary=repair_est.summary,
        repairability_score=repair_est.repairability_score,
        repair_path=repair_est.repair_path,
        availability_n=liquidity.availability_n,
        liquidity_score=liquidity.score,
        liquidity_label=liquidity.label,
        country=_seller_country(listing),
        url=_web_url(listing) or "",
        notes=notes,
        exit_channel=economics.exit_channel,
        decision_tier=decision.tier,
        decision_target=decision.target_tier,
        failed_gates=[gate.as_dict() for gate in decision.failed_gates],
        closest_failed_gate=(
            decision.closest_failed_gate.as_dict()
            if decision.closest_failed_gate else None
        ),
        evidence_score=evidence.total,
        evidence_details=evidence.as_dict(),
        repair_cost_capped=repair_est.cost_capped,
        repair_uncapped_cost=repair_est.uncapped_cost,
        category=specialist.category,
        specialist_advantage=specialist.score,
        fault_skill_score=specialist.fault_skill,
        category_advantage=specialist.category_advantage,
        seller_opportunity_score=seller_signal.score,
        seller_signal_matches=list(seller_signal.matches),
        flat_fee=drag.flat_fee,
        fee_drag_pct=(
            round(drag.profit_ratio * 100.0, 2)
            if drag.profit_ratio is not None else None
        ),
        fee_drag_flagged=drag.flagged,
        fee_drag_penalty=drag.rank_penalty,
        entity_type=entity.entity_type,
        complete_probability=entity.complete_probability,
        entity_source=entity.source,
        entity_reasons=list(entity.reasons),
        strategy=expected_value.strategy,
        repair_source=repair_est.source,
        diagnosis_confidence=repair_est.diagnosis_confidence,
        p_repair_success=expected_value.p_success,
        success_profit=expected_value.success_profit,
        failure_profit=expected_value.failure_profit,
        expected_profit=expected_value.expected_cash_profit,
        expected_roi_pct=expected_value.expected_roi_pct,
        salvage_value=expected_value.salvage_value,
        labor_hours=expected_value.labor_hours,
        labor_cost=expected_value.labor_cost,
        economic_profit=expected_value.economic_profit,
        cash_at_risk=expected_value.cash_at_risk,
        max_buy_price=max_buy,
        offer_target=offer_target,
        required_discount_pct=required_discount,
        discount_band=discount_band,
        downside_profit=downside_economics.profit,
        expected_days_to_exit=expected_days,
        capital_velocity=(round(capital_velocity, 6) if capital_velocity is not None else None),
        exit_options=economics.exit_options,
        transaction_risk=seller_signal.transaction_risk,
        seller_risk_matches=list(seller_signal.risk_matches),
        due_diligence=due_diligence,
        seller_symptoms=list(repair_est.seller_symptoms),
        fault_hypotheses=list(repair_est.fault_hypotheses),
        parts_estimate=repair_est.parts_estimate,
        parts_source=repair_est.parts_source,
        parts_confidence=repair_est.parts_confidence,
        parts_available_now=repair_est.parts_available_now,
        escalation_report=escalation_report,
        near_miss_classification=decision.near_miss_classification,
        search_strategy=str(listing.get("_search_strategy") or "unknown"),
        search_query=str(listing.get("_search_query") or ""),
        canonical_query=listing.get("_canonical_query") or expected_query,
        retrieval_alias=listing.get("_retrieval_alias"),
    )
    if (
        expected_value.expected_cash_profit <= 0
        and decision.tier != NEGOTIATE
    ):
        reject(
            "negative_margin",
            log_rejection=False,
            count_as_filter=False,
        )
        if near_misses is not None:
            near_misses.append(result)
        return None
    if audit is not None and expected_value.expected_cash_profit > 0:
        audit["positive_expected_value"] += 1
    if category_stats is not None and decision.tier in {
        STRONG_CANDIDATE, LIKELY_PROFITABLE
    }:
        category_stats.actionable += 1
    return result


def _print_report(deals: list[RankedDeal], limit: int) -> None:
    strong = [d for d in deals if d.decision_tier == STRONG_CANDIDATE]
    likely = [d for d in deals if d.decision_tier == LIKELY_PROFITABLE]
    negotiate = [d for d in deals if d.decision_tier == NEGOTIATE]
    review = [d for d in deals if d.decision_tier == NEEDS_VERIFICATION]
    print(f"\nBUY NOW ({len(strong)})")
    for i, d in enumerate(sorted(strong, key=lambda x: x.score, reverse=True)[:limit], 1):
        print(
            f"{i:2}. score={d.score:4.1f} EV=${d.expected_profit:7.2f} "
            f"EV-ROI={d.expected_roi_pct:6.1f}% success=${d.success_profit:7.2f} "
            f"[{d.source}] ask=${d.asking:.2f} tax=${d.purchase_tax:.2f} "
            f"costs=${d.shipping_both_ways:.2f} resale=${d.resale:.2f} "
            f"exit={d.exit_channel} evidence={d.evidence_score:.1f}"
        )
        print(f"    {d.title}")
        print(f"    repair ${d.repair:.2f} [{d.difficulty}]: {d.repair_summary}")
        print(
            f"    p(success)={d.p_repair_success:.0%}; repairability={d.repairability_score:.0%} path={d.repair_path}; "
            f"specialist={d.specialist_advantage:.0%}; liquidity={d.liquidity_label}"
        )
        print(
            f"    max buy=${d.max_buy_price:.2f}; offer=${d.offer_target:.2f}; "
            f"discount={d.required_discount_pct:.1f}% ({d.discount_band}); "
            f"downside=${d.downside_profit:.2f}"
        )
        print(
            f"    values: market=${d.market_value:.2f}; "
            f"fast=${d.fast_sale_value:.2f}; liquidation=${d.liquidation_value:.2f}"
        )
        print(f"    match: {d.guide_title} ({d.match_score:.0f})")
        if d.notes:
            print(f"    notes: {d.notes}")
        print(f"    {d.url}")
    print(f"\nOFFER ({len(likely)})")
    print("Credible opportunity below the displayed walk-away price.")
    for i, d in enumerate(sorted(likely, key=lambda x: x.score, reverse=True)[:limit], 1):
        print(
            f"{i:2}. score={d.score:4.1f} EV=${d.expected_profit:7.2f} "
            f"EV-ROI={d.expected_roi_pct:6.1f}% success=${d.success_profit:7.2f} "
            f"[{d.source}] ask=${d.asking:.2f} tax=${d.purchase_tax:.2f} "
            f"costs=${d.shipping_both_ways:.2f} resale=${d.resale:.2f} "
            f"exit={d.exit_channel} evidence={d.evidence_score:.1f}"
        )
        print(f"    {d.title}")
        print(
            f"    repair ${d.repair:.2f} [{d.difficulty}]: {d.repair_summary}; "
            f"p(success)={d.p_repair_success:.0%}; "
            f"specialist={d.specialist_advantage:.0%}"
        )
        print(f"    offer=${d.offer_target:.2f}; walk-away=${d.max_buy_price:.2f}")
        print(
            f"    required discount={d.required_discount_pct:.1f}% "
            f"({d.discount_band}); downside=${d.downside_profit:.2f}"
        )
        if d.closest_failed_gate:
            print(
                f"    closest to {d.decision_target}: "
                f"{_gate_summary(d.closest_failed_gate)}"
            )
        print(f"    evidence: {d.notes or d.liquidity_label}")
        for bullet in d.escalation_report.get("evidence_bullets", ()):
            print(f"    - {bullet}")
        print(f"    {d.url}")
    print(f"\nNEGOTIATE ({len(negotiate)})")
    print("Seller-contact leads only; acquisition is not yet approved.")
    for i, d in enumerate(
        sorted(negotiate, key=lambda x: x.required_discount_pct)[:limit], 1
    ):
        print(
            f"{i:2}. [{d.source}/{d.search_strategy}] ask=${d.asking:.2f} "
            f"target=${d.offer_target:.2f} hard ceiling=${d.max_buy_price:.2f} "
            f"gap={d.required_discount_pct:.1f}% evidence={d.evidence_score:.1f}"
        )
        print(f"    {d.title}")
        print(
            f"    at-ask EV=${d.expected_profit:.2f}; "
            f"classification={d.near_miss_classification or PRICE_FIXABLE}"
        )
        blockers = d.escalation_report.get("underwriting_blockers") or []
        if blockers:
            print(f"    approval blockers: {'; '.join(blockers)}")
        print(
            f"    found via {d.search_strategy}: {d.search_query or d.canonical_query}"
        )
        print(f"    {d.url}")
    print(f"\nVERIFY / WATCH ({len(review)})")
    for d in sorted(review, key=lambda x: x.score, reverse=True)[: min(limit, 10)]:
        print(
            f"- {d.strategy} score={d.score:4.1f} EV=${d.expected_profit:7.2f} "
            f"EV-ROI={d.expected_roi_pct:6.1f}% "
            f"[{d.source}/{d.confidence}/{d.exit_channel}] evidence={d.evidence_score:.1f} {d.title}"
        )
        print(f"  {d.notes or d.repair_summary} | {d.url}")
        print(
            f"  entity={d.entity_type}/{d.complete_probability:.0%}; "
            f"p(success)={d.p_repair_success:.0%} ({d.repair_path}); "
            f"specialist={d.specialist_advantage:.0%}; {d.liquidity_label}"
        )
        if d.closest_failed_gate:
            print(
                f"  closest to {d.decision_target}: "
                f"{_gate_summary(d.closest_failed_gate)}"
            )
        if d.near_miss_classification:
            print(f"  classification: {d.near_miss_classification}")


def _gate_summary(gate: dict) -> str:
    unit = gate.get("unit") or ""
    actual = gate.get("actual")
    threshold = gate.get("threshold")
    if unit == "boolean":
        return f"{gate.get('label')}: {actual} (need {threshold})"
    if unit == "$":
        return f"{gate.get('label')} ${actual:.2f} vs ${threshold:.2f}"
    return f"{gate.get('label')} {actual}{unit} vs {threshold}{unit}"


def _print_gate_histograms(audit: Counter) -> None:
    failed = [
        (key.split("::", 2)[1:], count)
        for key, count in audit.items()
        if key.startswith("gate_failed::")
    ]
    closest = [
        (key.split("::", 2)[1:], count)
        for key, count in audit.items()
        if key.startswith("closest_gate::")
    ]
    if failed:
        print("\nGATE FAILURE HISTOGRAM")
        for (target, gate), count in sorted(
            failed, key=lambda item: (-item[1], item[0][0], item[0][1])
        ):
            print(f"- toward {target.replace('_', ' ')}: {gate}={count}")
    if closest:
        print("\nCLOSEST FAILED GATE")
        for (target, gate), count in sorted(
            closest, key=lambda item: (-item[1], item[0][0], item[0][1])
        ):
            print(f"- toward {target.replace('_', ' ')}: {gate}={count}")


def _print_one_gate_near_misses(decisions: list[dict], limit: int = 10) -> None:
    rows = [
        row for row in decisions
        if row.get("target_tier") in {STRONG_CANDIDATE, LIKELY_PROFITABLE}
        and len(row.get("failed_gates") or []) == 1
    ]
    rows.sort(
        key=lambda row: (
            (row.get("closest_failed_gate") or {}).get("distance", math.inf),
            -float(row.get("profit") or 0.0),
        )
    )
    if not rows:
        return
    print("\nONE-GATE NEAR MISSES")
    for row in rows[:limit]:
        gate = row["closest_failed_gate"]
        print(
            f"- toward {row['target_tier'].replace('_', ' ')}: "
            f"{_gate_summary(gate)} | profit=${row['profit']:.2f} "
            f"roi={row['roi_pct']:.1f}% [{row['source']}]"
        )
        print(f"  {row['title']} | {row['url']}")


def _near_miss_classification(decisions: list[dict]) -> dict[str, int]:
    rows = [
        row for row in decisions
        if row.get("target_tier")
        and len(row.get("failed_gates") or []) == 1
        and row.get("near_miss_classification")
    ]
    return dict(sorted(Counter(
        str(row["near_miss_classification"]) for row in rows
    ).items()))


def _print_near_miss_classification(decisions: list[dict]) -> None:
    summary = _near_miss_classification(decisions)
    if not summary:
        return
    print(f"\nNEAR-MISS CLASSIFICATION ({sum(summary.values())} single-gate rows)")
    for classification, count in sorted(
        summary.items(), key=lambda item: (-item[1], item[0])
    ):
        print(f"- {classification}: {count}")


def _acquisition_performance(
    evaluated: Counter,
    decisions: list[dict],
) -> list[dict]:
    rows: list[dict] = []
    for strategy in sorted(set(evaluated) | {
        str(row.get("search_strategy") or "unknown") for row in decisions
    }):
        priced = [
            row for row in decisions
            if str(row.get("search_strategy") or "unknown") == strategy
        ]
        approved = sum(
            row.get("decision_tier") in {STRONG_CANDIDATE, LIKELY_PROFITABLE}
            for row in priced
        )
        discounts = [
            float(row["required_discount_pct"])
            for row in priced if row.get("required_discount_pct") is not None
        ]
        rows.append({
            "strategy": strategy,
            "evaluated": int(evaluated.get(strategy, 0)),
            "fully_priced": len(priced),
            "buy": sum(row.get("decision_tier") == STRONG_CANDIDATE for row in priced),
            "offer": sum(row.get("decision_tier") == LIKELY_PROFITABLE for row in priced),
            "negotiate": sum(row.get("decision_tier") == NEGOTIATE for row in priced),
            "approved": approved,
            "approved_rate_pct": round(100.0 * approved / len(priced), 2) if priced else 0.0,
            "avg_required_discount": round(sum(discounts) / len(discounts), 1) if discounts else None,
        })
    return rows


def _print_acquisition_performance(rows: list[dict]) -> None:
    if not rows:
        return
    print("\nACQUISITION-LANE PERFORMANCE (CURRENT RUN)")
    for row in rows:
        discount = (
            f"{row['avg_required_discount']:.1f}%"
            if row["avg_required_discount"] is not None else "unknown"
        )
        print(
            f"- {row['strategy']}: evaluated={row['evaluated']} "
            f"priced={row['fully_priced']} buy={row['buy']} "
            f"offer={row['offer']} negotiate={row['negotiate']} "
            f"approved={row['approved_rate_pct']:.2f}% "
            f"avg required discount={discount}"
        )


def _print_category_report(category_stats: dict[str, CategoryStats]) -> None:
    if not category_stats:
        return
    print("\nCATEGORY REPORT")
    order = ("synth/keyboard", "pro-audio", "DJ", "amps", "pedals/processors", "other")
    for category in order:
        stats = category_stats.get(category)
        if stats is None or not (stats.evaluated or stats.filtered):
            continue
        row = stats.as_dict()
        source_text = ", ".join(
            f"{source}={count}" for source, count in row["sources"].items()
        ) or "none"
        print(
            f"- {category}: evaluated={row['evaluated']} filtered={row['filtered']} "
            f"priced={row['fully_priced']} actionable={row['actionable']} "
            f"win={row['win_rate_pct']:.1f}% near-miss={row['near_misses']}"
        )
        print(
            f"  avg evidence={row['average_evidence']:.1f} "
            f"avg repairability={row['average_repairability_pct']:.1f}% | "
            f"Reverb={row['reverb_evaluated']} eBay={row['ebay_evaluated']} "
            f"other={row['other_source_evaluated']} ({source_text})"
        )


def _identity_precision(deals: list[RankedDeal]) -> dict:
    """Automated precision proxy; human-audited precision remains ground truth."""
    positive = [
        deal for deal in deals
        if deal.decision_tier in {
            STRONG_CANDIDATE, LIKELY_PROFITABLE, NEGOTIATE,
            NEEDS_VERIFICATION,
        }
    ]
    actionable = [
        deal for deal in positive
        if deal.decision_tier in {STRONG_CANDIDATE, LIKELY_PROFITABLE}
    ]

    def high_confidence(deal: RankedDeal) -> bool:
        return (
            deal.entity_type in {
                "complete_unit", "complete_pair", "complete_bundle"
            }
            and deal.complete_probability
            >= config.MIN_COMPLETE_PRODUCT_PROBABILITY_FOR_ACTION
        )

    positive_valid = sum(high_confidence(deal) for deal in positive)
    actionable_valid = sum(high_confidence(deal) for deal in actionable)
    return {
        "method": "automated_entity_gate_proxy_not_human_ground_truth",
        "positive_alerts": len(positive),
        "positive_high_confidence_complete": positive_valid,
        "positive_precision_pct": round(
            100.0 * positive_valid / len(positive), 1
        ) if positive else None,
        "offer_buy_alerts": len(actionable),
        "offer_buy_high_confidence_complete": actionable_valid,
        "offer_buy_precision_pct": round(
            100.0 * actionable_valid / len(actionable), 1
        ) if actionable else None,
        "negotiate_alerts": sum(
            deal.decision_tier == NEGOTIATE for deal in positive
        ),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Rank current music-gear repair flips")
    parser.add_argument("--reverb-per-condition", type=int, default=8)
    parser.add_argument("--reverb-pages", type=int, default=1)
    parser.add_argument("--ebay-per-query", type=int, default=15)
    parser.add_argument("--ebay-pages", type=int, default=1)
    parser.add_argument(
        "--candidate-cap",
        type=int,
        default=20,
        help="maximum cheapest unique listings to evaluate per exact model",
    )
    parser.add_argument(
        "--deep",
        action="store_true",
        help="search newest and lowest-price inventory with pagination",
    )
    parser.add_argument(
        "--lane",
        choices=("all", "fast", "discovery", "repair", "mislisting"),
        default="all",
        help="scan the frequent exact-model lane, discovery lane, or both",
    )
    parser.add_argument(
        "--models-only",
        action="store_true",
        help="scan only the exact-model watchlist, skipping broad discovery queries",
    )
    parser.add_argument(
        "--match",
        action="append",
        default=[],
        help="scan targets containing this text; repeat for multiple groups",
    )
    parser.add_argument("--limit", type=int, default=20)
    parser.add_argument(
        "--target-start", type=int, default=1,
        help="first 1-based config.TARGETS index to scan",
    )
    parser.add_argument(
        "--target-end", type=int,
        help="last 1-based config.TARGETS index to scan",
    )
    parser.add_argument(
        "--list-targets",
        action="store_true",
        help="print the configured shippable-equipment watchlist and exit",
    )
    parser.add_argument("--json", dest="json_path")
    parser.add_argument(
        "--diagnostics-json",
        default="scan_diagnostics.json",
        help="write rejection records and gate histograms (default: scan_diagnostics.json)",
    )
    parser.add_argument(
        "--web-sources",
        default=config.WEB_SOURCES_FILE,
        help="JSON file of public structured-web sources",
    )
    parser.add_argument("--no-web", action="store_true")
    parser.add_argument(
        "--manual-json",
        help="user-supplied listing facts; no marketplace pages are fetched",
    )
    parser.add_argument(
        "--no-gemini",
        action="store_true",
        help="use deterministic fault rules only (useful while LLM quota is exhausted)",
    )
    source_group = parser.add_mutually_exclusive_group()
    source_group.add_argument("--no-ebay", action="store_true")
    source_group.add_argument(
        "--ebay-only",
        action="store_true",
        help="skip Reverb deal searches; Reverb product data is still used for valuation",
    )
    source_group.add_argument(
        "--manual-only",
        action="store_true",
        help="source candidates only from --manual-json; valuation APIs still run",
    )
    args = parser.parse_args()

    if args.list_targets:
        for index, target in enumerate(config.TARGETS, 1):
            outbound = float(target.get(
                "outbound_shipping",
                config.SHIPPING_BY_TYPE.get(
                    target["product_type"], config.DEFAULT_SHIPPING_COST
                ),
            ))
            enabled = outbound <= config.MAX_TARGET_OUTBOUND_SHIPPING
            lane = target_scan_lane(index, target)
            strategy = search_strategy_for_target(
                target, index, config.BROAD_TARGET_COUNT
            )
            status = (
                "shipping-filtered" if not enabled
                else "disabled-low-value" if lane == "disabled"
                else f"{lane}-lane"
            )
            print(
                f"{index:3}. {target['query']} | search={target_search_query(target)} | "
                f"strategy={strategy} | {target['product_type']} | "
                f"max ask=${float(target.get('price_max', config.MAX_ASKING_PRICE)):.0f} | "
                f"outbound=${outbound:.0f} | {status}"
            )
        return

    if args.manual_only and not args.manual_json:
        parser.error("--manual-only requires --manual-json")
    try:
        manual_listings = (
            load_manual_listings(
                args.manual_json,
                config.TARGETS[config.BROAD_TARGET_COUNT :],
            )
            if args.manual_json
            else []
        )
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        parser.error(f"invalid manual intake: {exc}")
    manual_by_target: dict[str, list[dict]] = {}
    for listing in manual_listings:
        manual_by_target.setdefault(listing["_expected_query"].casefold(), []).append(
            listing
        )

    cache_conn = store.connect()
    store.init_db(cache_conn)
    owned = {
        row["listing_id"] for row in store.open_flips(cache_conn)
        if row["listing_id"] is not None
    }
    classifier = (
        GeminiFaultClassifier()
        if config.LLM_FAULTS_ENABLED and not args.no_gemini
        else None
    )
    ebay = None
    if config.EBAY_SOURCE_ENABLED and not args.no_ebay:
        ebay = EbayBrowseClient()
    if args.ebay_only and ebay is None:
        parser.error(
            "--ebay-only requires EBAY_TOKEN or eBay client credentials, "
            "plus EBAY_SOURCE_ENABLED=1"
        )
    web_source_configs = (
        []
        if args.no_web or args.ebay_only or args.manual_only
        else load_sources(args.web_sources)
    )
    web_client = GeneralWebClient() if web_source_configs else None
    advisor_client = SweetwaterAdvisorClient()

    deals: list[RankedDeal] = []
    near_misses: list[RankedDeal] = []
    rejection_log: list[dict] = []
    decision_log: list[dict] = []
    audit: Counter = Counter()
    acquisition_evaluated: Counter = Counter()
    category_stats: dict[str, CategoryStats] = defaultdict(CategoryStats)
    seen: set[tuple[str, int]] = set()
    scanned = 0
    completed_targets = 0
    ebay_auth_failed = False
    interrupted = False
    target_performance_rows: list[dict] = []
    source_performance_rows: list[dict] = []
    flip_calibration_rows: list[dict] = []
    target_rows = [
        (index, target)
        for index, target in enumerate(config.TARGETS, 1)
        if index >= max(args.target_start, 1)
        and (args.target_end is None or index <= args.target_end)
        if float(target.get(
            "outbound_shipping",
            config.SHIPPING_BY_TYPE.get(
                target.get("product_type"), config.DEFAULT_SHIPPING_COST
            ),
        )) <= config.MAX_TARGET_OUTBOUND_SHIPPING
        if target_scan_lane(index, target) != "disabled"
    ]
    if args.models_only:
        target_rows = [
            row for row in target_rows if row[0] > config.BROAD_TARGET_COUNT
        ]
    if args.lane != "all":
        target_rows = [
            row for row in target_rows
            if target_scan_lane(row[0], row[1]) == args.lane
        ]
    if args.manual_only:
        target_rows = [
            row for row in target_rows
            if row[1]["query"].casefold() in manual_by_target
        ]
    if args.match:
        needles = tuple(value.casefold() for value in args.match)
        target_rows = [
            row for row in target_rows
            if any(
                needle in row[1]["query"].casefold()
                or needle in target_search_query(row[1]).casefold()
                for needle in needles
            )
        ]
    target_rows.sort(key=lambda row: target_scan_priority(row[0], row[1]))
    try:
        with ReverbClient() as reverb:
            for progress, (target_index, target) in enumerate(target_rows, 1):
                target_scanned_before = scanned
                target_decisions_before = len(decision_log)
                target_evaluated_by_source: Counter = Counter()
                listings: list[tuple[str, dict]] = []
                repair_hunter = bool(target.get("repair_hunter"))
                discovery_hunter = bool(target.get("discovery_hunter"))
                expected_query = expected_query_for_target(
                    target, target_index, config.BROAD_TARGET_COUNT
                )
                retrieval_alias = target.get("retrieval_alias")
                search_strategy = search_strategy_for_target(
                    target, target_index, config.BROAD_TARGET_COUNT
                )
                deep_target = (
                    args.deep
                    and target_index > config.BROAD_TARGET_COUNT
                    and not repair_hunter
                )
                exact_target = expected_query is not None
                search_query = target_search_query(target)
                if exact_target:
                    refresh_price_advisor(
                        cache_conn, advisor_client, target["query"]
                    )
                price_max = float(target.get("price_max", config.MAX_ASKING_PRICE))
                if not args.ebay_only and not args.manual_only:
                    reverb_sorts = (
                        ("published_at|desc", "price|asc")
                        if deep_target else ("published_at|desc",)
                    )
                    # Exact text queries are narrow enough to fetch all
                    # conditions together and filter locally. This cuts six
                    # polite, rate-limited calls down to one per sort.
                    conditions = (
                        (None,)
                        if exact_target else config.REPAIR_SEARCH_CONDITIONS
                    )
                    for condition in conditions:
                        for sort_order in reverb_sorts:
                            page_count = max(1, args.reverb_pages) if deep_target else 1
                            for page in range(1, page_count + 1):
                                found = reverb.search_listings(
                                    search_query,
                                    target.get("product_type"),
                                    condition,
                                    price_max,
                                    page=page,
                                    per_page=args.reverb_per_condition,
                                    sort=sort_order,
                                )
                                raw_count = len(found)
                                if exact_target:
                                    found = [
                                        item for item in found
                                        if _condition_slug(item) in config.WATCH_CONDITIONS
                                    ]
                                listings.extend(
                                    (
                                        "reverb",
                                        with_search_provenance(
                                            item,
                                            target=target,
                                            index=target_index,
                                            broad_target_count=config.BROAD_TARGET_COUNT,
                                        ),
                                    )
                                    for item in found
                                )
                                if raw_count < args.reverb_per_condition:
                                    break
                if ebay is not None and not args.manual_only:
                    try:
                        found = ebay.search(
                            search_query, target.get("product_type"),
                            limit=args.ebay_per_query,
                            category_id=target.get("ebay_category_id"),
                            sort_orders=(
                                ("newlyListed", "price")
                                if deep_target else ("newlyListed",)
                            ),
                            pages_per_sort=(
                                max(1, args.ebay_pages) if deep_target else 1
                            ),
                            price_max=price_max,
                        )
                        listings.extend(
                            (
                                "ebay",
                                with_search_provenance(
                                    item,
                                    target=target,
                                    index=target_index,
                                    broad_target_count=config.BROAD_TARGET_COUNT,
                                ),
                            )
                            for item in found
                        )
                    except EbayAuthError as exc:
                        print(f"eBay disabled: {exc}", file=sys.stderr)
                        ebay.close()
                        ebay = None
                        ebay_auth_failed = True
                if args.ebay_only and ebay_auth_failed:
                    break
                if exact_target:
                    listings.extend(
                        (
                            item["source"],
                            with_search_provenance(
                                item,
                                target=target,
                                index=target_index,
                                broad_target_count=config.BROAD_TARGET_COUNT,
                            ),
                        )
                        for item in manual_by_target.get(
                            target["query"].casefold(), []
                        )
                    )
                if web_client is not None and (
                    exact_target or discovery_hunter
                ):
                    for web_source in web_source_configs:
                        try:
                            found = web_client.search(
                                web_source,
                                target_search_query(target),
                                target["product_type"],
                                limit=config.WEB_SOURCE_MAX_RESULTS,
                            )
                            listings.extend(
                                (
                                    item["source"],
                                    with_search_provenance(
                                        item,
                                        target=target,
                                        index=target_index,
                                        broad_target_count=config.BROAD_TARGET_COUNT,
                                    ),
                                )
                                for item in found
                            )
                        except (ValueError, json.JSONDecodeError) as exc:
                            print(
                                f"web source {web_source.name} disabled: {exc}",
                                file=sys.stderr,
                            )

                if exact_target:
                    filtered: list[tuple[str, dict]] = []
                    for source, listing in listings:
                        if (
                            _matches_target_retrieval(
                                listing,
                                expected_query or target["query"],
                                retrieval_alias,
                            )
                            and _is_allowed_country(listing)
                            and not (
                                not config.ALLOW_LOCAL_PICKUP_ONLY
                                and _is_local_pickup_only(listing)
                            )
                        ):
                            filtered.append((source, listing))
                        else:
                            audit["early_target_or_item_reject"] += 1
                            category_stats[
                                report_category(target.get("product_type"))
                            ].filtered += 1
                    listings = filtered

                if deep_target and args.candidate_cap > 0:
                    unique: dict[tuple[str, int], tuple[str, dict]] = {}
                    for source, listing in listings:
                        listing_id = _listing_id(listing)
                        if listing_id is not None:
                            unique[(source, listing_id)] = (source, listing)
                    by_source: dict[str, list[tuple[str, dict]]] = {}
                    for item in unique.values():
                        by_source.setdefault(item[0], []).append(item)
                    listings = []
                    for source_items in by_source.values():
                        listings.extend(sorted(
                            source_items,
                            key=lambda item: (
                                _asking_price(item[1])
                                if _asking_price(item[1]) is not None
                                else math.inf
                            ),
                        )[: args.candidate_cap])

                for source, listing in listings:
                    listing_id = _listing_id(listing)
                    key = (source, listing_id or 0)
                    if listing_id is None or key in seen or listing_id in owned:
                        continue
                    seen.add(key)
                    scanned += 1
                    acquisition_evaluated[
                        str(listing.get("_search_strategy") or search_strategy)
                    ] += 1
                    target_evaluated_by_source[source] += 1
                    stats = category_stats[
                        report_category(target.get("product_type"))
                    ]
                    stats.evaluated += 1
                    stats.sources[source] += 1
                    try:
                        deal = _candidate(
                            listing, source, target["product_type"], reverb,
                            ebay, classifier, cache_conn,
                            audit=audit, near_misses=near_misses,
                            rejection_log=rejection_log,
                            decision_log=decision_log,
                            expected_query=expected_query,
                            retrieval_alias=retrieval_alias,
                            asking_limit=price_max,
                            outbound_shipping=target.get("outbound_shipping"),
                            diagnostic_reserve=target.get("diagnostic_reserve"),
                            category_stats=stats,
                            require_repair_fault=repair_hunter,
                        )
                    except Exception as exc:  # keep a long scan alive
                        print(f"candidate error {source}/{listing_id}: {exc}", file=sys.stderr)
                        continue
                    if deal is not None:
                        deals.append(deal)
                target_decisions = decision_log[target_decisions_before:]
                target_observation_key = (
                    target["query"]
                    if search_strategy == "exact"
                    else f"{target['query']} via {search_strategy}:{search_query}"
                )
                store.record_target_observation(
                    cache_conn,
                    target_key=target_observation_key,
                    lane=target_scan_lane(target_index, target),
                    category=report_category(target.get("product_type")),
                    evaluated=scanned - target_scanned_before,
                    fully_priced=len(target_decisions),
                    actionable=sum(
                        row.get("decision_tier") in {
                            STRONG_CANDIDATE, LIKELY_PROFITABLE
                        }
                        for row in target_decisions
                    ),
                    offer_candidates=sum(
                        row.get("decision_tier") == LIKELY_PROFITABLE
                        for row in target_decisions
                    ),
                    buy_candidates=sum(
                        row.get("decision_tier") == STRONG_CANDIDATE
                        for row in target_decisions
                    ),
                    required_discounts=[
                        float(row["required_discount_pct"])
                        for row in target_decisions
                        if row.get("required_discount_pct") is not None
                    ],
                )
                for observed_source, evaluated_count in (
                    target_evaluated_by_source.items()
                ):
                    source_decisions = [
                        row for row in target_decisions
                        if row.get("source") == observed_source
                    ]
                    store.record_source_observation(
                        cache_conn,
                        source=observed_source,
                        evaluated=evaluated_count,
                        fully_priced=len(source_decisions),
                        actionable=sum(
                            row.get("decision_tier") in {
                                STRONG_CANDIDATE, LIKELY_PROFITABLE
                            }
                            for row in source_decisions
                        ),
                        offer_candidates=sum(
                            row.get("decision_tier") == LIKELY_PROFITABLE
                            for row in source_decisions
                        ),
                        buy_candidates=sum(
                            row.get("decision_tier") == STRONG_CANDIDATE
                            for row in source_decisions
                        ),
                        required_discounts=[
                            float(row["required_discount_pct"])
                            for row in source_decisions
                            if row.get("required_discount_pct") is not None
                        ],
                    )
                print(
                    f"[{progress}/{len(target_rows)}] {target['query']} "
                    f"via {search_strategy}:{search_query}: "
                    f"scanned={scanned} leads={len(deals)}",
                    file=sys.stderr,
                    flush=True,
                )
                completed_targets = progress
    except KeyboardInterrupt:
        interrupted = True
        print("Scan interrupted; reporting completed partial results.", file=sys.stderr)
    finally:
        target_performance_rows = store.target_performance(cache_conn)
        source_performance_rows = store.source_performance(cache_conn)
        flip_calibration_rows = store.flip_calibration(cache_conn)
        if ebay is not None:
            ebay.close()
        if classifier is not None:
            classifier.close()
        if web_client is not None:
            web_client.close()
        advisor_client.close()
        cache_conn.close()

    # Public classified pages can expire between search hydration and the final
    # report. Revalidate every profitable web result at the last possible point.
    if web_source_configs and deals:
        source_by_name = {source.name: source for source in web_source_configs}
        validator = GeneralWebClient()
        current_deals: list[RankedDeal] = []
        try:
            for deal in deals:
                if not deal.source.startswith("web:"):
                    current_deals.append(deal)
                    continue
                source_name = deal.source.split(":", 1)[1]
                source_config = source_by_name.get(source_name)
                status = (
                    validator.is_listing_active(deal.url, source_config)
                    if source_config and deal.url
                    else None
                )
                if status is False:
                    audit["expired_before_output"] += 1
                    continue
                if status is None:
                    deal.decision_tier = NEEDS_VERIFICATION
                    warning = "listing status could not be revalidated"
                    deal.notes = f"{deal.notes}; {warning}" if deal.notes else warning
                current_deals.append(deal)
        finally:
            validator.close()
        deals = current_deals

    print(
        f"Scanned {scanned} unique current listings; "
        f"{len(deals)} buy/offer/negotiate/verify leads."
    )
    if interrupted:
        print(
            f"INCOMPLETE: interrupted after {completed_targets}/{len(target_rows)} targets."
        )
    if ebay_auth_failed:
        print(
            f"INCOMPLETE: eBay authentication failed after "
            f"{completed_targets}/{len(target_rows)} targets."
        )
    if audit:
        outcomes = [
            (name, count)
            for name, count in audit.most_common()
            if not name.startswith(("gate_target::", "gate_failed::", "closest_gate::"))
        ]
        print(
            "Outcomes: "
            + ", ".join(
                f"{name.replace('_', ' ')}={count}"
                for name, count in outcomes
            )
        )
        _print_gate_histograms(audit)
        _print_one_gate_near_misses(decision_log)
        _print_near_miss_classification(decision_log)
    acquisition_performance = _acquisition_performance(
        acquisition_evaluated, decision_log
    )
    _print_acquisition_performance(acquisition_performance)
    _print_category_report(category_stats)
    identity_precision = _identity_precision(deals)
    offer_precision_text = (
        f"{identity_precision['offer_buy_precision_pct']:.1f}%"
        if identity_precision["offer_buy_precision_pct"] is not None else "n/a"
    )
    positive_precision_text = (
        f"{identity_precision['positive_precision_pct']:.1f}%"
        if identity_precision["positive_precision_pct"] is not None else "n/a"
    )
    print("\nPOSITIVE-ALERT IDENTITY PRECISION")
    print(
        "- OFFER/BUY automated high-confidence complete-product proxy: "
        f"{identity_precision['offer_buy_high_confidence_complete']}/"
        f"{identity_precision['offer_buy_alerts']} "
        f"({offer_precision_text})"
    )
    print(
        "- Including VERIFY/WATCH: "
        f"{identity_precision['positive_high_confidence_complete']}/"
        f"{identity_precision['positive_alerts']} "
        f"({positive_precision_text})"
    )
    print("  Automated gate proxy only; audited labels remain the ground truth.")
    if source_performance_rows:
        print("\nMARKETPLACE PERFORMANCE (CURRENT POLICY)")
        for row in source_performance_rows:
            discount = (
                f"{row['avg_required_discount']:.1f}%"
                if row["avg_required_discount"] is not None else "unknown"
            )
            acceptance = (
                f"{row['offer_acceptance_rate_pct']:.1f}%"
                if row["offer_acceptance_rate_pct"] is not None else "unmeasured"
            )
            print(
                f"- {row['source']}: priced={row['fully_priced']} "
                f"actionable={row['actionable']} "
                f"opportunity={row['opportunity_rate_pct']:.2f}% "
                f"avg required discount={discount}; "
                f"offers made={row['offers_made']} accepted={acceptance}; "
                f"closed flips={row['closed_flips']} "
                f"realized=${row['realized_profit']:.2f}"
            )
    if target_performance_rows:
        print("\nTARGET PERFORMANCE (CURRENT POLICY)")
        for row in target_performance_rows[:20]:
            print(
                f"- {row['target_key']}: priced={row['fully_priced']} "
                f"actionable={row['actionable']} "
                f"opportunity={row['opportunity_rate_pct']:.2f}% "
                f"buys={row['buys']} offers={row['offers']} "
                f"realized=${row['realized_profit']:.2f}"
            )
    if flip_calibration_rows:
        print("\nFLIP CALIBRATION (CLOSED INVENTORY)")
        for row in flip_calibration_rows:
            cost_error = (
                f"${row['avg_repair_cost_error']:+.2f}"
                if row["avg_repair_cost_error"] is not None else "unknown"
            )
            print(
                f"- {row['repair_source']}: n={row['closed_flips']} "
                f"repair cost error={cost_error}; "
                f"predicted profit=${float(row['avg_predicted_profit'] or 0):.2f} "
                f"realized=${float(row['avg_realized_profit'] or 0):.2f}; "
                f"days held={float(row['avg_days_held'] or 0):.1f}"
            )
    _print_report(deals, args.limit)
    if near_misses:
        print("\nTOP NEAR MISSES")
        for deal in sorted(near_misses, key=lambda item: item.profit, reverse=True)[:10]:
            print(
                f"- profit=${deal.profit:7.2f} roi={deal.roi_pct:6.1f}% "
                f"[{deal.source}] ask=${deal.asking:.2f} resale=${deal.resale:.2f} "
                f"repair=${deal.repair:.2f} ship=${deal.shipping_both_ways:.2f}"
            )
            if deal.closest_failed_gate:
                print(
                    f"  closest to {deal.decision_target}: "
                    f"{_gate_summary(deal.closest_failed_gate)}"
                )
            if deal.near_miss_classification:
                print(f"  classification: {deal.near_miss_classification}")
            print(f"  {deal.title} | {deal.url}")
    if args.json_path:
        with open(args.json_path, "w", encoding="utf-8") as fh:
            json.dump([asdict(d) for d in deals], fh, indent=2)
    if args.diagnostics_json:
        summary = {
            key: count
            for key, count in audit.items()
            if key.startswith(("gate_target::", "gate_failed::", "closest_gate::"))
        }
        with open(args.diagnostics_json, "w", encoding="utf-8") as fh:
            json.dump(
                {
                    "decision_policy_version": config.DECISION_POLICY_VERSION,
                    "complete": not interrupted and not ebay_auth_failed,
                    "completed_targets": completed_targets,
                    "total_targets": len(target_rows),
                    "scanned": scanned,
                    "summary": summary,
                    "categories": {
                        category: stats.as_dict()
                        for category, stats in sorted(category_stats.items())
                    },
                    "identity_precision": identity_precision,
                    "near_miss_classification": _near_miss_classification(
                        decision_log
                    ),
                    "acquisition_performance": acquisition_performance,
                    "source_performance": source_performance_rows,
                    "flip_calibration": flip_calibration_rows,
                    "target_performance": target_performance_rows,
                    "decisions": decision_log,
                    "rejections": rejection_log,
                },
                fh,
                indent=2,
            )


if __name__ == "__main__":
    main()
