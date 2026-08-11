"""Thin Reverb API client for live listings and exact-product market data.

Handles auth headers, self-imposed rate limiting, and retries with exponential
backoff. Reverb retired its public Price Guide search and transaction endpoints
in July 2026. Comparison Shopping Pages still provide canonical product links
and current same-product inventory, which callers treat as scored asking
evidence rather than sold comps.
"""

from __future__ import annotations

import logging
import math
import statistics
import time
from datetime import datetime, timezone
from typing import Any, Iterable, Optional
from urllib.parse import parse_qs, urlparse

import httpx

import config

log = logging.getLogger(__name__)


class ReverbClient:
    def __init__(self, token: Optional[str] = None):
        self.token = token if token is not None else config.REVERB_TOKEN
        if not self.token:
            log.warning("No REVERB_TOKEN set; API calls will likely 401.")
        self._client = httpx.Client(
            base_url=config.REVERB_API_BASE,
            headers={
                "Authorization": f"Bearer {self.token}",
                "Accept": "application/hal+json",
                "Accept-Version": "3.0",
                "Content-Type": "application/hal+json",
            },
            timeout=30.0,
        )
        self._last_request_at = 0.0
        self.price_guide_available: Optional[bool] = (
            None if config.REVERB_SOLD_API_ENABLED else False
        )
        self._guide_search_cache: dict[tuple[str, int], list[dict]] = {}
        self._comparison_page_cache: dict[str, Optional[dict]] = {}
        self._listing_cache: dict[str, Optional[dict]] = {}
        self._active_market_cache: dict[tuple[str, tuple[str, ...]], Optional[dict]] = {}
        self._transactions_cache: dict[tuple[str, int], list[dict]] = {}
        self._sold_stats_cache: dict[tuple[str, tuple[str, ...], int], Optional[dict]] = {}

    # -- low-level ----------------------------------------------------------

    def _throttle(self) -> None:
        elapsed = time.monotonic() - self._last_request_at
        wait = config.MIN_REQUEST_INTERVAL_SEC - elapsed
        if wait > 0:
            time.sleep(wait)

    def _get(self, path: str, params: Optional[dict] = None) -> Optional[dict]:
        """GET with throttle + retry/backoff. Returns parsed JSON or None."""
        for attempt in range(1, config.MAX_RETRIES + 1):
            self._throttle()
            try:
                resp = self._client.get(path, params=params)
                self._last_request_at = time.monotonic()
            except httpx.RequestError as exc:
                log.warning("Request error on %s (attempt %d): %s", path, attempt, exc)
                self._backoff(attempt)
                continue

            if resp.status_code == 200:
                if path.startswith("/priceguide"):
                    self.price_guide_available = True
                try:
                    return resp.json()
                except ValueError:
                    log.error("Non-JSON 200 from %s", path)
                    return None

            if resp.status_code == 429 or resp.status_code >= 500:
                retry_after = resp.headers.get("Retry-After")
                log.warning(
                    "HTTP %s on %s (attempt %d); retry_after=%s",
                    resp.status_code, path, attempt, retry_after,
                )
                self._backoff(attempt, retry_after)
                continue

            # 4xx other than 429: not retryable.
            if path.startswith("/priceguide") and resp.status_code == 403:
                self.price_guide_available = False
            log.error("HTTP %s on %s: %s", resp.status_code, path, resp.text[:300])
            return None

        log.error("Giving up on %s after %d attempts", path, config.MAX_RETRIES)
        return None

    @staticmethod
    def _backoff(attempt: int, retry_after: Optional[str] = None) -> None:
        if retry_after:
            try:
                time.sleep(float(retry_after))
                return
            except (TypeError, ValueError):
                pass
        time.sleep(config.RETRY_BACKOFF_BASE_SEC ** attempt)

    # -- A. live listings ---------------------------------------------------

    def search_listings(
        self,
        query: str,
        product_type: Optional[str] = None,
        condition: Optional[str] = None,
        price_max: Optional[float] = None,
        page: int = 1,
        per_page: int = 50,
        sort: str = "published_at|desc",
    ) -> list[dict]:
        """Search live listings in the requested order."""
        params: dict[str, Any] = {
            "query": query,
            "sort": sort,
            "per_page": per_page,
            "page": page,
        }
        if product_type:
            params["product_type"] = product_type
        if condition:
            params["condition"] = condition
        if price_max is not None:
            params["price_max"] = price_max

        data = self._get("/listings", params)
        if not data:
            return []
        # HAL: listings live under _embedded.listings (fallback to "listings").
        embedded = data.get("_embedded") or {}
        return embedded.get("listings") or data.get("listings") or []

    def get_listing(self, listing_id: str | int) -> Optional[dict]:
        """Fetch the full listing record omitted by compact search results."""
        key = str(listing_id)
        if key not in self._listing_cache:
            self._listing_cache[key] = self._get(f"/listings/{key}")
        return self._listing_cache[key]

    # -- B. price guide search ---------------------------------------------

    def search_price_guide_entries(self, query: str, page: int = 1) -> list[dict]:
        """Return current Reverb product entries matching the query text.

        Reverb's old ``/priceguide`` search was removed in July 2026. The
        public Comparison Shopping Page API is still available and returns the
        exact product slug, Price Guide ID, category, and canonical-product
        listing link. Normalize it to the old guide-entry shape so valuation's
        matching safeguards continue to apply.
        """
        key = (query.strip().lower(), page)
        if key in self._guide_search_cache:
            return self._guide_search_cache[key]
        data = self._get(
            "/comparison_shopping_pages",
            {"query": query, "page": page, "per_page": 20},
        )
        if not data:
            return []
        raw = data.get("comparison_shopping_pages") or []
        result = [_normalize_comparison_page(item) for item in raw]
        self._guide_search_cache[key] = result
        return result

    def get_comparison_page(self, csp_id: str | int) -> Optional[dict]:
        key = str(csp_id)
        if key not in self._comparison_page_cache:
            self._comparison_page_cache[key] = self._get(
                f"/comparison_shopping_pages/{key}"
            )
        return self._comparison_page_cache[key]

    def get_comparison_entry(self, csp_id: str | int) -> Optional[dict]:
        page = self.get_comparison_page(csp_id)
        return _normalize_comparison_page(page) if page else None

    def get_active_product_stats(
        self,
        entry: dict,
        conditions: Optional[Iterable[str]] = None,
    ) -> Optional[dict]:
        """Conservative stats for exact-product live Reverb asks.

        These are not sold comps. Pair/single consistency is enforced because Reverb's own
        canonical assignments occasionally contain a mismatched listing.
        """
        canonical_ids = tuple(
            _canonical_product_ids(entry)[: config.REVERB_MAX_CANONICAL_IDS]
        )
        conds = tuple(sorted(c.replace("-", " ").lower() for c in (conditions or ())))
        cache_key = ("|".join(canonical_ids), conds)
        if not canonical_ids or cache_key in self._active_market_cache:
            return self._active_market_cache.get(cache_key)

        expected_pair = _is_pair_title(entry.get("title") or "")
        prices: list[float] = []
        ages: list[float] = []
        inventory: list[dict] = []
        complete = True
        for canonical_id in canonical_ids:
            for page in range(1, config.MARKET_SNAPSHOT_MAX_PAGES + 1):
                data = self._get(
                    "/listings/all",
                    {
                        "cp_ids[]": canonical_id,
                        "per_page": 50,
                        "page": page,
                        "sort": "price|asc",
                    },
                )
                if not data:
                    complete = False
                    break
                listings = data.get("listings") or (data.get("_embedded") or {}).get("listings") or []
                for listing in listings:
                    # Canonical assignments are not clean enough to establish
                    # sale-unit identity on their own. Keep loose boards,
                    # displays, accessories, and pair/single mismatches out of
                    # both the valuation sample and liquidity inventory.
                    from entity_classifier import deterministic_entity_assessment
                    entity = deterministic_entity_assessment(
                        listing, str(entry.get("title") or "")
                    )
                    if not entity.valuation_allowed:
                        continue
                    state = listing.get("state") or {}
                    state_slug = state.get("slug") if isinstance(state, dict) else state
                    if state_slug and str(state_slug).lower() != "live":
                        continue
                    if conds and not _condition_matches(listing, set(conds)):
                        continue
                    if not _is_us_market_listing(listing):
                        continue
                    if _is_pair_title(listing.get("title") or "") != expected_pair:
                        continue
                    age_days = _listing_age_days(
                        listing.get("published_at") or listing.get("created_at")
                    )
                    price = _extract_price(listing)
                    listing_id = listing.get("id")
                    if price is not None and price > 0 and listing_id is not None:
                        # Track all live matching inventory. Age only gates valuation;
                        # otherwise crossing 90 days would look like a false sale.
                        inventory.append({"id": str(listing_id), "price": price})
                    if (
                        age_days is not None
                        and age_days > config.ACTIVE_ASK_MAX_AGE_DAYS
                    ):
                        continue
                    if price is not None and price > 0:
                        prices.append(price)
                        if age_days is not None:
                            ages.append(age_days)
                if len(listings) < 50:
                    break
                if page == config.MARKET_SNAPSHOT_MAX_PAGES:
                    complete = False

        if not prices and not inventory:
            self._active_market_cache[cache_key] = None
            return None
        result = {
            "n": len(prices),
            "inventory": inventory,
            "complete": complete,
        }
        if prices:
            prices.sort()
            p25_index = max(0, math.ceil(len(prices) * 0.25) - 1)
            p75_index = min(len(prices) - 1, max(0, math.ceil(len(prices) * 0.75) - 1))
            median_price = statistics.median(prices)
            p25 = prices[p25_index]
            p75 = prices[p75_index]
            result.update({
                "median": median_price,
                "p25": p25,
                "p75": p75,
                "dispersion_ratio": round((p75 - p25) / median_price, 4)
                if median_price else None,
                "low": prices[0],
                "high": prices[-1],
            })
        if ages:
            result["median_age_days"] = round(statistics.median(ages), 1)
        self._active_market_cache[cache_key] = result
        return result

    # -- C. price guide transactions (sold comps) ---------------------------

    def get_transactions(self, guide_id: str | int, page: int = 1) -> list[dict]:
        """Return raw sold-transaction records for a guide entry."""
        if self.price_guide_available is False:
            return []
        key = (str(guide_id), page)
        if key in self._transactions_cache:
            return self._transactions_cache[key]
        data = self._get(f"/priceguide/{guide_id}/transactions", {"page": page})
        if not data:
            return []
        embedded = data.get("_embedded") or {}
        result = (
            embedded.get("transactions")
            or data.get("transactions")
            or []
        )
        self._transactions_cache[key] = result
        return result

    def get_sold_stats(
        self,
        guide_id: str | int,
        conditions: Optional[Iterable[str]] = None,
        max_pages: int = 2,
    ) -> Optional[dict]:
        """Aggregate sold transactions into {median, n, low, high}.

        Filters to the given `conditions` (a set/list of slugs) when provided,
        matching each transaction's condition loosely. Returns None when no
        usable prices are found.
        """
        cond_set = {c.replace("-", " ").lower() for c in conditions} if conditions else None
        cache_key = (str(guide_id), tuple(sorted(cond_set or ())), max_pages)
        if cache_key in self._sold_stats_cache:
            return self._sold_stats_cache[cache_key]
        prices: list[float] = []
        for page in range(1, max_pages + 1):
            txns = self.get_transactions(guide_id, page=page)
            if not txns:
                break
            for t in txns:
                if cond_set is not None and not _condition_matches(t, cond_set):
                    continue
                price = _extract_price(t)
                if price is not None:
                    prices.append(price)

        if not prices:
            self._sold_stats_cache[cache_key] = None
            return None
        result = {
            "median": statistics.median(prices),
            "n": len(prices),
            "low": min(prices),
            "high": max(prices),
        }
        self._sold_stats_cache[cache_key] = result
        return result

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "ReverbClient":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


