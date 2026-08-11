"""Orchestration loop: poll Reverb -> value -> margin -> alert.

Run:  python main.py            # loop forever
      python main.py --once     # single pass (handy for testing)
"""

from __future__ import annotations

import argparse
import logging
import time
from typing import Optional

import config
import notifier
import store
from acquisition import (
    alias_identity_conflict,
    expected_query_for_target,
    with_search_provenance,
)
from candidate_escalator import build_escalation_report
from decision import (
    LIKELY_PROFITABLE,
    NEGOTIATE,
    NEEDS_VERIFICATION,
    STRONG_CANDIDATE,
    calculate_economics,
    calculate_repair_expected_value,
    classify_deal,
    inbound_shipping as shared_inbound_shipping,
    score_evidence,
    maximum_buy_price,
    negotiation_band,
    recommended_offer_price,
    required_discount_pct,
    target_search_query,
    valuation_basis_available,
)
from due_diligence import build_due_diligence
from ebay_browse import EbayAuthError, EbayBrowseClient
from entity_classifier import assess_entity
from ebay_client import EbayClient
from llm_faults import (
    GeminiFaultClassifier,
    assess_repair_llm,
    should_deep_classify_repair,
)
from liquidity import LiquidityEvidence, assess_liquidity
from market_advisors import SweetwaterAdvisorClient, refresh_price_advisor
from opportunity import (
    fee_drag,
    seller_opportunity,
    specialist_advantage,
    target_scan_lane,
    target_scan_priority,
)
from repair_costs import RepairEstimate, apply_diagnostic_reserve, assess_repair
from reverb_client import ReverbClient, _extract_price
from valuation import (
    Valuation,
    _not_actual_item,
    apply_advisor_ceiling,
    apply_retail_used_crosscheck,
    calibrate_underwriting_values,
    estimate_resale,
    matches_exact_target,
)
from web_sources import GeneralWebClient, WebSource, load_sources

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
log = logging.getLogger("main")


def _listing_id(listing: dict) -> Optional[int]:
    raw = listing.get("id")
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def _asking_price(listing: dict) -> Optional[float]:
    # Prefer buyer_price (what we'd actually pay), fall back to price.
    for key in ("buyer_price", "price"):
        val = listing.get(key)
        if val is not None:
            price = _extract_price({key: val})
            if price is not None:
                return price
    return _extract_price(listing)


def _web_url(listing: dict) -> Optional[str]:
    if listing.get("web_url"):
        return listing["web_url"]
    links = listing.get("_links") or {}
    web = links.get("web") or {}
    return web.get("href")


def _product_type(listing: dict, fallback: Optional[str]) -> Optional[str]:
    return listing.get("product_type") or fallback


def _seller_country(listing: dict) -> str:
    """Best-effort ISO country code from Reverb or normalized eBay data."""
    direct = listing.get("seller_country") or listing.get("country_code")
    if direct:
        return str(direct).upper()
    for obj in (listing.get("location"), listing.get("shop")):
        if isinstance(obj, dict):
            code = obj.get("country_code") or obj.get("country")
            if isinstance(code, dict):
                code = code.get("code") or code.get("iso_code")
            if code:
                return str(code).upper()
    return ""


def _is_allowed_country(listing: dict) -> bool:
    if config.ALLOW_INTERNATIONAL:
        return True
    country = _seller_country(listing)
    return not country or country == config.BUYER_COUNTRY_CODE


def _is_local_pickup_only(listing: dict) -> bool:
    """True when a marketplace listing offers pickup but no shipping service."""
    if listing.get("local_pickup_only") is True:
        return True
    shipping = listing.get("shipping") or {}
    if not isinstance(shipping, dict) or shipping.get("local") is not True:
        return False
    if shipping.get("rates"):
        return False
    initial = shipping.get("initial_offer_rate") or {}
    # Shippable offers identify a destination region. Local pickup records use
    # a zero-dollar placeholder with no region code.
    if initial.get("region_code"):
        return False
    rate = initial.get("rate") or {}
    initial_amount = _money_amount(rate)
    if initial_amount is None and isinstance(rate, dict):
        initial_amount = _money_amount(rate.get("original"))
    if initial_amount is None and isinstance(rate, dict):
        initial_amount = _money_amount(rate.get("display"))
    text = f"{listing.get('title', '')} {listing.get('description', '')}".lower()
    return (
        "local pickup only" in text
        or "local pick-up only" in text
        or "local pick up only" in text
        or not initial
        or initial_amount == 0.0
    )


