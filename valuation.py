"""Listing -> canonical Reverb product -> conservative resale estimate.

Two hard parts:
  1. Matching a noisy listing title to the correct Price Guide entry (rapidfuzz).
  2. Trusting the resulting number. Reverb's sold-transaction API is retired,
     so current exact-product asks, cross-market agreement, dispersion, age,
     and optional advisor evidence feed an explicit evidence score.

Reconciliation rules (see `_reconcile`):
  - Reverb median far above the guide's high estimate  -> "suspect", clamped.
  - Reverb + eBay present and agree                     -> blend, keep confidence
    (agreement overrides a stale estimated_value band).
  - Reverb + eBay disagree                              -> take the conservative
    (lower) value and downgrade confidence.
  - Only one source                                     -> use it, gated by which.

Confidence: "exact" | "fuzzy" | "suspect" | "none" describes product matching.
Actionability is classified separately in decision.py from obtainable evidence.
"""

from __future__ import annotations

import logging
import re
from datetime import date, datetime, timezone
from dataclasses import dataclass, field, replace
from typing import Optional

from rapidfuzz import fuzz

import config
from entity_classifier import UNKNOWN, VALUABLE_ENTITY_TYPES, deterministic_entity_assessment
from reverb_client import ReverbClient

log = logging.getLogger(__name__)


@dataclass
class Valuation:
    est_resale: Optional[float]      # final, reconciled estimate
    comp_n: int                      # Reverb sold comps backing it
    confidence: str                  # exact | fuzzy | suspect | none
    match_score: float
    guide_id: Optional[str] = None
    guide_title: Optional[str] = None
    reverb_median: Optional[float] = None
    ebay_median: Optional[float] = None
    ebay_n: int = 0
    reverb_market_n: int = 0       # exact-product active asks, not sold comps
    reverb_active_estimate: Optional[float] = None
    ebay_active_estimate: Optional[float] = None
    active_source_agreement: Optional[float] = None
    advisor_sell_fast: Optional[float] = None
    advisor_agreement: Optional[float] = None
    est_value_low: Optional[float] = None
    est_value_high: Optional[float] = None
    sources_agree: Optional[bool] = None
    notes: str = ""
    # Current supply snapshots for longitudinal liquidity tracking. These are
    # deliberately separate from comp_n, which means actual sold observations.
    market_inventory: dict[str, dict] = field(default_factory=dict, repr=False)
    market_value: Optional[float] = None
    fast_sale_value: Optional[float] = None
    downside_value: Optional[float] = None
    liquidation_value: Optional[float] = None
    retail_used_ask: Optional[float] = None
    retail_used_source: Optional[str] = None
    retail_used_url: Optional[str] = None

    def __post_init__(self) -> None:
        # est_resale remains the public compatibility field, but it now has a
        # precise meaning: the competitive fast-sale underwriting value.
        if self.fast_sale_value is None:
            self.fast_sale_value = self.est_resale
        if self.est_resale is None:
            self.est_resale = self.fast_sale_value
        fast = self.fast_sale_value
        if fast is None:
            return

        market_candidates: list[float] = []
        if self.comp_n > 0 and self.reverb_median is not None:
            market_candidates.append(float(self.reverb_median))
        if self.ebay_active_estimate is None and self.ebay_median is not None:
            market_candidates.append(float(self.ebay_median))
        if self.reverb_active_estimate is not None:
            market_candidates.append(
                float(self.reverb_active_estimate)
                / max(config.REVERB_ACTIVE_FALLBACK_DISCOUNT, 0.01)
                * config.REVERB_MARKET_VALUE_ASK_RATIO
            )
        if self.ebay_active_estimate is not None:
            market_candidates.append(
                float(self.ebay_active_estimate)
                / max(config.EBAY_ASKING_FALLBACK_DISCOUNT, 0.01)
                * config.EBAY_MARKET_VALUE_ASK_RATIO
            )
        if self.advisor_sell_fast is not None:
            market_candidates.append(float(self.advisor_sell_fast))
        if self.market_value is None:
            patient = min(market_candidates) if market_candidates else fast
            self.market_value = round(max(fast, patient), 2)
        if self.downside_value is None:
            downside_candidates = [fast * config.DOWNSIDE_VALUE_RATIO]
            for source, market in self.market_inventory.items():
                low = market.get("low")
                if low is None:
                    continue
                ratio = (
                    config.REVERB_ACTIVE_FALLBACK_DISCOUNT
                    if source == "reverb"
                    else config.EBAY_ASKING_FALLBACK_DISCOUNT
                )
                downside_candidates.append(float(low) * ratio)
            self.downside_value = round(
                max(0.0, min(downside_candidates, default=fast)), 2
            )
        if self.liquidation_value is None:
            self.liquidation_value = self.downside_value


