"""Push alerts via ntfy.sh.

Publish = POST to {NTFY_SERVER}/{topic} with the message as the body and
metadata in headers (Title, Priority, Tags, Click). Subscribe to the topic in
the ntfy mobile/desktop app or at https://ntfy.sh/<topic>.

Set DRY_RUN=True to print instead of publishing — keep it on until the margin
math looks right.
"""

from __future__ import annotations

import logging

import httpx

import config

log = logging.getLogger(__name__)

# Flip to False once margins look right and you're subscribed to the topic.
DRY_RUN = False


def _money(v) -> str:
    return f"${v:,.2f}" if isinstance(v, (int, float)) else "—"


def _build_message(record: dict) -> str:
    margin_abs = record.get("margin_abs")
    margin_pct = record.get("margin_pct")
    margin_line = _money(margin_abs)
    if isinstance(margin_pct, (int, float)):
        margin_line += f" ({margin_pct:.0f}%)"

    # Source breakdown (Reverb vs eBay sold medians) for transparency.
    rv = record.get("reverb_median")
    eb = record.get("ebay_median")
    eb_n = record.get("ebay_n") or 0
    rv_sold_n = record.get("comp_n", 0) or 0
    rv_market_n = record.get("reverb_market_n", 0) or 0
    src = f"Reverb sold {_money(rv)} ({rv_sold_n})"
    if rv_market_n:
        src += f" / Reverb active asks ({rv_market_n})"
    if eb is not None:
        src += f" / eBay ask {_money(eb)} ({eb_n})"

    # Repair / fault line: cost + what's wrong + how hard.
    repair_line = _money(record.get("est_repair"))
    summary = record.get("repair_summary")
    difficulty = record.get("repair_difficulty")
    if summary:
        repair_line += f" — {summary}"
    if difficulty:
        repair_line += f" [{difficulty}]"
    repairability = record.get("repairability_score")
    if isinstance(repairability, (int, float)):
        repair_line += f" ({repairability:.0%} bounded-repair score)"
    if record.get("repair_cost_capped"):
        repair_line += (
            f" WARNING: capped; uncapped estimate "
            f"{_money(record.get('repair_uncapped_cost'))}"
        )

    lines = [
        f"Source: {(record.get('source') or 'reverb').title()}",
        f"Condition: {record.get('condition') or '—'}",
        f"Asking: {_money(record.get('asking_price'))}",
        f"Fast-sale value: {_money(record.get('fast_sale_value') or record.get('est_resale'))}",
        f"Market / downside: {_money(record.get('market_value'))} / "
        f"{_money(record.get('downside_value'))}",
        f"Est. repair: {repair_line}",
        f"Shipping (both ways): {_money(record.get('shipping_cost'))}",
        f"Purchase tax: {_money(record.get('purchase_tax'))}",
        f"Cash margin if successful: {margin_line}",
        f"Decision: {record.get('decision_label') or str(record.get('decision_tier') or '—').replace('_', ' ').title()}",
        f"Near-miss class: {record.get('near_miss_classification') or '—'}",
        f"Found via: {record.get('search_strategy') or 'unknown'} / "
        f"{record.get('search_query') or 'unknown'}",
        f"Strategy: {record.get('strategy') or '—'}",
        f"Complete product: {record.get('complete_probability', 0):.0%} "
        f"({record.get('entity_type') or 'unknown'}, {record.get('entity_source') or '—'})"
        if isinstance(record.get("complete_probability"), (int, float))
        else "Complete product: —",
        f"Repair model: {record.get('repair_source') or '—'} / "
        f"{record.get('diagnosis_confidence') or '—'} diagnosis",
        f"Evidence score: {record.get('evidence_score', '—')}",
        f"Category: {record.get('category') or '—'}",
        f"Specialist advantage: "
        f"{record.get('specialist_advantage', 0):.0%}"
        if isinstance(record.get("specialist_advantage"), (int, float))
        else "Specialist advantage: —",
        f"Exit channel: {record.get('exit_channel') or '—'}",
        f"Confidence: {record.get('confidence', '—')}",
        f"Comps: {src}",
        f"Availability: {record.get('availability_n', 'unknown')}",
        f"Liquidity: {record.get('liquidity_label') or 'unknown'}",
    ]
    if isinstance(record.get("expected_profit"), (int, float)):
        lines.extend([
            f"Repair success assumption: {record.get('p_repair_success', 0):.0%}",
            f"Failure outcome: {_money(record.get('failure_profit'))} "
            f"(salvage {_money(record.get('salvage_value'))})",
            f"Expected cash profit: {_money(record.get('expected_profit'))} "
            f"({record.get('expected_roi_pct', 0):.0f}% EV ROI)",
            f"Economic profit: {_money(record.get('economic_profit'))} after "
            f"{record.get('labor_hours', 0):.1f}h labor",
            f"Max buy: {_money(record.get('max_buy_price'))}; "
            f"offer target: {_money(record.get('offer_target'))}",
            f"Required discount: {record.get('required_discount_pct', 0):.1f}% "
            f"({record.get('discount_band') or 'unknown'}); "
            f"downside profit: {_money(record.get('downside_profit'))}",
        ])
    if record.get("seller_symptoms"):
        lines.append("Seller symptoms: " + ", ".join(record["seller_symptoms"]))
    if record.get("parts_source"):
        lines.append(
            f"Parts basis: {record['parts_source']} "
            f"({record.get('parts_confidence', 0):.0%} confidence)"
        )
    seller_matches = record.get("seller_signal_matches") or []
    if seller_matches:
        lines.append(f"Information asymmetry: {', '.join(seller_matches)}")
    risk_matches = record.get("seller_risk_matches") or []
    if risk_matches:
        lines.append(f"Transaction risk: {', '.join(risk_matches)}")
    if record.get("fee_drag_flagged"):
        lines.append(
            f"Fee drag: flat fee is {record.get('fee_drag_pct', 0):.1f}% "
            f"of expected profit"
        )
    questions = record.get("due_diligence") or []
    if questions:
        lines.append("Before purchase:")
        lines.extend(f"- {question}" for question in questions)
    closest = record.get("closest_failed_detail")
    if isinstance(closest, dict):
        actual = closest.get("actual")
        threshold = closest.get("threshold")
        unit = closest.get("unit") or ""
        lines.append(
            f"Closest gate to {record.get('decision_target')}: "
            f"{closest.get('label')} {actual}{unit} vs {threshold}{unit}"
        )
    notes = record.get("notes")
    if notes:
        lines.append(f"Note: {notes}")
    return "\n".join(lines)


