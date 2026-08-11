"""Configurable specialist fit and marketplace-opportunity diagnostics."""

from __future__ import annotations

import html
import json
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Optional

import config


CATEGORY_BY_PRODUCT_TYPE = {
    "keyboards-and-synths": "synth/keyboard",
    "pro-audio": "pro-audio",
    "effects-and-pedals": "pedals/processors",
    "dj-and-lighting": "DJ",
    "amps": "amps",
}


@dataclass(frozen=True)
class SpecialistAdvantage:
    score: float
    fault_skill: float
    category_advantage: float
    category: str
    matched_faults: tuple[str, ...]
    documentation: float = 0.0
    parts_availability: float = 0.0
    testability: float = 0.0


@dataclass(frozen=True)
class SellerOpportunity:
    score: float
    matches: tuple[str, ...]
    source_multiplier: float
    transaction_risk: float = 0.0
    risk_matches: tuple[str, ...] = ()


@dataclass(frozen=True)
class FeeDrag:
    flat_fee: float
    profit_ratio: Optional[float]
    flagged: bool
    rank_penalty: float


@lru_cache(maxsize=4)
def load_opportunity_config(path: Optional[str] = None) -> dict[str, Any]:
    config_path = Path(path or config.SKILLS_FILE)
    with config_path.open("r", encoding="utf-8") as fh:
        payload = json.load(fh)
    if not isinstance(payload.get("fault_skills"), dict):
        raise ValueError("skills config requires a fault_skills object")
    if not isinstance(payload.get("category_advantage"), dict):
        raise ValueError("skills config requires a category_advantage object")
    return payload


def report_category(product_type: Optional[str]) -> str:
    return CATEGORY_BY_PRODUCT_TYPE.get(product_type or "", "other")


def specialist_advantage(
    repair: Any,
    product_type: Optional[str],
    settings: Optional[dict[str, Any]] = None,
    listing: Optional[dict] = None,
) -> SpecialistAdvantage:
    """Score skill fit independently from the chance that a repair succeeds."""
    settings = settings or load_opportunity_config()
    category = report_category(product_type)
    category_score = float(
        settings["category_advantage"].get(
            category, settings["category_advantage"].get("other", 0.45)
        )
    )
    default_skill = float(settings.get("default_fault_skill", 0.45))
    configured = settings["fault_skills"]
    fault_names = tuple(
        str(getattr(fault, "name", "") or "").strip()
        for fault in (getattr(repair, "faults", None) or ())
        if str(getattr(fault, "name", "") or "").strip()
    )
    alias_matches: tuple[str, ...] = ()
    if listing:
        text = " ".join(
            str(listing.get(key) or "") for key in ("title", "description")
        )
        text = html.unescape(_TAG_RE.sub(" ", text)).casefold()
        alias_matches = tuple(
            name
            for name, profile in configured.items()
            if any(
                str(alias).casefold() in text
                for alias in (profile.get("aliases") or ())
            )
        )
    if alias_matches:
        symptom_only = {
            "no_power", "no_audio", "intermittent", "digital_dsp", "other"
        }
        fault_names = tuple(dict.fromkeys(
            [name for name in fault_names if name not in symptom_only]
            + list(alias_matches)
        ))
    weighting = settings.get("specialist_weighting")
    profiles = [configured.get(name) or {} for name in fault_names]
    fault_scores = [float(profile.get("score", default_skill)) for profile in profiles]
    # A multi-fault repair is only as aligned as its least familiar required job.
    fault_skill = min(fault_scores) if fault_scores else default_skill
    documentation = min(
        (float(profile.get("documentation", settings.get("default_documentation", 0.5))) for profile in profiles),
        default=float(settings.get("default_documentation", 0.5)),
    )
    parts_availability = min(
        (float(profile.get("parts_availability", settings.get("default_parts_availability", 0.5))) for profile in profiles),
        default=float(settings.get("default_parts_availability", 0.5)),
    )
    testability = min(
        (float(profile.get("testability", settings.get("default_testability", 0.5))) for profile in profiles),
        default=float(settings.get("default_testability", 0.5)),
    )
    if weighting:
        # No repair means no technician-specific edge. Category familiarity is
        # deliberately a small modifier, not a substitute for a bounded fault.
        if not fault_names:
            fault_skill = float(settings.get("working_item_skill", 0.15))
            documentation = parts_availability = testability = 0.5
        skill_fit = (
            float(weighting.get("fault_skill", 0.55)) * fault_skill
            + float(weighting.get("documentation", 0.15)) * documentation
            + float(weighting.get("parts_availability", 0.15)) * parts_availability
            + float(weighting.get("testability", 0.15)) * testability
        )
        score = 0.90 * skill_fit + 0.10 * category_score
    else:
        score = 0.70 * fault_skill + 0.30 * category_score
    return SpecialistAdvantage(
        score=round(max(0.0, min(score, 1.0)), 3),
        fault_skill=round(max(0.0, min(fault_skill, 1.0)), 3),
        category_advantage=round(max(0.0, min(category_score, 1.0)), 3),
        category=category,
        matched_faults=fault_names,
        documentation=round(documentation, 3),
        parts_availability=round(parts_availability, 3),
        testability=round(testability, 3),
    )