def calibrate_underwriting_values(val: Valuation) -> Valuation:
    """Separate market reference, fast sale, and liquidation by evidence type.

    Active asks are supply evidence. Without transaction-level sold prices they
    must not retain the same value for both patient-market and quick-exit math.
    This function is called after advisor and retail ceilings so the haircut is
    applied once to the final obtainable evidence packet.
    """
    if val.fast_sale_value is None:
        return val

    current_fast = float(val.fast_sale_value)
    market = float(val.market_value or current_fast)
    active_n = int(val.reverb_market_n or 0) + int(val.ebay_n or 0)
    basis = "sold_transactions" if val.comp_n > 0 else "active_asks"

    if val.comp_n <= 0 and active_n > 0:
        # The pre-calibration fallback is already a discounted active-market
        # estimate. Treat that as market value, not as guaranteed liquidation.
        market = min(market, current_fast)
        fast = market * config.ACTIVE_ONLY_FAST_SALE_RATIO
        liquidation = fast * config.ACTIVE_ONLY_LIQUIDATION_RATIO
    elif val.comp_n <= 0:
        basis = "guide_or_advisor_only"
        fast = min(current_fast, market * config.GUIDE_ONLY_FAST_SALE_RATIO)
        liquidation = fast * config.ACTIVE_ONLY_LIQUIDATION_RATIO
    else:
        fast = current_fast
        liquidation = min(
            float(val.downside_value or fast),
            fast * config.DOWNSIDE_VALUE_RATIO,
        )

    existing_downside = val.downside_value
    if existing_downside is not None:
        liquidation = min(liquidation, float(existing_downside))
    note = (
        f"underwriting basis={basis}; market ${market:.0f}, "
        f"fast-sale ${fast:.0f}, liquidation ${liquidation:.0f}"
    )
    return replace(
        val,
        est_resale=round(max(0.0, fast), 2),
        market_value=round(max(0.0, market), 2),
        fast_sale_value=round(max(0.0, fast), 2),
        downside_value=round(max(0.0, liquidation), 2),
        liquidation_value=round(max(0.0, liquidation), 2),
        notes=f"{val.notes}; {note}" if val.notes else note,
    )


def apply_advisor_ceiling(val: Valuation, advisor: Optional[dict]) -> Valuation:
    """Use a public sell-fast recommendation as corroboration and a ceiling."""
    if not advisor or not advisor.get("sell_fast"):
        return val
    ceiling = float(advisor["sell_fast"])
    active_n = val.reverb_market_n + val.ebay_n
    if (
        val.est_resale is None
        and active_n >= 2
        and val.match_score >= 80.0
    ):
        note = (
            f"Sweetwater {advisor.get('condition') or 'working'} sell-fast "
            f"valuation ${ceiling:.2f}, corroborated by {active_n} active asks"
        )
        return replace(
            val,
            est_resale=round(ceiling, 2),
            fast_sale_value=round(ceiling, 2),
            downside_value=round(ceiling * config.DOWNSIDE_VALUE_RATIO, 2),
            confidence="fuzzy",
            advisor_sell_fast=ceiling,
            advisor_agreement=0.0,
            notes=f"{val.notes}; {note}" if val.notes else note,
        )
    if val.est_resale is None:
        return replace(val, advisor_sell_fast=ceiling)
    mean = (val.est_resale + ceiling) / 2.0
    agreement = abs(val.est_resale - ceiling) / mean if mean else None
    if ceiling >= val.est_resale:
        note = (
            f"Sweetwater {advisor.get('condition') or 'working'} sell-fast "
            f"cross-check ${ceiling:.2f}"
        )
        return replace(
            val,
            advisor_sell_fast=ceiling,
            advisor_agreement=agreement,
            notes=f"{val.notes}; {note}" if val.notes else note,
        )
    note = (
        f"resale capped to Sweetwater {advisor.get('condition') or 'working'} "
        f"sell-fast ${ceiling:.2f}"
    )
    return replace(
        val,
        est_resale=round(ceiling, 2),
        fast_sale_value=round(ceiling, 2),
        downside_value=round(ceiling * config.DOWNSIDE_VALUE_RATIO, 2),
        advisor_sell_fast=ceiling,
        advisor_agreement=agreement,
        notes=f"{val.notes}; {note}" if val.notes else note,
    )


def apply_retail_used_crosscheck(
    val: Valuation,
    retail: Optional[dict],
) -> Valuation:
    """Apply a fresh dealer-used ask as a discounted supporting ceiling."""
    if not retail or retail.get("asking_price") is None:
        return val
    try:
        age = (
            datetime.now(timezone.utc).date()
            - date.fromisoformat(str(retail["observed_at"]))
        ).days
        asking = float(retail["asking_price"])
    except (KeyError, TypeError, ValueError):
        return val
    if age < 0 or age > config.RETAIL_USED_MAX_AGE_DAYS or asking <= 0:
        return val
    fast_ceiling = round(asking * config.RETAIL_USED_MARKET_VALUE_ASK_RATIO, 2)
    fast = (
        min(float(val.fast_sale_value), fast_ceiling)
        if val.fast_sale_value is not None else fast_ceiling
    )
    market = (
        min(float(val.market_value), asking)
        if val.market_value is not None else asking
    )
    source = str(retail.get("source") or "retail used")
    note = (
        f"{source} used ask ${asking:.2f} observed {retail['observed_at']}; "
        f"discounted fast-sale ceiling ${fast_ceiling:.2f}"
    )
    return replace(
        val,
        est_resale=round(fast, 2),
        fast_sale_value=round(fast, 2),
        market_value=round(max(fast, market), 2),
        downside_value=round(
            min(float(val.downside_value or fast), fast * config.DOWNSIDE_VALUE_RATIO),
            2,
        ),
        retail_used_ask=asking,
        retail_used_source=source,
        retail_used_url=retail.get("url"),
        notes=f"{val.notes}; {note}" if val.notes else note,
    )