def _money_amount(d) -> Optional[float]:
    if isinstance(d, dict):
        if d.get("amount") is not None:
            try:
                return float(d["amount"])
            except (TypeError, ValueError):
                pass
        if d.get("amount_cents") is not None:
            try:
                return float(d["amount_cents"]) / 100.0
            except (TypeError, ValueError):
                pass
    return None


def _inbound_shipping(
    listing: dict,
    product_type: Optional[str],
    source: str,
    fallback_shipping: Optional[float] = None,
) -> float:
    return shared_inbound_shipping(
        listing, product_type, source, fallback_shipping=fallback_shipping
    )


def build_record(
    listing: dict,
    asking: float,
    val: Valuation,
    repair: float,
    margin_abs: float,
    margin_pct: float,
    repair_est: Optional[RepairEstimate] = None,
    source: str = "reverb",
    shipping: Optional[float] = None,
    purchase_tax: Optional[float] = None,
    liquidity: Optional[LiquidityEvidence] = None,
    evidence=None,
    decision=None,
    exit_channel: Optional[str] = None,
    specialist=None,
    seller_signal=None,
    fee_drag_result=None,
    entity=None,
    expected_value=None,
    economics=None,
    due_diligence=None,
) -> dict:
    return {
        "listing_id": _listing_id(listing),
        "source": source,
        "shipping_cost": shipping,
        "purchase_tax": purchase_tax,
        "title": listing.get("title"),
        "make": listing.get("make"),
        "model": listing.get("model"),
        "condition": _condition_slug(listing),
        "asking_price": asking,
        "est_resale": val.est_resale,
        "market_value": val.market_value,
        "fast_sale_value": val.fast_sale_value,
        "downside_value": val.downside_value,
        "liquidation_value": val.liquidation_value or val.downside_value,
        "est_repair": repair,
        "margin_abs": margin_abs,
        "margin_pct": margin_pct,
        "comp_n": val.comp_n,
        "confidence": val.confidence,
        "reverb_median": val.reverb_median,
        "ebay_median": val.ebay_median,
        "ebay_n": val.ebay_n,
        "reverb_market_n": val.reverb_market_n,
        "notes": val.notes,
        "repair_summary": repair_est.summary if repair_est else None,
        "repair_difficulty": repair_est.difficulty if repair_est else None,
        "repairability_score": repair_est.repairability_score if repair_est else None,
        "repair_path": repair_est.repair_path if repair_est else None,
        "repair_cost_capped": repair_est.cost_capped if repair_est else False,
        "repair_uncapped_cost": repair_est.uncapped_cost if repair_est else None,
        "repair_source": repair_est.source if repair_est else None,
        "diagnosis_confidence": repair_est.diagnosis_confidence if repair_est else None,
        "seller_symptoms": list(repair_est.seller_symptoms) if repair_est else None,
        "fault_hypotheses": list(repair_est.fault_hypotheses) if repair_est else None,
        "parts_estimate": repair_est.parts_estimate if repair_est else None,
        "parts_source": repair_est.parts_source if repair_est else None,
        "parts_confidence": repair_est.parts_confidence if repair_est else None,
        "parts_available_now": repair_est.parts_available_now if repair_est else None,
        "p_repair_success": expected_value.p_success if expected_value else None,
        "success_profit": expected_value.success_profit if expected_value else None,
        "failure_profit": expected_value.failure_profit if expected_value else None,
        "expected_profit": expected_value.expected_cash_profit if expected_value else None,
        "expected_roi_pct": expected_value.expected_roi_pct if expected_value else None,
        "salvage_value": expected_value.salvage_value if expected_value else None,
        "labor_hours": expected_value.labor_hours if expected_value else None,
        "labor_cost": expected_value.labor_cost if expected_value else None,
        "economic_profit": expected_value.economic_profit if expected_value else None,
        "cash_at_risk": expected_value.cash_at_risk if expected_value else None,
        "strategy": expected_value.strategy if expected_value else None,
        "availability_n": liquidity.availability_n if liquidity else None,
        "liquidity_score": liquidity.score if liquidity else None,
        "liquidity_label": liquidity.label if liquidity else None,
        "evidence_score": evidence.total if evidence else None,
        "evidence_details": evidence.as_dict() if evidence else None,
        "decision_tier": decision.tier if decision else None,
        "decision_target": decision.target_tier if decision else None,
        "decision_label": decision.label if decision else None,
        "near_miss_classification": (
            decision.near_miss_classification if decision else None
        ),
        "failed_gates": (
            [gate.as_dict() for gate in decision.failed_gates]
            if decision else None
        ),
        "closest_failed_gate": (
            decision.closest_failed_gate.name
            if decision and decision.closest_failed_gate else None
        ),
        "closest_failed_detail": (
            decision.closest_failed_gate.as_dict()
            if decision and decision.closest_failed_gate else None
        ),
        "category": specialist.category if specialist else None,
        "specialist_advantage": specialist.score if specialist else None,
        "fault_skill_score": specialist.fault_skill if specialist else None,
        "category_advantage": specialist.category_advantage if specialist else None,
        "seller_opportunity_score": seller_signal.score if seller_signal else None,
        "seller_signal_matches": (
            list(seller_signal.matches) if seller_signal else None
        ),
        "transaction_risk": seller_signal.transaction_risk if seller_signal else None,
        "seller_risk_matches": (
            list(seller_signal.risk_matches) if seller_signal else None
        ),
        "flat_fee": fee_drag_result.flat_fee if fee_drag_result else None,
        "fee_drag_pct": (
            round(fee_drag_result.profit_ratio * 100.0, 2)
            if fee_drag_result and fee_drag_result.profit_ratio is not None
            else None
        ),
        "fee_drag_flagged": fee_drag_result.flagged if fee_drag_result else False,
        "exit_channel": exit_channel,
        "exit_options": economics.exit_options if economics else None,
        "entity_type": entity.entity_type if entity else None,
        "complete_probability": entity.complete_probability if entity else None,
        "entity_source": entity.source if entity else None,
        "entity_reasons": list(entity.reasons) if entity else None,
        "due_diligence": due_diligence,
        "search_strategy": listing.get("_search_strategy"),
        "search_query": listing.get("_search_query"),
        "canonical_query": listing.get("_canonical_query"),
        "retrieval_alias": listing.get("_retrieval_alias"),
        "alerted": 0,
        "web_url": _web_url(listing),
    }