def _ascii_header(value: str) -> str:
    """ntfy/HTTP headers must be ASCII; emoji come from Tags, not the title."""
    return value.encode("ascii", "ignore").decode("ascii")


def _publish(topic: str, title: str, message: str, tags: str, click: str | None) -> bool:
    url = f"{config.NTFY_SERVER}/{topic}"
    headers = {
        "Title": _ascii_header(title[:250]) or "Reverb listing",
        "Tags": tags,
        "Priority": "default",
    }
    if click:
        headers["Click"] = click
    try:
        resp = httpx.post(
            url, content=message.encode("utf-8"), headers=headers, timeout=15.0
        )
    except httpx.RequestError as exc:
        log.error("ntfy request failed: %s", exc)
        return False
    if resp.status_code >= 300:
        log.error("ntfy HTTP %s: %s", resp.status_code, resp.text[:200])
        return False
    return True


def send_deal_alert(record: dict, review: bool = False) -> bool:
    """Publish a deal alert. `review=True` routes to the low-confidence topic.

    Returns True on success (or in DRY_RUN, always True after printing).
    """
    title = (record.get("title") or "Reverb listing")[:250]
    message = _build_message(record)
    click = record.get("web_url")
    tags = "wrench" if review else "moneybag"
    prefix = "Review find" if review else "Deal"

    if DRY_RUN:
        print(f"\n[notifier:{'review' if review else 'deal'}] {prefix}")
        print(f"  {title}")
        for line in message.splitlines():
            print(f"    {line}")
        print(f"  {click}")
        return True

    topic = config.NTFY_REVIEW_TOPIC if review else config.NTFY_TOPIC
    if not topic:
        log.warning("No ntfy topic configured; skipping alert.")
        return False
    return _publish(topic, f"{prefix}: {title}", message, tags, click)