def _money(obj) -> Optional[float]:
    """Pull a float from a Reverb money dict ({amount} / {amount_cents})."""
    if isinstance(obj, dict):
        if obj.get("amount") is not None:
            try:
                return float(obj["amount"])
            except (TypeError, ValueError):
                pass
        if obj.get("amount_cents") is not None:
            try:
                return float(obj["amount_cents"]) / 100.0
            except (TypeError, ValueError):
                pass
    elif isinstance(obj, (int, float)):
        return float(obj)
    return None


def _estimated_value_band(entry: dict) -> tuple[Optional[float], Optional[float]]:
    ev = entry.get("estimated_value") or {}
    return _money(ev.get("price_low")), _money(ev.get("price_high"))


def _active_asking_estimate(market: dict, base_discount: float) -> float:
    """Convert fresh active asks into a conservative liquidation estimate."""
    estimate = min(
        market.get("p25", market["median"]),
        market["median"] * base_discount,
    )
    age_days = market.get("median_age_days")
    if age_days is not None and age_days > config.ACTIVE_ASK_STALE_AFTER_DAYS:
        stale_months = (age_days - config.ACTIVE_ASK_STALE_AFTER_DAYS) / 30.0
        stale_factor = max(
            config.ACTIVE_ASK_MIN_STALE_FACTOR,
            1.0 - stale_months * config.ACTIVE_ASK_STALE_DISCOUNT_PER_30_DAYS,
        )
        estimate *= stale_factor
    return round(estimate, 2)


def _category_family(obj: dict) -> str:
    """Top-level category family from a listing/guide entry's categories.

    e.g. "Effects and Pedals / Distortion" -> "effects and pedals". Used to keep
    matches within the same kind of gear (a pedal must not match a mixer).
    """
    cats = obj.get("categories")
    if isinstance(cats, list) and cats and isinstance(cats[0], dict):
        full = cats[0].get("full_name") or ""
        if full:
            return full.split("/")[0].strip().lower()
    product_type = obj.get("product_type") or obj.get("root_category_slug")
    if product_type:
        return str(product_type).replace("-", " ").strip().lower()
    return ""


# Listings that aren't a working/complete unit: the sold comp doesn't apply, so
# these must never auto-alert (they otherwise produce huge fake margins).
_NOT_ITEM_PATTERNS = (
    "box only", "box for", "empty box", "empty enclosure", "enclosure only",
    "case only", "housing only", "gehause", "gehäuse", "pcb only", "no pcb",
    "manual only", "footswitch only", "knob only", "*box*",
    # Parts / accessories that fuzzy-match the full unit's guide entry.
    "cover plate", "expansion board", "foot switch for", "footswitch for",
    "cpu board", "control module", "replacement board", "faceplate only",
    "modulation board", "complete upgrade kit", "upgrade kit for",
    "underlay mount plate", "encoder knob underlay",
    "power supply for", "adapter for", "bracket for",
    # Documentation / boards / memorabilia (seen in eBay search noise).
    "user manual", "service manual", "owner's manual", "owners manual",
    "main board", "logic board", "poster", "catalog", "brochure",
    "box & inserts only", "inserts only", "screen replacement", "arm rest",
    "rack tubes", "hardware lot", "cymbal pad", "kick pad", "drum pad for",
    "drum rack", "top hat only", "tweeter and woofer", "guts of a",
    "body shell", "messenger bag", "controller case",
    "carry bag kit", "carry bag for", "case for mpc", "case for op-1",
    "stand for", "stands for", "desktop stand", "tier stand",
    "replacement rubber foot", "replacement battery cover",
    "replacement keycap", "keycap replacement", "scissor mechanism replacement",
    "replacement side panel", "replacement bottom panel",
    "replacement end cheek", "replacement end panel",
    "replacement input jack", "replacement 1/4 inch input jack",
    "replacement keys", "replacement pads", "pads and sensor",
    "fat pads", "thick pads",
    "headphone board", "pad sensor board", "timecode chip board",
    "speaker grill part", "tweeter gasket", "tweeter gaskets",
    "cabinets/crossovers", "cabinets and crossovers", "empty cabinets",
    "cabinets only",
    "felt ring for", "rubber ring for", "flight case",
    "data cassette",
)