# -- helpers (field names per spec; verify against live data) ---------------

def _extract_price(record: dict) -> Optional[float]:
    """Pull a float price from a listing/transaction record across shapes.

    Reverb amounts appear as either {amount, amount_cents, currency} objects,
    bare strings, or *_cents integers. Be liberal.
    """
    # Common nested money object keys. `price_final` is the actual SOLD price on
    # price-guide transactions (prefer it over `price_ask`, which we ignore).
    for key in ("price_final", "price", "buyer_price", "amount_product", "total", "amount"):
        val = record.get(key)
        if isinstance(val, dict):
            if "amount" in val:
                try:
                    return float(val["amount"])
                except (TypeError, ValueError):
                    pass
            if "amount_cents" in val:
                try:
                    return float(val["amount_cents"]) / 100.0
                except (TypeError, ValueError):
                    pass
        elif isinstance(val, (int, float)):
            return float(val)
        elif isinstance(val, str):
            cleaned = val.replace("$", "").replace(",", "").strip()
            try:
                return float(cleaned)
            except ValueError:
                pass

    # *_cents integer fields.
    for key in ("price_cents", "amount_cents"):
        val = record.get(key)
        if isinstance(val, (int, float)):
            return float(val) / 100.0
    return None


def _condition_matches(record: dict, targets: set[str]) -> bool:
    """True if a record's condition is in `targets` (normalized slugs/names)."""
    cond = record.get("condition")
    candidates: list[str] = []
    if isinstance(cond, dict):
        candidates += [str(cond.get("slug", "")), str(cond.get("display_name", ""))]
    elif isinstance(cond, str):
        candidates.append(cond)
    for c in candidates:
        if c and c.replace("-", " ").lower() in targets:
            return True
    return False