def _condition_slug(listing: dict) -> Optional[str]:
    cond = listing.get("condition")
    if isinstance(cond, dict):
        return cond.get("slug") or cond.get("display_name")
    return cond


def process_listing(
    conn,
    client: ReverbClient,
    listing: dict,
    fallback_product_type: Optional[str],
    ebay_client: Optional[EbayClient] = None,
    classifier: Optional[GeminiFaultClassifier] = None,
    source: str = "reverb",
    browse_client: Optional["EbayBrowseClient"] = None,
    outbound_shipping: Optional[float] = None,
    expected_query: Optional[str] = None,
    retrieval_alias: Optional[str] = None,
    diagnostic_reserve: Optional[float] = None,
    require_repair_fault: bool = False,
) -> None:
    listing_id = _listing_id(listing)
    if listing_id is None:
        return

    # Reverb search records omit location, canonical-product linkage, and some
    # shipping details. Decisions must use the full record.
    if source == "reverb":
        full = client.get_listing(listing_id)
        if full:
            listing = {**listing, **full}

    asking = _asking_price(listing)
    if asking is None:
        log.debug("No price on listing %s; skipping.", listing_id)
        store.mark_seen(conn, {"listing_id": listing_id, "title": listing.get("title"), "source": source})
        return

    if not _is_allowed_country(listing):
        log.info("Skip international listing (%s): %s", _seller_country(listing), listing.get("title"))
        store.mark_seen(conn, {
            "listing_id": listing_id,
            "title": listing.get("title"),
            "source": source,
            "notes": f"international seller: {_seller_country(listing)}",
        })
        return

    if source == "ebay" and browse_client is not None and listing.get("ebay_item_id"):
        details = browse_client.get_item_details(listing["ebay_item_id"])
        if details:
            listing = {**listing, **details}
    if expected_query and not (
        matches_exact_target(listing, expected_query)
        or (
            retrieval_alias
            and not alias_identity_conflict(
                listing, expected_query, retrieval_alias
            )
            and matches_exact_target(listing, retrieval_alias)
        )
    ):
        log.debug("Skip sibling/accessory for '%s': %s", expected_query, listing.get("title"))
        return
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
        log.info("Skip local-pickup-only listing: %s", listing.get("title"))
        store.mark_seen(conn, {
            "listing_id": listing_id,
            "title": listing.get("title"),
            "source": source,
            "notes": "local pickup only",
        })
        return

    # Reject manuals, cases, panels, replacement parts, and other accessories
    # before they can inherit the resale value of the complete product.
    if _not_actual_item(listing):
        log.info("Skip component/accessory listing: %s", listing.get("title"))
        store.mark_seen(conn, {
            "listing_id": listing_id,
            "title": listing.get("title"),
            "source": source,
            "notes": "component/accessory listing",
        })
        return
    entity = assess_entity(
        listing,
        expected_query=expected_query,
        classifier=classifier,
        store_conn=conn,
    )
    if not entity.valuation_allowed:
        log.info(
            "Skip %s entity (complete probability %.0f%%): %s",
            entity.entity_type,
            entity.complete_probability * 100.0,
            listing.get("title"),
        )
        store.mark_seen(conn, {
            "listing_id": listing_id,
            "title": listing.get("title"),
            "source": source,
            "entity_type": entity.entity_type,
            "complete_probability": entity.complete_probability,
            "entity_source": entity.source,
            "entity_reasons": list(entity.reasons),
            "notes": "; ".join(entity.reasons),
        })
        return

    val = estimate_resale(client, listing, ebay_client=ebay_client, browse_client=browse_client)
    product_key = expected_query or val.guide_id or val.guide_title or ""
    advisor = None
    if product_key:
        advisors = store.market_history(conn, str(product_key)).get("advisors", [])
        advisor = next(iter(advisors), None)
        val = apply_advisor_ceiling(val, advisor)
        val = apply_retail_used_crosscheck(
            val, config.RETAIL_USED_CROSSCHECKS.get(expected_query or "")
        )
        for market_source, market in val.market_inventory.items():
            if store.market_snapshot_due(
                conn,
                str(product_key),
                source=market_source,
                min_hours=0.1,
            ):
                store.record_market_snapshot(
                    conn,
                    str(product_key),
                    market_source,
                    market.get("inventory") or [],
                    complete=bool(market.get("complete")),
                )
        liquidity = assess_liquidity(conn, str(product_key))
    else:
        liquidity = None
    val = calibrate_underwriting_values(val)
    evidence = score_evidence(val, advisor, liquidity)
    if val.est_resale is None:
        # No valuation: record so we don't re-process, but don't alert.
        store.mark_seen(conn, build_record(
            listing, asking, val, 0.0, 0.0, 0.0,
            source=source, liquidity=liquidity, evidence=evidence,
        ))
        log.info("No valuation for '%s' (conf=%s)", listing.get("title"), val.confidence)
        return
    if not valuation_basis_available(val, advisor):
        record = build_record(
            listing,
            asking,
            val,
            0.0,
            0.0,
            0.0,
            source=source,
            liquidity=liquidity,
            evidence=evidence,
        )
        note = "insufficient obtainable valuation evidence"
        record["notes"] = (
            f"{record.get('notes')}; {note}" if record.get("notes") else note
        )
        store.mark_seen(conn, record)
        log.info("No evidence basis for '%s'", listing.get("title"))
        return

    product_type = _product_type(listing, fallback_product_type)
    condition = _condition_slug(listing)
    keyword_repair = assess_repair(product_type, condition, listing)
    use_deep_repair = should_deep_classify_repair(
        condition=condition,
        asking=asking,
        fast_sale_value=float(val.fast_sale_value or val.est_resale),
        keyword_estimate=keyword_repair,
        force=require_repair_fault,
    )
    repair_est = assess_repair_llm(
        product_type,
        condition,
        listing,
        classifier if use_deep_repair else None,
        store_conn=conn,
    )
    repair_est = apply_diagnostic_reserve(
        repair_est, condition, diagnostic_reserve
    )
    if require_repair_fault and not repair_est.faults:
        return
    if not repair_est.repairable:
        return
    if (
        config.REQUIRE_SPECIFIC_FAULT
        and condition == "non-functioning"
        and not repair_est.faults
    ):
        return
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
    max_buy = maximum_buy_price(asking, expected_value, source)
    required_discount = required_discount_pct(asking, max_buy)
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
        profit=economics.profit,
        roi_pct=economics.roi_pct,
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
    fee_drag_result = fee_drag(
        expected_value.expected_cash_profit, economics.exit_channel
    )

    record = build_record(
        listing, asking, val, repair_est.cost, economics.profit, economics.roi_pct,
        repair_est=repair_est, source=source,
        shipping=economics.transaction_cost,
        purchase_tax=economics.purchase_tax, liquidity=liquidity,
        evidence=evidence, decision=decision,
        exit_channel=economics.exit_channel,
        specialist=specialist,
        seller_signal=seller_signal,
        fee_drag_result=fee_drag_result,
        entity=entity,
        expected_value=expected_value,
        economics=economics,
        due_diligence=due_diligence,
    )
    record["max_buy_price"] = max_buy
    record["required_discount_pct"] = required_discount
    record["discount_band"] = negotiation_band(required_discount)
    record["offer_target"] = recommended_offer_price(asking, max_buy, source)
    record["downside_profit"] = downside_economics.profit
    record["escalation_report"] = build_escalation_report(
        valuation=val,
        evidence=evidence,
        liquidity=liquidity,
        repair=repair_est,
        required_discount_pct=required_discount,
        discount_band=record["discount_band"],
        entity=entity,
        expected_value=expected_value,
    )
    if decision.reasons:
        decision_notes = "; ".join(decision.reasons)
        record["notes"] = (
            f"{record.get('notes')}; {decision_notes}"
            if record.get("notes") else decision_notes
        )
    if repair_est.cost_capped:
        cap_note = (
            f"repair estimate capped at ${repair_est.cost:.0f}; "
            f"uncapped model ${repair_est.uncapped_cost:.0f}"
        )
        record["notes"] = (
            f"{record.get('notes')}; {cap_note}"
            if record.get("notes") else cap_note
        )
    if seller_signal.matches:
        note = "seller uncertainty: " + ", ".join(seller_signal.matches)
        record["notes"] = (
            f"{record.get('notes')}; {note}" if record.get("notes") else note
        )
    if seller_signal.risk_matches:
        note = "transaction risk: " + ", ".join(seller_signal.risk_matches)
        record["notes"] = (
            f"{record.get('notes')}; {note}" if record.get("notes") else note
        )
    if fee_drag_result.flagged:
        note = (
            f"flat fee is {fee_drag_result.profit_ratio:.1%} "
            f"of expected profit"
        )
        record["notes"] = (
            f"{record.get('notes')}; {note}" if record.get("notes") else note
        )
    # Flag heavy items where shipping eats the margin.
    if (
        val.est_resale
        and economics.transaction_cost > val.est_resale * config.SHIPPING_DRAG_RATIO
    ):
        note = (
            f"heavy: transaction/shipping cost ~${economics.transaction_cost:.0f} "
            f"({economics.transaction_cost / val.est_resale * 100:.0f}% of resale)"
        )
        record["notes"] = f"{record.get('notes')}; {note}" if record.get("notes") else note
    store.mark_seen(conn, record)

    if decision.tier not in {
        STRONG_CANDIDATE,
        LIKELY_PROFITABLE,
        NEGOTIATE,
        NEEDS_VERIFICATION,
    }:
        return

    if decision.label == "WATCH":
        return

    if decision.tier == STRONG_CANDIDATE:
        if notifier.send_deal_alert(record, review=False):
            store.mark_alerted(conn, listing_id, source=source)
        log.info(
            "BUY NOW: %s | EV %+.0f%% ($%.2f), evidence=%.1f",
            record["title"], expected_value.expected_roi_pct,
            expected_value.expected_cash_profit, evidence.total,
        )
    else:
        if notifier.send_deal_alert(record, review=True):
            store.mark_alerted(conn, listing_id, source=source)
        log.info(
            "%s: %s | %+.0f%% (evidence=%.1f)",
            decision.label, record["title"], economics.roi_pct, evidence.total,
        )