def _not_actual_item(listing: dict) -> bool:
    entity = deterministic_entity_assessment(
        listing, str(listing.get("_expected_query") or "") or None
    )
    if (
        entity.entity_type != UNKNOWN
        and entity.entity_type not in VALUABLE_ENTITY_TYPES
        and entity.complete_probability < 0.70
    ):
        return True
    title = str(listing.get("title") or "").lower().strip()
    description = re.sub(
        r"<[^>]+>", " ", str(listing.get("description") or "")
    ).lower().strip()
    text = f"{title} {description}"
    if any(p in text for p in _NOT_ITEM_PATTERNS):
        return True
    title_only_patterns = (
        r"\b(original|replacement)\s+handle\b",
        r"\b(original|replacement)\s+chassis\b",
        r"\b(original|replacement)\s+(?:piano\s+)?key(?:cap)?\b",
        r"\breplacement\b.{0,35}\bkeys?\b",
        r"\bkey\s+cap\b",
        r"\bknob cap replacement\b",
        r"\b(?:piano\s+)?key(?:cap)?\s+replacement\b",
        r"\b(?:replacement\s+)?battery cover\b",
        r"\b(?:replacement\s+)?rubber (?:foot|feet)\b",
        r"\b(?:left|right)?\s*(?:black\s+)?side panel\b",
        r"\bbottom panel\b",
        r"\bpad kit\b",
        r"\bwood sides?\b",
        r"\b(?:amp|amplifier|dust)\s+cover\b",
        r"\bcover fabric\b",
        r"\bslider\s+(?:orange|red|yellow|blue|green|white|black)\b",
        r"\b(?:carry|gig)\s+bag(?:\s+kit)?\b",
        r"\bcase\s+for\b",
        r"\b(?:road|flight)\s+case\b",
        r"\bdeck\s?saver\b",
        r"\bpad assembly\b",
        r"\breplacement part\b",
        r"\baccessory\b",
        r"\bdata tape\b",
        r"\b(?:voice|filter)\s+chips?\s*(?:\(|bundle|set|lot|replacement|accessory)",
        r"\bmotorized fader\b.*\b(?:part|part#)\b",
        r"^(?:yamaha\s+)?dx-?7\s+(?:voice|data|rom).*\bcartridge\b",
        r"\bknob\s+(pink|blue|green|white|purple|red|black)\b",
        r"\b(tape out|rec function|pitch control)\s+pcb\b",
        r"\boem\b.*\b(pcb|potentiometer|knob)\b",
        r"\bsynth(?:esizer)? parts?\b",
        r"\bproduction center case\s*$",
        r"\b(?:speaker\s+)?grill part\b",
        r"\bja0518a\b",
        # Exact-model searches also return service parts whose titles retain
        # the full model name. They must not inherit the complete unit's comp.
        r"\binstruction manual\b",
        r"\bservice notes?\b",
        r"\bbox\s*(?:and|&|with)?\s*accessories\b",
        r"\b(?:firmware and sound chips?|rom chipset|eprom upgrade)\b",
        r"\btweeter only\b",
        r"\breplacement\b.{0,40}\b(?:tweeter|woofer|trim plate|front plate)\b",
        r"\b(?:front|rear) metal trim plate\b",
        r"\bmod service\b.*\bno (?:pedal|unit)\b",
        r"\bpush button tact switch\b",
        r"\bbutton caps?\s+lot\b",
        r"\bswitch control panel\b",
        r"\bwiring harness\b",
    )
    if any(re.search(pattern, title) for pattern in title_only_patterns):
        return True
    # Some parts sellers keep the complete product title while the very short
    # description reveals the actual item (for example "Front Panel. Tested").
    if len(description) < 250 and re.match(
        r"^(front panel|rear panel|metal parts?|manuals?\b|original manuals?\b|"
        r"great condition\b.*\bscreen\b|(?:original\s+)?(?:lcd\s+)?screen\b)",
        description,
    ):
        return True
    return False


