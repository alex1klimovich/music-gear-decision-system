"""Normalize user-supplied marketplace alerts without scraping their source."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from urllib.parse import urlparse


_SOURCE_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,30}$")
_VALID_CONDITIONS = {
    "non-functioning",
    "poor",
    "fair",
    "good",
    "very-good",
    "excellent",
    "mint",
}


def load_manual_listings(path: str | Path, targets: list[dict]) -> list[dict]:
    """Load fresh listing facts exported from native alerts or entered by hand.

    No marketplace URL is fetched. Each input must identify an existing target
    so the strict product gate and target-specific repair reserve still apply.
    """
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    records = raw.get("listings", raw) if isinstance(raw, dict) else raw
    if not isinstance(records, list):
        raise ValueError("manual intake must be a JSON list or {'listings': [...]}")
    target_map = {target["query"].casefold(): target for target in targets}
    return [_normalize(record, target_map) for record in records]


def _normalize(record: dict, target_map: dict[str, dict]) -> dict:
    if not isinstance(record, dict):
        raise ValueError("each manual listing must be a JSON object")
    target_name = str(record.get("target") or "").strip()
    target = target_map.get(target_name.casefold())
    if target is None:
        raise ValueError(f"unknown configured target: {target_name!r}")

    marketplace = str(record.get("marketplace") or "manual").strip().casefold()
    if not _SOURCE_RE.fullmatch(marketplace):
        raise ValueError(f"invalid marketplace slug: {marketplace!r}")
    title = str(record.get("title") or "").strip()
    description = str(record.get("description") or "").strip()
    url = str(record.get("url") or "").strip()
    if not title or not url:
        raise ValueError("manual listing needs title and url")
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError(f"manual listing URL must be http(s): {url!r}")
    try:
        price = float(record["price"])
        shipping = float(record.get("shipping") or 0.0)
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("manual listing needs numeric price and shipping") from exc
    if price <= 0 or shipping < 0:
        raise ValueError("manual price must be positive and shipping nonnegative")
    condition = str(record.get("condition") or "").strip().casefold().replace("_", "-")
    if condition not in _VALID_CONDITIONS:
        raise ValueError(
            "manual condition must be one of: " + ", ".join(sorted(_VALID_CONDITIONS))
        )

    identity = f"manual:{marketplace}\0{url}".encode("utf-8")
    listing_id = int(hashlib.sha256(identity).hexdigest()[:15], 16)
    return {
        "id": listing_id,
        "title": title,
        "description": description,
        "condition": condition,
        "price": round(price, 2),
        "shipping": {
            "user_region_rate": {"rate": {"amount": round(shipping, 2)}}
        },
        "web_url": url,
        "source": f"manual:{marketplace}",
        "seller_country": str(record.get("seller_country") or "US").upper(),
        "product_type": target["product_type"],
        "categories": [
            {"full_name": target["product_type"].replace("-", " ").title()}
        ],
        "_expected_query": target["query"],
        "listing_active": True,
    }