_TAG_RE = re.compile(r"<[^>]+>")


def seller_opportunity(
    listing: dict,
    source: str,
    settings: Optional[dict[str, Any]] = None,
) -> SellerOpportunity:
    """Return a small opportunity nudge; this is not valuation evidence."""
    settings = settings or load_opportunity_config()
    signal_config = settings.get("seller_signals") or {}
    text = " ".join(
        str(listing.get(key) or "") for key in ("title", "description")
    )
    text = html.unescape(_TAG_RE.sub(" ", text)).casefold()
    phrases = tuple(
        str(phrase).casefold() for phrase in signal_config.get("phrases", ())
    )
    matches = tuple(dict.fromkeys(phrase for phrase in phrases if phrase in text))
    multipliers = signal_config.get("source_multipliers") or {}
    source_key = source.split(":", 1)[0].casefold()
    multiplier = float(
        multipliers.get(source_key, multipliers.get("default", 0.8))
    )
    full_score_at = max(int(signal_config.get("matches_for_full_score", 2)), 1)
    score = min(len(matches) / full_score_at, 1.0) * multiplier
    risk_config = settings.get("transaction_risk_signals") or {}
    risk_matches = list(dict.fromkeys(
        str(phrase).casefold()
        for phrase in risk_config.get("phrases", ())
        if str(phrase).casefold() in text
    ))
    if source_key == "ebay":
        try:
            feedback_score = int(listing.get("seller_feedback_score"))
        except (TypeError, ValueError):
            feedback_score = None
        try:
            feedback_pct = float(listing.get("seller_feedback_percentage"))
        except (TypeError, ValueError):
            feedback_pct = None
        if feedback_score is not None and feedback_score < 10:
            risk_matches.append("seller feedback below 10")
        if feedback_pct is not None and feedback_pct < 95.0:
            risk_matches.append("seller feedback below 95%")
        if listing.get("returns_accepted") is False:
            risk_matches.append("no returns")
    risk_matches = tuple(dict.fromkeys(risk_matches))
    risk_full_at = max(int(risk_config.get("matches_for_full_score", 2)), 1)
    transaction_risk = min(len(risk_matches) / risk_full_at, 1.0)
    return SellerOpportunity(
        score=round(max(0.0, min(score, 1.0)), 3),
        matches=matches,
        source_multiplier=round(multiplier, 3),
        transaction_risk=round(transaction_risk, 3),
        risk_matches=risk_matches,
    )


def flat_fee_for_channel(resale_channel: str) -> float:
    channel = (resale_channel or "").casefold()
    if channel == "ebay":
        return float(config.EBAY_FINAL_VALUE_FEE_FLAT)
    if channel in {"local", "facebook", "cash", "sweetwater", "gear-exchange", "gear_exchange"}:
        return 0.0
    return float(config.PAYMENT_FEE_FLAT)


def fee_drag(profit: float, resale_channel: str) -> FeeDrag:
    """Measure the fixed transaction charge against expected net profit."""
    flat_fee = flat_fee_for_channel(resale_channel)
    ratio = flat_fee / profit if profit > 0 else None
    threshold = max(float(config.MAX_FLAT_FEE_PROFIT_PCT), 0.0001)
    flagged = bool(ratio is not None and ratio > threshold)
    excess = max((ratio or 0.0) / threshold - 1.0, 0.0)
    penalty = min(float(config.FEE_DRAG_MAX_RANK_PENALTY), excess * 2.0)
    return FeeDrag(
        flat_fee=round(flat_fee, 2),
        profit_ratio=round(ratio, 4) if ratio is not None else None,
        flagged=flagged,
        rank_penalty=round(penalty, 2),
    )


def target_scan_priority(index: int, target: dict) -> tuple[int, int, int]:
    """Run exact, complex/high-value categories before broad commodity scans."""
    strategy_rank = {
        "exact": 0,
        "alias": 1,
        "symptom": 2,
        "vague": 3,
    }.get(str(target.get("search_strategy") or ""), 0)
    exact_rank = (
        strategy_rank
        if target.get("scan_lane")
        else 0 if index > config.BROAD_TARGET_COUNT else 3
    )
    category_rank = {
        "synth/keyboard": 0,
        "pro-audio": 1,
        "DJ": 2,
        "amps": 3,
        "pedals/processors": 4,
        "other": 5,
    }.get(report_category(target.get("product_type")), 5)
    return exact_rank, category_rank, index


def target_scan_lane(index: int, target: dict) -> str:
    """Split frequent exact-model retrieval from broad/long-tail discovery."""
    if target.get("scan_lane"):
        return str(target["scan_lane"])
    if target.get("repair_hunter"):
        return "repair"
    if target.get("query") in config.DISABLED_LOW_VALUE_TARGETS:
        return "disabled"
    if index <= config.BROAD_TARGET_COUNT:
        return "discovery"
    return "fast" if target.get("query") in config.FAST_TARGET_QUERIES else "discovery"