def matches_exact_target(listing: dict, query: str) -> bool:
    """Reject accessories and sibling editions from an exact-model search."""
    if _not_actual_item(listing):
        return False
    title = str(listing.get("title") or "").lower()
    identity = " ".join(
        str(listing.get(key) or "") for key in ("make", "model", "title")
    ).lower()
    query = query.lower().strip()
    if "maschine mk3" in query and re.search(r"\b(?:mikro|mini)\b", identity):
        return False
    if "keylab" in query and "essential" not in query and "essential" in identity:
        return False

    suffix_aliases = {"mkiii": "mk3", "mkii": "mk2", "mkiv": "mk4"}
    token_aliases = {"ii": "2", "iii": "3", "iv": "4"}

    def normalize_token(token: str) -> str:
        token = token_aliases.get(token, token)
        for old, new in suffix_aliases.items():
            if token.endswith(old):
                return f"{token[:-len(old)]}{new}"
        return token

    def tokens(text: str) -> set[str]:
        return {
            normalize_token(token)
            for token in re.findall(r"[a-z0-9]+", text)
        }

    query_tokens = tokens(query)
    identity_tokens = tokens(identity)
    # Treat concatenated/hyphenated identifiers as model codes. A plain space
    # is excluded so brand-plus-number names such as "Acoustic 114" are not
    # mistaken for one indivisible code.
    model_code_re = re.compile(r"\b([a-z]{1,8})-?(\d{1,4})([a-z]+)?\b")
    query_codes = {
        (letters, digits, suffix or "")
        for letters, digits, suffix in model_code_re.findall(query)
    }
    identity_codes = {
        (letters, digits, suffix or "")
        for letters, digits, suffix in model_code_re.findall(identity)
    }
    # A model code must match as a code, not merely as a substring. Without
    # this, the numeric token in OP-1 incorrectly matches the "1" in MK-16.
    if any(
        not any(
            seen_letters == letters and seen_digits == digits
            for seen_letters, seen_digits, _ in identity_codes
        )
        for letters, digits, _ in query_codes
        if letters not in {"mk", "gen", "mark"}
    ):
        return False
    # BD-2W, DS-1W, RC-505MKII, etc. are distinct resale products. Extra model
    # suffixes must not inherit the base unit's valuation.
    protected_suffixes = {"w"}  # Boss Waza compact-pedal suffix.
    for letters, digits, suffix in query_codes:
        sibling_suffixes = {
            seen_suffix
            for seen_letters, seen_digits, seen_suffix in identity_codes
            if seen_letters == letters and seen_digits == digits
        }
        if (
            sibling_suffixes
            and suffix not in sibling_suffixes
            and (suffix in protected_suffixes or sibling_suffixes & protected_suffixes)
        ):
            return False
    identity_compact = "".join(
        normalize_token(token)
        for token in re.findall(r"[a-z0-9]+", identity)
    )
    query_model_tokens = {
        token for token in query_tokens
        if any(char.isdigit() for char in token)
    }
    if any(
        token not in identity_tokens and token not in identity_compact
        for token in query_model_tokens
    ):
        return False

    edition_tokens = {
        "pro", "plus", "field", "desktop", "tracks", "rhythm", "samples",
        "cycles", "mk2", "mk3", "mk4", "xd", "xl", "fs", "cs", "cp",
        "dx", "yc",
    }
    if not (query_tokens & edition_tokens).issubset(identity_tokens):
        return False

    maker_tokens = {
        "adam", "akai", "ampeg", "arturia", "asm", "audient", "ableton",
        "behringer", "bogner", "boss", "denon", "dirtywave", "elektron",
        "engineering", "ensoniq", "fender", "focal", "focusrite", "genelec",
        "hologram", "korg", "line", "mackie", "moog", "motu", "native",
        "neumann", "novation", "pioneer", "polyend", "rane", "rme", "roland",
        "strymon", "tascam", "teenage", "technics", "universal", "yamaha",
        "zoom",
    }
    # Marketplace sellers often append a comma-separated list of competing
    # products for search exposure ("Kemper, Quad Cortex, Helix ... killer").
    # Do not let token-set fuzzy matching turn that list into an exact model.
    title_makers = tokens(title) & maker_tokens
    compact_query = re.sub(r"[^a-z0-9]", "", query)
    compact_title = re.sub(r"[^a-z0-9]", "", title)
    comparison_listing = bool(
        len(title_makers) >= 3
        or re.search(r"\b(?:killer|alternative to|competitor to)\b", title)
    )
    if comparison_listing and compact_query not in compact_title:
        return False
    descriptive_tokens = {
        token for token in query_tokens
        if token not in maker_tokens
        and token not in query_model_tokens
        and len(token) > 2
    }
    if not descriptive_tokens.issubset(identity_tokens):
        return False
    return max(
        fuzz.token_set_ratio(query, identity),
        fuzz.partial_ratio(query, identity),
    ) >= 75


def _listing_make_model(listing: dict) -> tuple[str, str]:
    expected_query = str(listing.get("_expected_query") or "").strip()
    if expected_query:
        return "", expected_query
    make = (listing.get("make") or "").strip()
    model = (listing.get("model") or "").strip()
    invalid = {"does not apply", "doesn't apply", "n/a", "na", "unknown"}
    if model.lower() in invalid:
        model = ""
    if make and not model:
        title = (listing.get("title") or "").strip()
        model = re.sub(
            rf"^\W*{re.escape(make)}\b[\s:,-]*",
            "",
            title,
            count=1,
            flags=re.IGNORECASE,
        ).strip()
    if not (make or model):
        return "", (listing.get("title") or "").strip()
    if not model or model.lower() == make.lower():
        return "", ""
    return make, model


def _entry_make_model(entry: dict) -> str:
    make = (entry.get("make") or "").strip()
    model = (entry.get("model") or "").strip()
    if make or model:
        return f"{make} {model}".strip()
    return (entry.get("title") or "").strip()


def _year(value) -> Optional[int]:
    """First 4-digit year in a string: '1982'->1982, '1980s'->1980,
    '1994 - Present'->1994. None when absent."""
    if not value:
        return None
    m = re.search(r"(19|20)\d{2}", str(value))
    return int(m.group(0)) if m else None


def _model_tokens(text: str) -> set[str]:
    """Distinctive model-number tokens — alphanumerics containing a digit
    (e.g. 'a7x', '1642', 'ufx1204'). These should match between a listing and
    its guide entry; a missing one means a wrong variant (A7X vs A8X)."""
    return {
        t for t in re.findall(r"[a-z0-9]+", text.lower())
        if len(t) >= 2 and any(c.isdigit() for c in t)
    }


def _model_identity_conflict(make: str, model: str, title: str) -> bool:
    """Detect contradictory structured identity such as HS80M vs HS50M."""
    wanted = _model_tokens(model)
    title_tokens = _model_tokens(title)
    if not wanted or not title_tokens or wanted & title_tokens:
        return False

    def alpha_signature(token: str) -> str:
        return re.sub(r"\d", "", token)

    return any(
        alpha_signature(want)
        and alpha_signature(want) == alpha_signature(seen)
        and want != seen
        for want in wanted
        for seen in title_tokens
    )


