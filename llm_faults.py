"""Gemini Flash fault classifier.

Reads a listing's title + description and returns a structured fault
classification. It does NOT price the repair — costs come from your table in
repair_costs.py (build_estimate). This keeps the money grounded in your
economics while the LLM handles the flexible free-text understanding.

Every call degrades gracefully: on any error the caller falls back to the
deterministic keyword engine. Cache keys include description, model, and prompt
version so classifier changes invalidate stale results.
"""

from __future__ import annotations

import hashlib
import base64
import json
import logging
import time
from dataclasses import dataclass
from typing import Optional
from urllib.parse import urlparse

import httpx

import config
from repair_costs import (
    FAULTS,
    FaultItem,
    RepairEstimate,
    _listing_text,
    build_estimate,
    is_confirmed_working,
    is_untested,
)

log = logging.getLogger(__name__)

# Controlled vocabulary the model must classify into (maps to your cost table).
_FAULT_TYPES = [f.name for f in FAULTS] + ["other"]
_DIFFICULTIES = ["easy", "moderate", "hard", "uneconomic"]
_ENTITY_TYPES = [
    "complete_unit", "complete_pair", "complete_bundle",
    "replacement_component", "accessory", "consumable",
    "empty_box_or_manual", "unknown",
]

_SYSTEM = """You are an expert guitar-pedal and audio-gear repair technician.
Read the listing and identify ACTUAL FAULTS only — problems that need repair.
Do NOT report a fault just because a part is mentioned (e.g. "volume pot works
great" is NOT a scratchy pot). If the item sounds fully working, return no faults.

For each fault, choose the closest `type` from this list (use "other" only if
none fit): {types}.
Rate `difficulty`: easy (clean/replace a part), moderate (board-level but
common parts), hard (digital/display/tape mechanism), uneconomic (obsolete/
unobtanium parts, water damage — likely not worth fixing).
Do not infer a power-rail or capacitor root cause from a generic no-power/boot
symptom. Use `no_power` or `digital_dsp` unless the seller provides concrete
diagnostic evidence. BGA, FPGA, ASIC, CPU, or custom-main-chip failures must use
`bga_main_ic` and be uneconomic.
"No power cord/supply/adapter" only means an external accessory is missing; use
`power_supply`, not `no_power`, unless the seller separately says the device
fails to power on.
Set `untested` true if the seller says untested / as-is / sold for parts without
confirming the actual fault. Set `repairable` false only if a fault is
uneconomic. Keep `summary` to one short line.

Also classify what is actually being sold. The user message may begin with a
TARGET PRODUCT FOR VALUATION. When it does, classify relative to that target:
a separate complete controller, case, board, or accessory that merely mentions
the target is not the target product. A complete broken target sold "for parts"
is still `complete_unit`; a woofer, board, display, case, manual, cable,
ROM/data cartridge, recorder microphone capsule, or other item intended for
that device is not. Use `complete_pair` only when two complete target units are
explicitly included. `complete_probability` is the chance that the item being
sold is physically complete. `target_identity_probability` is the independent
chance that it is the TARGET PRODUCT, rather than another complete product that
mentions or works with it. Give one or two short `entity_reasons`.""".format(
    types=", ".join(_FAULT_TYPES)
)

# Gemini structured-output schema.
_RESPONSE_SCHEMA = {
    "type": "object",
    "properties": {
        "faults": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "type": {"type": "string", "enum": _FAULT_TYPES},
                    "label": {"type": "string"},
                    "difficulty": {"type": "string", "enum": _DIFFICULTIES},
                },
                "required": ["type", "label", "difficulty"],
            },
        },
        "untested": {"type": "boolean"},
        "repairable": {"type": "boolean"},
        "summary": {"type": "string"},
        "entity_type": {"type": "string", "enum": _ENTITY_TYPES},
        "complete_probability": {"type": "number", "minimum": 0, "maximum": 1},
        "target_identity_probability": {
            "type": "number", "minimum": 0, "maximum": 1
        },
        "entity_reasons": {
            "type": "array",
            "items": {"type": "string"},
            "maxItems": 3,
        },
    },
    "required": [
        "faults", "untested", "repairable", "summary", "entity_type",
        "complete_probability", "target_identity_probability", "entity_reasons",
    ],
}


@dataclass
class Classification:
    faults: list[FaultItem]
    untested: bool
    repairable: bool
    summary: str
    entity_type: str = "unknown"
    complete_probability: float = 0.5
    target_identity_probability: float = 0.5
    entity_reasons: tuple[str, ...] = ()


def _desc_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _cache_key(text: str, model: str, prompt_version: str) -> str:
    """Invalidate cached classifications when model or prompt semantics change."""
    return _desc_hash(f"{prompt_version}\0{model}\0{text}")