def run_pass(
    conn,
    client: ReverbClient,
    ebay_client: Optional[EbayClient] = None,
    classifier: Optional[GeminiFaultClassifier] = None,
    browse_client: Optional["EbayBrowseClient"] = None,
    web_client: Optional[GeneralWebClient] = None,
    web_sources: Optional[list[WebSource]] = None,
    advisor_client: Optional[SweetwaterAdvisorClient] = None,
    lane: str = "all",
) -> None:
    liquidity_probes = 0
    target_rows = sorted(
        (
            row for row in enumerate(config.TARGETS, 1)
            if target_scan_lane(row[0], row[1]) != "disabled"
            and (lane == "all" or target_scan_lane(row[0], row[1]) == lane)
        ),
        key=lambda row: target_scan_priority(row[0], row[1]),
    )
    for target_index, target in target_rows:
        expected_outbound = float(target.get(
            "outbound_shipping",
            config.SHIPPING_BY_TYPE.get(
                target.get("product_type"), config.DEFAULT_SHIPPING_COST
            ),
        ))
        if expected_outbound > config.MAX_TARGET_OUTBOUND_SHIPPING:
            continue
        expected_query = expected_query_for_target(
            target, target_index, config.BROAD_TARGET_COUNT
        )
        exact_target = expected_query is not None
        retrieval_alias = target.get("retrieval_alias")
        search_query = target_search_query(target)
        if exact_target and advisor_client is not None:
            refresh_price_advisor(conn, advisor_client, target["query"])
        if (
            exact_target
            and liquidity_probes < config.LIQUIDITY_PROBE_LIMIT_PER_PASS
            and _observe_target_market(
                conn, client, target, browse_client=browse_client
            )
        ):
            liquidity_probes += 1
        conditions = (
            (None,)
            if exact_target else config.REPAIR_SEARCH_CONDITIONS
        )
        price_max = float(target.get("price_max", config.MAX_ASKING_PRICE))
        # --- Reverb listings -------------------------------------------------
        for condition in conditions:
            page = 1
            while page <= config.MAX_PAGES:
                listings = client.search_listings(
                    query=search_query,
                    product_type=target.get("product_type"),
                    condition=condition,
                    price_max=price_max,
                    page=page,
                )
                if not listings:
                    break
                listings = [
                    with_search_provenance(
                        listing,
                        target=target,
                        index=target_index,
                        broad_target_count=config.BROAD_TARGET_COUNT,
                    )
                    for listing in listings
                ]
                if exact_target:
                    listings = [
                        listing for listing in listings
                        if _condition_slug(listing) in config.WATCH_CONDITIONS
                    ]
                    if not listings:
                        page += 1
                        continue

                new = [
                    l for l in listings
                    if (lid := _listing_id(l)) is not None
                    and not store.is_seen(
                        conn, lid, "reverb", asking_price=_asking_price(l)
                    )
                ]
                if not new:
                    # A price cut does not republish a listing, so it may sit on
                    # an older page behind already-seen inventory. Continue to
                    # MAX_PAGES so materially reduced listings can reopen.
                    page += 1
                    continue

                for listing in new:
                    try:
                        process_listing(
                            conn, client, listing,
                            target.get("product_type"), ebay_client=ebay_client,
                            classifier=classifier, source="reverb",
                            browse_client=browse_client,
                            outbound_shipping=target.get("outbound_shipping"),
                            expected_query=expected_query,
                            retrieval_alias=retrieval_alias,
                            diagnostic_reserve=target.get("diagnostic_reserve"),
                            require_repair_fault=bool(target.get("repair_hunter")),
                        )
                    except Exception:  # noqa: BLE001 - keep the loop alive
                        log.exception("Error processing listing %s", listing.get("id"))

                page += 1

        # --- eBay live listings (valued against exact-product market data) --
        if browse_client is not None:
            _run_ebay_target(
                conn, client, browse_client, target, classifier,
                expected_query=expected_query,
                retrieval_alias=retrieval_alias,
                target_index=target_index,
            )
        if web_client is not None and (
            exact_target or target.get("discovery_hunter")
        ):
            for web_source in web_sources or []:
                _run_web_target(
                    conn, client, web_client, web_source, target, classifier,
                    browse_client=browse_client,
                    target_index=target_index,
                )


