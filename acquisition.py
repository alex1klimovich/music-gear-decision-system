"""Search expansion and provenance for inefficient-inventory acquisition lanes."""

from __future__ import annotations

import re
from typing import Iterable, Optional


_COMPOUND_BRANDS = (
    "Line 6",
    "Native Instruments",
    "Teenage Engineering",
    "Universal Audio",
    "Empirical Labs",
    "Sound Devices",
    "Allen Heath",
    "Fractal Audio",
    "Warm Audio",
    "Neural DSP",
    "Positive Grid",
    "IK Multimedia",
)
_NUMBER_WORDS = {
    "one": "1",
    "two": "2",
    "three": "3",
    "four": "4",
    "five": "5",
    "six": "6",
    "seven": "7",
    "eight": "8",
}
_GENERIC_ALIASES = {
    "synth", "synthesizer", "keyboard", "mixer", "recorder", "monitor",
    "interface", "sampler", "controller", "pedal", "amp", "amplifier",
}


def _strip_brand(query: str) -> str:
    for brand in _COMPOUND_BRANDS:
        if query.casefold().startswith(brand.casefold() + " "):
            return query[len(brand):].strip()
    parts = query.split(maxsplit=1)
    return parts[1].strip() if len(parts) == 2 else query


def canonical_brand(query: str) -> str:
    """Return the expected maker portion of a canonical make/model query."""
    canonical = re.sub(r"\s+", " ", str(query or "")).strip()
    for brand in _COMPOUND_BRANDS:
        if canonical.casefold().startswith(brand.casefold() + " "):
            return brand
    return canonical.split(maxsplit=1)[0] if canonical else ""


def alias_identity_conflict(
    listing: dict,
    canonical_query: str,
    retrieval_alias: Optional[str],
) -> bool:
    """Reject alias hits whose structured maker contradicts the target maker.

    Seller-title aliases intentionally omit brands. Structured marketplace
    identity therefore becomes a hard contradiction signal: a Jet Pedals item
    mentioning "HX Stomp" is not a brandless Line 6 mislisting.
    """
    if not retrieval_alias:
        return False
    actual_make = str(listing.get("make") or "").strip()
    expected_make = canonical_brand(canonical_query)
    if not actual_make or not expected_make:
        return False
    ignored = {"unknown", "unbranded", "other", "n/a", "na", "does not apply"}
    if actual_make.casefold() in ignored:
        return False

    normalize = lambda value: re.sub(r"[^a-z0-9]", "", value.casefold())
    actual = normalize(actual_make)
    expected = normalize(expected_make)
    return bool(actual and expected and expected not in actual and actual not in expected)


def _edition_variants(text: str) -> tuple[str, ...]:
    variants = {text}
    replacements = (
        (r"\bMKII\b", "MK2"),
        (r"\bMKIII\b", "MK3"),
        (r"\bMKIV\b", "MK4"),
        (r"\bMark II\b", "MK2"),
        (r"\bMark III\b", "MK3"),
    )
    for pattern, replacement in replacements:
        for value in tuple(variants):
            variants.add(re.sub(pattern, replacement, value, flags=re.I))
    for word, number in _NUMBER_WORDS.items():
        for value in tuple(variants):
            variants.add(re.sub(rf"\b{word}\b", number, value, flags=re.I))
    return tuple(variants)


def _informative(alias: str) -> bool:
    tokens = re.findall(r"[a-z0-9]+", alias.casefold())
    distinctive = [
        token for token in tokens
        if token not in _GENERIC_ALIASES
        and token not in {"audio", "music", "studio", "gear", "equipment"}
        and not token.isdigit()
    ]
    return bool(
        len(alias.strip()) >= 4
        and alias.casefold().strip() not in _GENERIC_ALIASES
        and distinctive
        and (any(char.isdigit() for char in alias) or len(tokens) >= 2)
    )


def generate_search_aliases(
    canonical_query: str,
    *,
    overrides: Iterable[str] = (),
    limit: int = 3,
) -> tuple[str, ...]:
    """Generate conservative seller-title aliases for a canonical model."""
    canonical = re.sub(r"\s+", " ", canonical_query).strip()
    stripped = _strip_brand(canonical)
    candidates: list[str] = [str(value).strip() for value in overrides]
    candidates.extend(_edition_variants(stripped))

    for value in tuple(candidates):
        compact = re.sub(r"\b([A-Za-z]+)\s+(\d+)\b", r"\1\2", value)
        if compact != value:
            candidates.append(compact)
        parts = value.split()
        if len(parts) >= 3 and parts[0] and parts[1].isdigit():
            candidates.append(f"{parts[0][0]}{parts[1]} {' '.join(parts[2:])}")

    result: list[str] = []
    seen = {canonical.casefold()}
    for alias in candidates:
        alias = re.sub(r"\s+", " ", alias).strip(" -")
        key = alias.casefold()
        if not alias or key in seen or not _informative(alias):
            continue
        seen.add(key)
        result.append(alias)
        if len(result) >= max(limit, 0):
            break
    return tuple(result)


def build_alias_targets(
    targets: Iterable[dict],
    *,
    overrides: Optional[dict[str, Iterable[str]]] = None,
    aliases_per_target: int = 3,
) -> list[dict]:
    """Expand exact-model definitions into independently measurable aliases."""
    overrides = overrides or {}
    expanded: list[dict] = []
    for target in targets:
        if target.get("repair_hunter") or target.get("discovery_hunter"):
            continue
        canonical = str(target.get("canonical_query") or target.get("query") or "").strip()
        if not canonical:
            continue
        aliases = generate_search_aliases(
            canonical,
            overrides=overrides.get(canonical, ()),
            limit=aliases_per_target,
        )
        for alias in aliases:
            expanded.append({
                **target,
                "query": canonical,
                "canonical_query": canonical,
                "search_query": alias,
                "retrieval_alias": alias,
                "search_strategy": "alias",
                "scan_lane": "mislisting",
            })
    return expanded


def expected_query_for_target(
    target: dict,
    index: int,
    broad_target_count: int,
) -> Optional[str]:
    if target.get("repair_hunter") or target.get("discovery_hunter"):
        return None
    if index <= broad_target_count and not target.get("canonical_query"):
        return None
    return str(target.get("canonical_query") or target.get("query") or "") or None


def search_strategy_for_target(
    target: dict,
    index: int,
    broad_target_count: int,
) -> str:
    explicit = str(target.get("search_strategy") or "").strip()
    if explicit:
        return explicit
    if target.get("repair_hunter"):
        return "symptom"
    if target.get("discovery_hunter") or index <= broad_target_count:
        return "vague"
    return "exact"


def with_search_provenance(
    listing: dict,
    *,
    target: dict,
    index: int,
    broad_target_count: int,
) -> dict:
    return {
        **listing,
        "_search_query": str(target.get("search_query") or target.get("query") or ""),
        "_search_strategy": search_strategy_for_target(
            target, index, broad_target_count
        ),
        "_canonical_query": expected_query_for_target(
            target, index, broad_target_count
        ),
        "_retrieval_alias": target.get("retrieval_alias"),
    }