class GeminiFaultClassifier:
    def __init__(
        self,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        prompt_version: Optional[str] = None,
    ):
        self.api_key = api_key if api_key is not None else config.GEMINI_API_KEY
        self.model = model or config.GEMINI_MODEL
        self.prompt_version = prompt_version or config.GEMINI_PROMPT_VERSION
        # Header auth keeps the secret out of request URLs and HTTP access logs.
        self._client = httpx.Client(
            timeout=config.GEMINI_TIMEOUT_SEC,
            headers={"x-goog-api-key": self.api_key},
        )
        self._image_client = httpx.Client(
            timeout=config.GEMINI_IMAGE_TIMEOUT_SEC,
            follow_redirects=True,
        )
        self._last_request_at = 0.0
        self._cooldown_until = 0.0

    def _wait_for_rate_limit(self) -> None:
        elapsed = time.monotonic() - self._last_request_at
        delay = config.GEMINI_MIN_REQUEST_INTERVAL_SEC - elapsed
        if delay > 0:
            time.sleep(delay)
        self._last_request_at = time.monotonic()

    def _call(
        self,
        text: str,
        image: Optional[tuple[bytes, str]] = None,
    ) -> Optional[Classification]:
        url = f"{config.GEMINI_API_BASE}/models/{self.model}:generateContent"
        parts: list[dict] = [{"text": text}]
        if image is not None:
            data, mime_type = image
            parts.append({
                "inlineData": {
                    "mimeType": mime_type,
                    "data": base64.b64encode(data).decode("ascii"),
                }
            })
        payload = {
            "system_instruction": {"parts": [{"text": _SYSTEM}]},
            "contents": [{"parts": parts}],
            "generationConfig": {
                "responseMimeType": "application/json",
                "responseSchema": _RESPONSE_SCHEMA,
                "temperature": 0.0,
            },
        }
        resp = None
        for attempt in range(1, config.GEMINI_MAX_RETRIES + 1):
            self._wait_for_rate_limit()
            try:
                resp = self._client.post(url, json=payload)
            except httpx.RequestError as exc:
                log.warning("Gemini request error (attempt %d): %s", attempt, exc)
                resp = None
            else:
                if resp.status_code == 200:
                    break
                # 503/429 are transient overload/rate-limit -> back off and retry.
                if resp.status_code in (429, 503) and attempt < config.GEMINI_MAX_RETRIES:
                    log.info("Gemini HTTP %s (attempt %d); retrying", resp.status_code, attempt)
                else:
                    log.warning("Gemini HTTP %s: %s", resp.status_code, resp.text[:200])
                    if resp.status_code == 429:
                        self._cooldown_until = (
                            time.monotonic() + config.GEMINI_QUOTA_COOLDOWN_SEC
                        )
                    return None
            time.sleep(config.GEMINI_RETRY_BACKOFF_SEC * attempt)

        if resp is None or resp.status_code != 200:
            return None
        try:
            data = resp.json()
            raw = data["candidates"][0]["content"]["parts"][0]["text"]
            parsed = json.loads(raw)
        except (KeyError, IndexError, ValueError) as exc:
            log.warning("Gemini parse error: %s", exc)
            return None
        return _to_classification(parsed)

    def classify(self, listing: dict, store_conn=None) -> Optional[Classification]:
        """Classify a listing's faults, using the SQLite cache when available."""
        text = _listing_text(listing)
        if len(text.strip()) < config.GEMINI_MIN_DESC_CHARS:
            return None

        expected_query = str(listing.get("_expected_query") or "").strip()
        if expected_query:
            text = (
                f"TARGET PRODUCT FOR VALUATION: {expected_query}\n"
                "Decide whether the listing is that target, not merely a "
                "separate product compatible with or named after it.\n"
                f"LISTING: {text}"
            )

        image_url = _primary_image_url(listing)
        key = _cache_key(
            f"{text}\0{image_url or ''}", self.model, self.prompt_version
        )
        if store_conn is not None:
            import store
            cached = store.get_fault_cache(store_conn, key)
            if cached is not None:
                return _to_classification(cached)

        if time.monotonic() < self._cooldown_until:
            return None
        result = self._call(text, self._download_image(image_url))
        if result is None:
            return None

        if store_conn is not None:
            import store
            store.put_fault_cache(store_conn, key, _classification_to_dict(result))
        return result

    def close(self) -> None:
        self._client.close()
        self._image_client.close()

    def _download_image(
        self, image_url: Optional[str]
    ) -> Optional[tuple[bytes, str]]:
        if not image_url or not image_url.startswith(("https://", "http://")):
            return None
        hostname = (urlparse(image_url).hostname or "").casefold()
        if not any(
            hostname == suffix or hostname.endswith(f".{suffix}")
            for suffix in config.GEMINI_IMAGE_ALLOWED_HOST_SUFFIXES
        ):
            return None
        try:
            response = self._image_client.get(image_url)
        except httpx.RequestError:
            return None
        final_hostname = (response.url.host or "").casefold()
        if not any(
            final_hostname == suffix or final_hostname.endswith(f".{suffix}")
            for suffix in config.GEMINI_IMAGE_ALLOWED_HOST_SUFFIXES
        ):
            return None
        content_type = response.headers.get("content-type", "").split(";", 1)[0]
        if (
            response.status_code != 200
            or not content_type.startswith("image/")
            or len(response.content) > config.GEMINI_MAX_IMAGE_BYTES
        ):
            return None
        return response.content, content_type