def _observe_target_market(conn, client, target: dict, browse_client=None) -> bool:
    """Capture supply even when every deal listing has already been deduped."""
    product_key = target["query"]
    if not store.market_snapshot_due(
        conn,
        product_key,
        min_hours=config.LIQUIDITY_SNAPSHOT_INTERVAL_HOURS,
    ):
        return False
    probe = {
        "title": product_key,
        "_expected_query": product_key,
        "product_type": target.get("product_type"),
        "ebay_category_id": target.get("ebay_category_id"),
    }
    valuation = estimate_resale(client, probe, browse_client=browse_client)
    for source, market in valuation.market_inventory.items():
        store.record_market_snapshot(
            conn,
            product_key,
            source,
            market.get("inventory") or [],
            complete=bool(market.get("complete")),
        )
    return True


def _run_ebay_target(
    conn,
    client,
    browse_client,
    target,
    classifier,
    expected_query: Optional[str] = None,
    retrieval_alias: Optional[str] = None,
    target_index: int = 0,
) -> None:
    try:
        items = browse_client.search(
            target_search_query(target),
            target.get("product_type"),
            category_id=target.get("ebay_category_id"),
            price_max=float(target.get("price_max", config.MAX_ASKING_PRICE)),
        )
    except EbayAuthError as exc:
        log.warning("eBay source disabled this pass: %s", exc)
        raise  # bubble up so main can stop retrying eBay
    items = [
        with_search_provenance(
            item,
            target=target,
            index=target_index,
            broad_target_count=config.BROAD_TARGET_COUNT,
        )
        for item in items
    ]
    new = [
        it for it in items
        if (lid := _listing_id(it)) is not None
        and not store.is_seen(
            conn, lid, "ebay", asking_price=_asking_price(it)
        )
    ]
    log.info("eBay '%s': %d listings, %d new", target["query"], len(items), len(new))
    for it in new:
        try:
            process_listing(
                conn, client, it, target.get("product_type"),
                ebay_client=None, classifier=classifier, source="ebay",
                browse_client=browse_client,
                outbound_shipping=target.get("outbound_shipping"),
                expected_query=expected_query,
                retrieval_alias=retrieval_alias,
                diagnostic_reserve=target.get("diagnostic_reserve"),
                require_repair_fault=bool(target.get("repair_hunter")),
            )
        except Exception:  # noqa: BLE001
            log.exception("Error processing eBay item %s", it.get("id"))


