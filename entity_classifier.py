"""Classify what a marketplace listing is before assigning product value.

This gate answers a different question from product matching: whether the sale
contains the complete product that the matched valuation describes.  A board,
driver, case, or manual can contain every model token and still be worth only a
small fraction of the complete unit.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass
from typing import Any, Optional


COMPLETE_UNIT = "complete_unit"
COMPLETE_PAIR = "complete_pair"
COMPLETE_BUNDLE = "complete_bundle"
REPLACEMENT_COMPONENT = "replacement_component"
ACCESSORY = "accessory"
CONSUMABLE = "consumable"
EMPTY_BOX_OR_MANUAL = "empty_box_or_manual"
UNKNOWN = "unknown"

VALUABLE_ENTITY_TYPES = {COMPLETE_UNIT, COMPLETE_PAIR, COMPLETE_BUNDLE}

_TAG_RE = re.compile(r"<[^>]+>")

_EMPTY_PATTERNS = (
    r"\b(?:empty|original) box only\b",
    r"\bbox\s*(?:and|&|with)?\s*(?:inserts|accessories)\s+only\b",
    r"\b(?:service|user|owner'?s?|instruction) manual(?:s)?(?:\s+only)?\b",
    r"\bmanual\s+(?:and|&)\s+(?:tag|paperwork)\b",
    r"\bservice notes?\b",
    r"\bbrochure\b",
    r"\bcatalog(?:ue)?\b",
    r"\b(?:workstation|synthesizer|keyboard|mixer) guide book\b",
)

_COMPONENT_PATTERNS = (
    r"\b(?:ram memory|memory dimm|ram dimm|dimm memory|ram upgrade)\b",
    r"\b(?:jack|button|switch|fader|encoder|potentiometer|wheel)\b.{0,25}\breplacement parts?\b",
    r"\b(?:synthesizer|keyboard|piano) keys\b",
    r"\b(?:group\s+)?keys?\s+for\b",
    r"\b(?:replacement|original|oem)\s+(?:main |logic |cpu |control |power |headphone |sensor |jack |timecode )?(?:board|pcb|module)\b",
    r"\b(?:main|logic|cpu|control|power supply|headphone|sensor|jack|timecode|daughter)\s+(?:board|pcb|module)\b",
    r"\b(?:dsp|digital signal processor)\s+(?:board|pcb|module)\b",
    r"\bmemory\s+card\s+(?:board|pcb|module)\b",
    r"\b(?:pcb|board|module)\s+(?:only|assembly|replacement|for)\b",
    r"\b(?:replacement|original|oem)\s+(?:woofer|tweeter|driver|lcd|display|screen|keybed|key|keycap|knob|fader|encoder|potentiometer|jack|switch|chassis|panel|faceplate|grille|grill)\b",
    r"\b(?:woofer|tweeter|speaker driver|lcd|display|screen|keybed|keycap|contact strip|ribbon cable|wiring harness|crossover)\s+(?:only|assembly|replacement|for)\b",
    r"\b(?:front|rear|side|bottom|top)\s+(?:panel|plate|chassis)\b",
    r"\b(?:empty )?(?:cabinet|enclosure|housing|body shell)\s+only\b",
    r"\b(?:cabinets?|crossovers?)\s*(?:and|/|&)\s*(?:cabinets?|crossovers?)\b",
    r"\b(?:replacement )?(?:battery cover|rubber feet|rubber foot|rack ears?|end cheeks?|side panels?)\b",
    r"\b(?:pads?|keys?|knobs?|button caps?|switches?|faders?)\s+(?:lot|set|kit)\b",
    r"\b(?:rotary|slider|encoder|control)?\s*knob(?:\.{2,}|\s*(?:only|replacement|part)?\s*$)",
    r"\b(?:genuine|oem|replacement)\b.{0,50}\bknob\b",
    r"\bknob\b.{0,45}\bfor\b",
    r"\b(?:original\s+)?(?:black|white|yellow|red|blue|grey|gray)?\s*(?:keyboard|piano) key\s*$",
    r"\b(?:rubber )?(?:keyboard )?contact strip\b",
    r"\b(?:vfd|lcd|oled)?\s*display module\b",
    r"\b(?:pitch bender|modulation wheel|joystick)\s*(?:assembly|with frame)?\b",
    r"\b(?:power|record|transport|slide) (?:button|switch)\s*(?:part)?\b",
    r"\b(?:speaker )?grilles?\b",
    r"\b(?:speaker )?crossovers?\b",
    r"\b(?:ja-?\d+\s+)?(?:woofer|tweeter)(?:\s+speaker)?\b",
    r"\b(?:microphone|mic) capsule\b",
    r"\b(?:output|power|mains) transformer\b",
    r"\b(?:cabinet|enclosure) empty\b",
    r"\bguts of (?:a|an)\b",
    r"\bparts? pulled from\b",
)

_ACCESSORY_PATTERNS = (
    r"\b(?:flight|road|carry|gig|soft|hard) case\s+(?:only|for)\b",
    r"\bcase for\b",
    r"\b(?:dust|amp|amplifier) cover\b",
    r"\b(?:guitar|bass)?\s*amplifier\b.{0,20}\bcover\b",
    r"\b(?:desktop|keyboard|monitor|tier) stand\s+for\b",
    r"\bdeck\s?saver\b",
    r"\bpower supply\s+for\b",
    r"\b(?:ac |dc )?adapter\s+for\b",
    r"\b(?:cable|bracket|mount|rack shelf)\s+for\b",
    r"\b(?:factory|replacement)\s+(?:usb|midi|audio|power|data|charging)\s+cable\b",
    r"\b(?:original\s+)?oem\s+(?:usb|midi|audio|power|data|charging)\s+cable\b",
    r"\bfoot\s*switch\s+for\b",
    r"\bexpansion (?:board|card|kit)\b",
    r"\b(?:three|two|3|2)[- ]tier rack kit\b",
    r"\b(?:case|rack) ears?\b",
    r"\b(?:rom|eprom|firmware|sound) (?:chip|chips|card|cartridge|upgrade)\b",
    r"\b(?:voice\s+)?data\s+rom\b",
    r"\b(?:synthesizer\s+)?(?:rom|ram|sound|voice|patch|data)?\s*cartridge\b",
    r"\b(?:data|memory|voice|sound)\s+cards?\s+(?:bundle|set|lot)\b",
    r"\b(?:xy|stereo|mid.side|shotgun)?\s*mic(?:rophone)?\s+for\s+"
    r"(?:zoom\s+)?(?:handy\s+)?recorders?\b",
)

_CONSUMABLE_PATTERNS = (
    r"\b(?:memory|sd|compactflash) card\s+(?:only|for)\b",
    r"\bdata (?:cassette|tape)\b",
    r"\bblank (?:tape|media)\b",
)

_INCOMPLETE_DESCRIPTION_PATTERNS = (
    r"\b(?:empty|bare)\s+(?:amp(?:lifier)?\s+)?(?:cabinet|enclosure|housing|chassis)\b",
    r"\b(?:cabinet|enclosure|housing|chassis)\s+only\b",
    r"\b(?:no|without)\s+(?:the\s+)?(?:amp(?:lifier)?\s+)?chassis\b",
    r"\b(?:no|without)\s+(?:the\s+)?(?:speaker|driver|amplifier|amp|electronics|internals|guts)\b",
)

_SHELL_NOUN_RE = re.compile(
    r"\b(?:cab(?:inet)?|enclosure|housing|body shell)\b", re.IGNORECASE
)

_PAIR_PATTERN = re.compile(
    r"\b(?:pair|matched pair|set of (?:two|2)|two units|2x)\b", re.IGNORECASE
)
_EXPECTED_QUANTITY_BY_QUERY = {
    "yamaha ns-10m": 2,
}
_BUNDLE_PATTERN = re.compile(r"\b(?:bundle|lot of|package with)\b", re.IGNORECASE)
_COMPLETE_NOUNS = re.compile(
    r"\b(?:synth(?:esizer)?|keyboard|sampler|drum machine|groovebox|audio interface|"
    r"mixer|recorder|studio monitor|speaker|amplifier|amp head|combo amp|pedal|"
    r"effects processor|controller|turntable|deck|compressor|preamp|equalizer|"
    r"channel strip|workstation|module|rack unit)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class EntityAssessment:
    entity_type: str
    complete_probability: float
    source: str
    reasons: tuple[str, ...] = ()
    expected_quantity: int = 1
    observed_quantity: Optional[int] = None

    @property
    def quantity_compatible(self) -> bool:
        return (
            self.expected_quantity <= 1
            or self.observed_quantity == self.expected_quantity
        )

    @property
    def valuation_allowed(self) -> bool:
        return (
            self.entity_type in VALUABLE_ENTITY_TYPES
            and self.complete_probability >= 0.70
            and self.quantity_compatible
        )

    @property
    def requires_verification(self) -> bool:
        return (
            self.entity_type in VALUABLE_ENTITY_TYPES
            and self.complete_probability >= 0.70
            and (
                self.complete_probability < 0.90
                or not self.quantity_compatible
            )
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "entity_type": self.entity_type,
            "complete_probability": self.complete_probability,
            "source": self.source,
            "reasons": list(self.reasons),
            "expected_quantity": self.expected_quantity,
            "observed_quantity": self.observed_quantity,
            "quantity_compatible": self.quantity_compatible,
            "valuation_allowed": self.valuation_allowed,
            "requires_verification": self.requires_verification,
        }


def _clean(value: Any) -> str:
    return re.sub(r"\s+", " ", html.unescape(_TAG_RE.sub(" ", str(value or "")))).strip()


def _matches(patterns: tuple[str, ...], text: str) -> Optional[str]:
    for pattern in patterns:
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            return match.group(0)
    return None


def _query_tokens(query: str) -> set[str]:
    ignored = {"the", "and", "audio", "pro", "mk", "model"}
    aliases = {"ii": "2", "iii": "3", "iv": "4", "mkii": "mk2", "mkiii": "mk3"}
    return {
        aliases.get(token, token)
        for token in re.findall(r"[a-z0-9]+", query.casefold())
        if len(token) > 1 and token not in ignored
    }


def deterministic_entity_assessment(
    listing: dict,
    expected_query: Optional[str] = None,
) -> EntityAssessment:
    """Cheap, conservative entity classification with no external calls."""
    title = _clean(listing.get("title"))
    description = _clean(listing.get("description"))
    model = _clean(listing.get("model"))
    title_l = title.casefold()
    text = f"{title} {description}".strip()

    normalized_query = (expected_query or "").casefold().strip()
    expected_pair = bool(
        expected_query and (
            _PAIR_PATTERN.search(expected_query)
            or any(
                quantity == 2 and model_name in normalized_query
                for model_name, quantity in _EXPECTED_QUANTITY_BY_QUERY.items()
            )
        )
    )
    observed_pair = bool(_PAIR_PATTERN.search(title))
    expected_quantity = 2 if expected_pair else 1
    observed_quantity = 2 if observed_pair else None

    empty_match = _matches(_EMPTY_PATTERNS, title_l)
    if empty_match:
        return EntityAssessment(
            EMPTY_BOX_OR_MANUAL, 0.01, "deterministic",
            (f"title identifies documentation/packaging: {empty_match}",),
            expected_quantity, observed_quantity,
        )
    consumable_match = _matches(_CONSUMABLE_PATTERNS, title_l)
    if consumable_match:
        return EntityAssessment(
            CONSUMABLE, 0.02, "deterministic",
            (f"title identifies consumable/media: {consumable_match}",),
            expected_quantity, observed_quantity,
        )
    component_match = _matches(_COMPONENT_PATTERNS, title_l)
    if component_match is None:
        display_match = re.search(
            r"\b(?:oled|lcd|vfd)\s+(?:display|screen)\b", title_l, re.I
        )
        bundled_feature = re.search(
            r"\b(?:with|includes?|featuring)\b.{0,30}"
            r"\b(?:oled|lcd|vfd)\s+(?:display|screen)\b",
            title_l,
            re.I,
        )
        if display_match and not bundled_feature and not _COMPLETE_NOUNS.search(title):
            component_match = display_match.group(0)
    if component_match:
        return EntityAssessment(
            REPLACEMENT_COMPONENT, 0.02, "deterministic",
            (f"title identifies a component: {component_match}",),
            expected_quantity, observed_quantity,
        )
    accessory_match = _matches(_ACCESSORY_PATTERNS, title_l)
    if accessory_match:
        return EntityAssessment(
            ACCESSORY, 0.03, "deterministic",
            (f"title identifies an accessory: {accessory_match}",),
            expected_quantity, observed_quantity,
        )

    # Marketplace titles are often generic while the structured model or
    # description admits that the sale is only a shell. Do this after the
    # normal title rules so legitimate targets such as a speaker cabinet are
    # allowed when the target itself names that entity.
    shell_text = f"{title} {model}".strip()
    shell_match = _SHELL_NOUN_RE.search(shell_text)
    target_is_shell = bool(_SHELL_NOUN_RE.search(normalized_query))
    incomplete_match = _matches(_INCOMPLETE_DESCRIPTION_PATTERNS, description)
    if (shell_match and not target_is_shell) or incomplete_match:
        reason = (
            f"listing identifies only a shell: {shell_match.group(0)}"
            if shell_match and not target_is_shell
            else f"description excludes required internals: {incomplete_match}"
        )
        return EntityAssessment(
            REPLACEMENT_COMPONENT, 0.02, "deterministic", (reason,),
            expected_quantity, observed_quantity,
        )

    # "For parts" describes condition. It is not evidence that the listing is
    # a loose component when the title otherwise names the complete product.
    for_parts = bool(re.search(r"\b(?:for parts|parts or repair|not working)\b", text, re.I))
    query_tokens = _query_tokens(expected_query or "")
    title_tokens = _query_tokens(title_l)
    retrieval_alias = _clean(listing.get("_retrieval_alias"))
    alias_tokens = _query_tokens(retrieval_alias)
    alias_named = bool(
        alias_tokens
        and (
            alias_tokens.issubset(title_tokens)
            or re.sub(r"[^a-z0-9]", "", retrieval_alias.casefold())
            in re.sub(r"[^a-z0-9]", "", title_l)
        )
    )
    compact_query = "".join(
        token for token in _query_tokens(expected_query or "")
        if token not in {"pair", "set", "two", "2x"}
    )
    compact_title = "".join(sorted(title_tokens))
    target_named = bool(
        query_tokens
        and (
            query_tokens.issubset(title_tokens)
            or (compact_query and compact_query in re.sub(r"[^a-z0-9]", "", title_l))
            or (compact_query and compact_query in compact_title)
        )
    )

    if expected_pair and not observed_pair:
        return EntityAssessment(
            COMPLETE_UNIT, 0.74, "deterministic",
            ("target is pair-valued but listing quantity is not explicit",),
            expected_quantity, observed_quantity,
        )
    if observed_pair:
        return EntityAssessment(
            COMPLETE_PAIR, 0.96 if target_named else 0.88, "deterministic",
            ("title explicitly identifies a pair",),
            expected_quantity, observed_quantity,
        )
    if _BUNDLE_PATTERN.search(title):
        return EntityAssessment(
            COMPLETE_BUNDLE, 0.91 if target_named else 0.82, "deterministic",
            ("title identifies a bundle; contents still affect valuation",),
            expected_quantity, observed_quantity,
        )
    if target_named:
        reason = "exact target identity present in title"
        if for_parts:
            reason += "; for-parts wording treated as condition"
        return EntityAssessment(
            COMPLETE_UNIT, 0.97, "deterministic", (reason,),
            expected_quantity, observed_quantity,
        )
    if alias_named:
        return EntityAssessment(
            COMPLETE_UNIT, 0.82, "deterministic",
            (f"generated search alias present in title: {retrieval_alias}",),
            expected_quantity, observed_quantity,
        )
    if _COMPLETE_NOUNS.search(title):
        return EntityAssessment(
            COMPLETE_UNIT, 0.84, "deterministic",
            ("title names a complete equipment class but identity is not exact",),
            expected_quantity, observed_quantity,
        )
    return EntityAssessment(
        UNKNOWN, 0.55, "deterministic",
        ("title does not establish complete-product identity",),
        expected_quantity, observed_quantity,
    )


def assess_entity(
    listing: dict,
    expected_query: Optional[str] = None,
    classifier: Any = None,
    store_conn: Any = None,
) -> EntityAssessment:
    """Classify entity, consulting Gemini only for the ambiguous middle band."""
    deterministic = deterministic_entity_assessment(listing, expected_query)
    if not 0.70 <= deterministic.complete_probability < 0.90 or classifier is None:
        return deterministic
    classification = classifier.classify(listing, store_conn=store_conn)
    if classification is None:
        return deterministic
    entity_type = str(getattr(classification, "entity_type", UNKNOWN) or UNKNOWN)
    completeness_raw = getattr(classification, "complete_probability", 0.5)
    completeness = float(
        0.5 if completeness_raw is None else completeness_raw
    )
    identity_raw = getattr(
        classification, "target_identity_probability", completeness
    )
    identity = float(completeness if identity_raw is None else identity_raw)
    probability = min(completeness, identity)
    if entity_type not in {
        COMPLETE_UNIT, COMPLETE_PAIR, COMPLETE_BUNDLE, REPLACEMENT_COMPONENT,
        ACCESSORY, CONSUMABLE, EMPTY_BOX_OR_MANUAL, UNKNOWN,
    }:
        return deterministic
    reasons = tuple(getattr(classification, "entity_reasons", ()) or ())
    if identity < 0.70 and entity_type in VALUABLE_ENTITY_TYPES:
        entity_type = UNKNOWN
        reasons = reasons + (
            "classifier did not establish identity as the valuation target",
        )
    observed_quantity = deterministic.observed_quantity
    if entity_type == COMPLETE_PAIR:
        observed_quantity = 2
    elif entity_type == COMPLETE_UNIT and deterministic.expected_quantity > 1:
        observed_quantity = 1
    return EntityAssessment(
        entity_type=entity_type,
        complete_probability=round(max(0.0, min(probability, 1.0)), 3),
        source="gemini",
        reasons=reasons or deterministic.reasons,
        expected_quantity=deterministic.expected_quantity,
        observed_quantity=observed_quantity,
    )