_GENERATION_RE = re.compile(r"\b(?:mk|mark|gen)\s*-?\s*(\d+)\b", re.IGNORECASE)


def _entry_variant_conflict(target: str, candidate: str) -> bool:
    """Reject pair/single and explicit generation mismatches."""
    if _is_pair_text(target) != _is_pair_text(candidate):
        return True
    target_generations = set(_GENERATION_RE.findall(target))
    candidate_generations = set(_GENERATION_RE.findall(candidate))
    return target_generations != candidate_generations and bool(
        target_generations or candidate_generations
    )


def _is_pair_text(text: str) -> bool:
    lowered = text.lower()
    return any(
        token in lowered
        for token in (
            "(pair)", " pair", "matched pair", "2x ", "set of 2",
            "coppia", "coppie", "paar", "paire", "pareja",
        )
    )


def best_guide_match(
    client: ReverbClient, make: str, model: str, family: str = "",
    listing_year: Optional[int] = None,
) -> tuple[Optional[dict], float]:
    """Return (best_entry, score 0-100). score is 0 when nothing is found.

    Guards against false positives:
      - `family`: a guide entry in a different category (e.g. a mixer) is
        rejected outright, so a pedal can't match non-pedal gear.
      - make mismatch: a candidate whose brand clearly differs is penalized.
      - year/era: when the listing has a year, an entry from the same era is
        boosted and a far-off one penalized, so a vintage MIJ unit prefers the
        vintage guide entry over the generic (modern) one.
    """
    query = f"{make} {model}".strip()
    if not query:
        return None, 0.0

    entries = client.search_price_guide_entries(query)
    if not entries:
        return None, 0.0

    target = query.lower()
    make_l = make.strip().lower()
    want_tokens = _model_tokens(target)
    best_entry: Optional[dict] = None
    best_score = 0.0
    for entry in entries:
        candidate = _entry_make_model(entry).lower()
        if not candidate:
            continue
        # A generic listing is treated as one unit unless it explicitly says
        # pair. This prevents a single monitor from inheriting pair pricing.
        if _entry_variant_conflict(target, candidate):
            continue
        # Category gate: reject cross-family matches (pedal vs mixer/preamp).
        entry_family = _category_family(entry)
        if family and entry_family and family != entry_family:
            continue
        # token_set_ratio is robust to extra words like "(Made in Japan)".
        score = fuzz.token_set_ratio(target, candidate)
        # Penalize a brand mismatch so we don't match across makes.
        entry_make = (entry.get("make") or "").strip().lower()
        if make_l and entry_make and fuzz.partial_ratio(make_l, entry_make) < 80:
            score *= 0.6
        # Model-number gate: a distinctive token the candidate lacks means a
        # wrong variant (A7X vs A8X, 1048 vs AH350SMX) -> heavy penalty.
        if want_tokens:
            cand_tokens = _model_tokens(candidate) | set(re.findall(r"[a-z0-9]+", candidate))
            if want_tokens - cand_tokens:
                score *= 0.5
        # Era nudge: prefer same-decade entries when the listing has a year.
        entry_year = _year(entry.get("year"))
        if listing_year and entry_year:
            diff = abs(listing_year - entry_year)
            if diff <= 5:
                score += 6
            elif diff >= 20:
                score *= 0.85
        if score > best_score:
            best_score = score
            best_entry = entry
    return best_entry, best_score


def _reconcile(
    reverb_median: Optional[float],
    ebay_median: Optional[float],
    ev_low: Optional[float],
    ev_high: Optional[float],
    base_conf: str,
) -> tuple[Optional[float], str, Optional[bool], str]:
    """Combine sources into (est_resale, confidence, sources_agree, notes)."""
    notes: list[str] = []

    sources_agree: Optional[bool] = None
    if reverb_median is not None and ebay_median is not None:
        mean = (reverb_median + ebay_median) / 2
        if mean:
            sources_agree = abs(reverb_median - ebay_median) / mean <= config.SOURCE_AGREEMENT_PCT

    # Both sources present.
    if reverb_median is not None and ebay_median is not None:
        if sources_agree:
            w = config.EBAY_BLEND_WEIGHT
            est = reverb_median * (1 - w) + ebay_median * w
            notes.append("reverb+ebay agree; blended")
            return round(est, 2), base_conf, True, "; ".join(notes)
        est = min(reverb_median, ebay_median)
        notes.append("reverb/ebay disagree; using conservative min")
        conf = "suspect" if base_conf == "exact" else base_conf
        return round(est, 2), conf, False, "; ".join(notes)

    # Reverb only. Keep the real median (don't hide a possible deal), but flag
    # it suspect when it sits far above the guide's own high estimate so it goes
    # to the review channel for a human call rather than auto-alerting.
    if reverb_median is not None:
        if ev_high and reverb_median > ev_high * config.ESTIMATED_VALUE_MAX_RATIO:
            notes.append(
                f"reverb median {reverb_median:.0f} >> est_value high {ev_high:.0f} "
                "(verify match)"
            )
            return round(reverb_median, 2), "suspect", None, "; ".join(notes)
        return round(reverb_median, 2), base_conf, None, "; ".join(notes)

    # eBay only.
    if ebay_median is not None:
        notes.append("ebay-only (no reverb comps)")
        return round(ebay_median, 2), "fuzzy", None, "; ".join(notes)

    # Neither: fall back to the guide's estimated_value midpoint if present.
    if ev_low is not None and ev_high is not None:
        notes.append("estimated_value band only (no sold comps)")
        return round((ev_low + ev_high) / 2, 2), "fuzzy", None, "; ".join(notes)

    return None, base_conf, None, ""