def _run_web_target(
    conn,
    client,
    web_client: GeneralWebClient,
    web_source: WebSource,
    target: dict,
    classifier,
    browse_client=None,
    target_index: int = 0,
) -> None:
    items = web_client.search(
        web_source,
        target_search_query(target),
        target.get("product_type"),
        limit=config.WEB_SOURCE_MAX_RESULTS,
    )
    items = [
        with_search_provenance(
            item,
            target=target,
            index=target_index,
            broad_target_count=config.BROAD_TARGET_COUNT,
        )
        for item in items
    ]
    new = [
        item for item in items
        if (listing_id := _listing_id(item)) is not None
        and not store.is_seen(
            conn,
            listing_id,
            item["source"],
            asking_price=_asking_price(item),
        )
    ]
    for item in new:
        status = web_client.is_listing_active(item.get("web_url") or "", web_source)
        if status is False:
            log.info("Skip expired web listing: %s", item.get("title"))
            continue
        if status is not None:
            item["listing_active"] = status
        try:
            process_listing(
                conn,
                client,
                item,
                target.get("product_type"),
                classifier=classifier,
                source=item["source"],
                browse_client=browse_client,
                outbound_shipping=target.get("outbound_shipping"),
                expected_query=expected_query_for_target(
                    target, target_index, config.BROAD_TARGET_COUNT
                ),
                retrieval_alias=target.get("retrieval_alias"),
                diagnostic_reserve=target.get("diagnostic_reserve"),
            )
        except Exception:  # noqa: BLE001
            log.exception("Error processing web item %s", item.get("id"))