def _primary_image_url(listing: dict) -> Optional[str]:
    direct = listing.get("image_url")
    if direct:
        return str(direct)
    image = listing.get("image")
    if isinstance(image, dict) and image.get("imageUrl"):
        return str(image["imageUrl"])
    for item in listing.get("images") or ():
        if isinstance(item, str):
            return item
        if not isinstance(item, dict):
            continue
        for key in ("image_url", "url", "href"):
            if item.get(key):
                return str(item[key])
        links = item.get("_links") or {}
        for key in ("large_crop", "large", "full", "thumbnail"):
            value = links.get(key) or {}
            if isinstance(value, dict) and value.get("href"):
                return str(value["href"])
    return None


def _to_classification(parsed: dict) -> Classification:
    items: list[FaultItem] = []
    for f in parsed.get("faults", []) or []:
        ftype = f.get("type") or "other"
        diff = f.get("difficulty") or "moderate"
        label = f.get("label") or ftype.replace("_", " ")
        if (
            ftype == "other"
            and any(
                phrase in label.lower()
                for phrase in (
                    "sold as-is", "sold as is", "for parts", "untested",
                    "unknown fault", "no specific fault",
                )
            )
        ):
            continue
        items.append(FaultItem(name=ftype, label=label, difficulty=diff))
    complete_raw = parsed.get("complete_probability", 0.5)
    identity_raw = parsed.get("target_identity_probability", 0.5)
    return Classification(
        faults=items,
        untested=bool(parsed.get("untested", False)),
        repairable=bool(parsed.get("repairable", True)),
        summary=parsed.get("summary", ""),
        entity_type=str(parsed.get("entity_type") or "unknown"),
        complete_probability=max(
            0.0, min(float(0.5 if complete_raw is None else complete_raw), 1.0)
        ),
        target_identity_probability=max(
            0.0,
            min(
                float(0.5 if identity_raw is None else identity_raw),
                1.0,
            ),
        ),
        entity_reasons=tuple(
            str(reason) for reason in (parsed.get("entity_reasons") or ())
            if str(reason).strip()
        ),
    )


def _classification_to_dict(c: Classification) -> dict:
    return {
        "faults": [{"type": f.name, "label": f.label, "difficulty": f.difficulty} for f in c.faults],
        "untested": c.untested,
        "repairable": c.repairable,
        "summary": c.summary,
        "entity_type": c.entity_type,
        "complete_probability": c.complete_probability,
        "target_identity_probability": c.target_identity_probability,
        "entity_reasons": list(c.entity_reasons),
    }


def assess_repair_llm(
    product_type: Optional[str],
    condition: Optional[str],
    listing: dict,
    classifier: Optional[GeminiFaultClassifier],
    store_conn=None,
) -> RepairEstimate:
    """LLM-classified repair estimate with keyword fallback.

    Falls back to the deterministic keyword engine when the classifier is
    unavailable, the description is too thin, or the API errors out.
    """
    from repair_costs import assess_repair  # local import avoids a cycle

    keyword_estimate = assess_repair(product_type, condition, listing)
    if classifier is None or not config.LLM_FAULTS_ENABLED:
        return keyword_estimate

    # Marketplace condition plus an empty deterministic fault set is enough for
    # ordinary working inventory. Sending every healthy listing to Gemini makes
    # a deep scan quota-bound without improving the repair estimate.
    if (
        condition in {"good", "very-good", "excellent", "mint"}
        and not keyword_estimate.faults
        and not keyword_estimate.untested
    ):
        return keyword_estimate

    classification = classifier.classify(listing, store_conn=store_conn)
    if classification is None:
        return keyword_estimate

    text = _listing_text(listing)
    untested = classification.untested or is_untested(text)
    # Never let a cached/model classification erase deterministic catastrophic
    # evidence such as ripped traces or liquid damage.
    faults = list(classification.faults)
    fault_names = {fault.name for fault in faults}
    faults.extend(
        fault for fault in keyword_estimate.faults
        if fault.difficulty == "uneconomic" and fault.name not in fault_names
    )
    return build_estimate(
        product_type, condition, faults, untested,
        source="llm", repairable_override=classification.repairable,
        working_confirmed=(
            not faults
            and not untested
            and is_confirmed_working(text)
        ),
    )


def should_deep_classify_repair(
    *,
    condition: Optional[str],
    asking: float,
    fast_sale_value: float,
    keyword_estimate: RepairEstimate,
    force: bool = False,
) -> bool:
    """Gate expensive fault/image analysis behind cheap economic potential."""
    if force:
        return True
    if condition not in {"non-functioning", "poor", "fair", "good"}:
        return False
    if fast_sale_value <= 0:
        return False
    ratio = asking / fast_sale_value
    if keyword_estimate.untested:
        return ratio <= config.LLM_REPAIR_DEEP_UNTESTED_MAX_RATIO
    if keyword_estimate.faults:
        return ratio <= config.LLM_REPAIR_DEEP_MAX_ASK_TO_FAST_RATIO
    return ratio <= min(config.LLM_REPAIR_DEEP_MAX_ASK_TO_FAST_RATIO, 0.70)