def estimate_resale(
    client: ReverbClient, listing: dict, ebay_client=None, browse_client=None
) -> Valuation:
    """Estimate working resale value, cross-checked across sources."""
    make, model = _listing_make_model(listing)
    if _model_identity_conflict(make, model, listing.get("title") or ""):
        return Valuation(
            est_resale=None,
            comp_n=0,
            confidence="none",
            match_score=0.0,
            notes="structured model conflicts with listing title",
        )
    family = _category_family(listing)
    ebay_category_id = listing.get("ebay_category_id")
    listing_year = _year(listing.get("year"))
    csp_id = listing.get("comparison_shopping_page_id")
    entry = client.get_comparison_entry(csp_id) if csp_id else None
    if entry and _entry_variant_conflict(
        f"{make} {model}".strip(), _entry_make_model(entry)
    ):
        entry = None
    score = 100.0 if entry else 0.0
    if entry is None:
        entry, score = best_guide_match(
            client, make, model, family=family, listing_year=listing_year
        )

    if not entry or score < config.MIN_GUIDE_MATCH_FLOOR:
        # Reverb retired the public Price Guide API in July 2026. For Reverb
        # listings with structured make/model fields, fall back to a deliberately
        # conservative estimate from current US eBay working asks. This is not
        # sold data and therefore receives fuzzy product-match confidence.
        if (
            browse_client is not None
            and config.EBAY_ASKING_FALLBACK_ENABLED
            and (make or model)
        ):
            market = browse_client.active_price_stats(
                make, model, category_id=ebay_category_id
            )
            if market and market.get("median") is not None:
                estimate = _active_asking_estimate(
                    market, config.EBAY_ASKING_FALLBACK_DISCOUNT
                )
                structured_identity = bool(
                    str(listing.get("make") or "").strip()
                    and str(listing.get("model") or "").strip()
                    and matches_exact_target(listing, f"{make} {model}")
                )
                expected_query = str(listing.get("_expected_query") or "").strip()
                # _expected_query is attached only after the caller's strict
                # exact-target gate has accepted the listing.
                validated_target = bool(expected_query)
                # A verified seller/API make+model can support manual-action
                # evidence even when Reverb has no canonical page. Keep it
                # fuzzy (80), so this path cannot masquerade as an exact match.
                fallback_match_score = (
                    max(score, 80.0)
                    if structured_identity or validated_target
                    else score
                )
                enough_market = market["n"] >= config.EBAY_ASKING_FALLBACK_MIN_N
                notes = (
                    "active eBay asking fallback (not sold comps); "
                    f"using conservative ${estimate:.0f} from n={market['n']}"
                    if enough_market
                    else "active eBay asks retained for corroboration; "
                    f"sample too small (n={market['n']}, need "
                    f"{config.EBAY_ASKING_FALLBACK_MIN_N})"
                )
                return Valuation(
                    est_resale=round(estimate, 2) if enough_market else None,
                    comp_n=0,
                    confidence="fuzzy",
                    match_score=fallback_match_score,
                    ebay_median=market["median"],
                    ebay_n=market["n"],
                    ebay_active_estimate=estimate,
                    notes=notes,
                    market_inventory={"ebay": market},
                )
        return Valuation(
            est_resale=None, comp_n=0, confidence="none", match_score=score
        )

    guide_id = entry.get("id")
    ev_low, ev_high = _estimated_value_band(entry)
    base_conf = "exact" if score >= config.MIN_MATCH_SCORE else "fuzzy"

    # Reverb sold comps over the realistic working-condition band, then any.
    reverb_median: Optional[float] = None
    reverb_n = 0
    if guide_id is not None and client.price_guide_available is not False:
        stats = client.get_sold_stats(guide_id, conditions=config.RESALE_COMP_CONDITIONS)
        if not stats:
            stats = client.get_sold_stats(guide_id, conditions=None)
        if stats:
            reverb_median = stats["median"]
            reverb_n = stats["n"]

    # With the transaction API retired, use exact canonical-product Reverb
    # inventory as a conservative, explicitly labeled fallback. The lower
    # quartile is additionally discounted because asks are not realized sales.
    reverb_market = None
    if reverb_median is None and config.REVERB_ACTIVE_FALLBACK_ENABLED:
        reverb_market = client.get_active_product_stats(
            entry, conditions=config.RESALE_COMP_CONDITIONS
        )

    # eBay sold comps (best-effort; silently skipped when blocked).
    ebay_median: Optional[float] = None
    ebay_n = 0
    if ebay_client is not None and config.EBAY_ENABLED:
        query = f"{make} {model}".strip()
        es = ebay_client.get_sold_stats(query, max_results=config.EBAY_SOLD_MAX_RESULTS)
        if es:
            ebay_median = es["median"]
            ebay_n = es["n"]

    est, confidence, agree, notes = _reconcile(
        reverb_median, ebay_median, ev_low, ev_high, base_conf
    )

    reverb_market_n = 0
    reverb_active_estimate: Optional[float] = None
    if est is None and reverb_market:
        reverb_market_n = reverb_market["n"]
        if reverb_market.get("median") is not None:
            reverb_active_estimate = _active_asking_estimate(
                reverb_market, config.REVERB_ACTIVE_FALLBACK_DISCOUNT
            )
        if reverb_market_n >= config.REVERB_ACTIVE_FALLBACK_MIN_N:
            market_est = reverb_active_estimate
            est = market_est
            confidence = "fuzzy"
            age_note = ""
            if reverb_market.get("median_age_days") is not None:
                age_note = f", median age={reverb_market['median_age_days']:.0f}d"
            notes = (
                "exact-product active Reverb asking fallback (not sold comps); "
                f"using age-adjusted liquidation ${market_est:.0f} "
                f"from n={reverb_market_n}{age_note}"
            )
        else:
            notes = (
                "active Reverb asks ignored: fresh sample too small "
                f"(n={reverb_market_n}, need {config.REVERB_ACTIVE_FALLBACK_MIN_N})"
            )

    # When both active-market fallbacks exist, use the lower one. This keeps
    # the estimate conservative without mislabeling either source as a sale.
    ebay_market = None
    ebay_active_estimate: Optional[float] = None
    if (
        reverb_median is None
        and browse_client is not None
        and config.EBAY_ASKING_FALLBACK_ENABLED
    ):
        ebay_market = browse_client.active_price_stats(
            make, model, category_id=ebay_category_id
        )
        if ebay_market and ebay_market.get("median") is not None:
            ebay_median, ebay_n = ebay_market["median"], ebay_market["n"]
            ebay_active_estimate = _active_asking_estimate(
                ebay_market, config.EBAY_ASKING_FALLBACK_DISCOUNT
            )
            if ebay_n >= config.EBAY_ASKING_FALLBACK_MIN_N:
                est = (
                    round(min(est, ebay_active_estimate), 2)
                    if est is not None
                    else round(ebay_active_estimate, 2)
                )
                confidence = "fuzzy"
                prefix = "; " if notes else ""
                notes += f"{prefix}cross-checked against active eBay n={ebay_n}"

    # Two smaller independent samples can jointly establish an active-market
    # valuation even when neither reaches the single-source threshold alone.
    if (
        est is None
        and reverb_active_estimate is not None
        and ebay_active_estimate is not None
        and reverb_market_n >= 2
        and ebay_n >= 2
        and reverb_market_n + ebay_n >= 6
    ):
        est = round(min(reverb_active_estimate, ebay_active_estimate), 2)
        confidence = "fuzzy"
        notes = (
            "combined active-market fallback (not sold comps); using lower "
            f"estimate from Reverb n={reverb_market_n} and eBay n={ebay_n}"
        )

    active_source_agreement = None
    if reverb_active_estimate is not None and ebay_active_estimate is not None:
        active_mean = (reverb_active_estimate + ebay_active_estimate) / 2.0
        if active_mean:
            active_source_agreement = abs(
                reverb_active_estimate - ebay_active_estimate
            ) / active_mean

    # A box/enclosure/parts-only listing isn't the unit the comp prices, so it
    # must never auto-alert: keep it visible but force it to the review channel.
    if est is not None and _not_actual_item(listing):
        if confidence in ("exact", "fuzzy"):
            confidence = "suspect"
        note = "title suggests box/enclosure/parts only — comp likely invalid"
        notes = f"{notes}; {note}" if notes else note

    # eBay price cross-check: active asks for the matched model. Asks skew high,
    # so a Reverb resale far ABOVE eBay asks signals a bad match -> suspect.
    if browse_client is not None and config.EBAY_PRICECHECK_ENABLED:
        ask = browse_client.active_price_stats(
            make, model, category_id=ebay_category_id
        )
        if ask and ask["n"] >= config.EBAY_PRICECHECK_MIN_N:
            ebay_median, ebay_n = ask["median"], ask["n"]
            if est is not None and est > ebay_median * config.EBAY_ASKING_PLAUSIBILITY_RATIO:
                if confidence in ("exact", "fuzzy"):
                    confidence = "suspect"
                note = f"resale ${est:.0f} >> eBay asking ${ebay_median:.0f} (n={ebay_n}) — verify match"
                notes = f"{notes}; {note}" if notes else note

    return Valuation(
        est_resale=est,
        comp_n=reverb_n,
        confidence=confidence,
        match_score=score,
        guide_id=str(guide_id) if guide_id is not None else None,
        guide_title=entry.get("title"),
        reverb_median=round(reverb_median, 2) if reverb_median is not None else None,
        ebay_median=ebay_median,
        ebay_n=ebay_n,
        reverb_market_n=reverb_market_n,
        reverb_active_estimate=reverb_active_estimate,
        ebay_active_estimate=ebay_active_estimate,
        active_source_agreement=active_source_agreement,
        est_value_low=ev_low,
        est_value_high=ev_high,
        sources_agree=agree,
        notes=notes,
        market_inventory={
            source: market
            for source, market in (
                ("reverb", reverb_market),
                ("ebay", ebay_market),
            )
            if market
        },
    )