def main() -> None:
    parser = argparse.ArgumentParser(description="Reverb deal finder")
    parser.add_argument("--once", action="store_true", help="run a single pass and exit")
    parser.add_argument("--web-sources", default=config.WEB_SOURCES_FILE)
    parser.add_argument("--no-web", action="store_true")
    parser.add_argument(
        "--lane", choices=(
            "auto", "all", "fast", "discovery", "repair", "mislisting"
        ),
        default="auto",
        help="auto runs fast models each poll and periodic discovery",
    )
    args = parser.parse_args()

    conn = store.connect()
    store.init_db(conn)

    ebay_client = EbayClient() if config.EBAY_ENABLED else None
    classifier = GeminiFaultClassifier() if config.LLM_FAULTS_ENABLED else None
    browse_client = EbayBrowseClient() if config.EBAY_SOURCE_ENABLED else None
    web_sources = [] if args.no_web else load_sources(args.web_sources)
    web_client = GeneralWebClient() if web_sources else None
    advisor_client = SweetwaterAdvisorClient()
    log.info("Fault engine: %s", "Gemini LLM" if classifier else "keyword (LLM off)")
    log.info(
        "Sources: Reverb%s%s",
        " + eBay Browse" if browse_client else "",
        f" + {len(web_sources)} web" if web_sources else "",
    )

    def _pass(c, lane):
        nonlocal browse_client
        try:
            run_pass(c, client, ebay_client=ebay_client,
                     classifier=classifier, browse_client=browse_client,
                     web_client=web_client, web_sources=web_sources,
                     advisor_client=advisor_client, lane=lane)
        except EbayAuthError:
            # Token invalid/expired and no refresh creds -> drop eBay, keep Reverb.
            log.warning("Disabling eBay source for the rest of the run.")
            browse_client = None
            run_pass(
                c, client, ebay_client=ebay_client, classifier=classifier,
                web_client=web_client, web_sources=web_sources,
                advisor_client=advisor_client, lane=lane,
            )

    try:
        with ReverbClient() as client:
            if args.once:
                _pass(conn, "all" if args.lane == "auto" else args.lane)
                return
            log.info("Starting poll loop (interval=%ss)", config.POLL_INTERVAL_SEC)
            pass_number = 0
            while True:
                try:
                    pass_number += 1
                    lane = args.lane
                    if lane == "auto":
                        if pass_number % max(config.DISCOVERY_PASS_INTERVAL, 1) == 0:
                            lane = "discovery"
                        elif pass_number % max(config.MISLISTING_PASS_INTERVAL, 1) == 0:
                            lane = "mislisting"
                        elif pass_number % max(config.REPAIR_PASS_INTERVAL, 1) == 0:
                            lane = "repair"
                        else:
                            lane = "fast"
                    log.info("Starting %s-lane pass", lane)
                    _pass(conn, lane)
                except Exception:  # noqa: BLE001
                    log.exception("Pass failed; continuing after sleep.")
                time.sleep(config.POLL_INTERVAL_SEC)
    finally:
        if ebay_client is not None:
            ebay_client.close()
        if classifier is not None:
            classifier.close()
        if browse_client is not None:
            browse_client.close()
        if web_client is not None:
            web_client.close()
        advisor_client.close()
        conn.close()


if __name__ == "__main__":
    main()