def _listing_age_days(value: Any, now: Optional[datetime] = None) -> Optional[float]:
    """Return age in days for an ISO timestamp, or None when unavailable."""
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    current = now or datetime.now(timezone.utc)
    return max(0.0, (current - parsed.astimezone(timezone.utc)).total_seconds() / 86400)


def _normalize_comparison_page(page: dict) -> dict:
    """Map a Comparison Shopping Page to the legacy guide-entry contract."""
    brand = page.get("brand") or {}
    make = brand.get("name", "") if isinstance(brand, dict) else str(brand)
    title = str(page.get("title") or "")
    model = title
    if make and title.lower().startswith(make.lower()):
        model = title[len(make):].strip()
    return {
        **page,
        "id": page.get("price_guide_id"),
        "csp_id": page.get("id"),
        "make": make,
        "model": model,
        "product_type": page.get("root_category_slug"),
    }


def _canonical_product_ids(entry: dict) -> list[str]:
    href = (((entry.get("_links") or {}).get("listings") or {}).get("href") or "")
    if not href:
        return []
    query = parse_qs(urlparse(href).query)
    return [str(value) for value in query.get("cp_ids[]", []) if value]


def _is_pair_title(title: str) -> bool:
    text = title.lower()
    return any(
        token in text
        for token in (
            "(pair)", " pair", "matched pair", "2x ", "set of 2",
            "coppia", "coppie", "paar", "paire", "pareja",
        )
    )


def _is_us_market_listing(listing: dict) -> bool:
    """Best-effort domestic filter for compact /listings/all records."""
    shipping = listing.get("shipping") or {}
    initial = shipping.get("initial_offer_rate") or {}
    region = str(initial.get("region_code") or "").upper()
    original = (initial.get("rate") or {}).get("original") or {}
    currency = str(original.get("currency") or "").upper()
    if region and not region.startswith("US"):
        return False
    if currency and currency != "USD":
        return False
    return True
