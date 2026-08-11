"""eBay Browse API as a live deal SOURCE.

Pulls active eBay listings (broken/used gear) and normalizes them into the same
shape the pipeline uses for Reverb listings, so they flow through the identical
valuation -> repair -> margin -> alert path. Each eBay item is valued against
canonical Reverb product data and conservative active-market fallbacks.

Auth: an OAuth user/app access token in EBAY_TOKEN. Access tokens expire (~2h);
if EBAY_CLIENT_ID/SECRET/REFRESH_TOKEN are set, the token is auto-refreshed.
"""

from __future__ import annotations

import base64
import html
import logging
import math
import re
import statistics
import time
from datetime import datetime, timezone
from typing import Optional

import httpx

import config
from valuation import matches_exact_target

log = logging.getLogger(__name__)

_TAG_RE = re.compile(r"<[^>]+>")
_PAIR_WORDS = {"pair", "two", "2x", "set"}
_GENERATION_RE = re.compile(r"\b(?:mk|mark|gen)\s*-?\s*(\d+)\b", re.IGNORECASE)


class EbayAuthError(RuntimeError):
    """Raised when the eBay token is invalid/expired and can't be refreshed."""


# eBay conditionId -> our condition slug (drives repair baseline).
_CONDITION_SLUG = {
    "1000": "mint", "1500": "mint", "1750": "excellent",
    "2000": "excellent", "2500": "excellent", "2750": "excellent",
    "3000": "good", "4000": "good", "5000": "fair", "6000": "poor",
    "7000": "non-functioning",
}

# product_type -> a category full_name so valuation's category gate still works
# (keeps an eBay pedal from matching a Reverb mixer/preamp guide entry).
_FAMILY_FULL_NAME = {
    "effects-and-pedals": "Effects and Pedals",
    "keyboards-and-synths": "Keyboards and Synths",
    "amps": "Amps",
    "pro-audio": "Pro Audio",
    "dj-and-lighting": "DJ and Lighting Gear",
}


class EbayBrowseClient:
    def __init__(self, token: Optional[str] = None):
        self._client = httpx.Client(timeout=config.EBAY_BROWSE_TIMEOUT_SEC)
        self._token = token if token is not None else config.EBAY_TOKEN
        # Pasted tokens have no local expiry metadata and are refreshed on 401.
        # Tokens minted here get proactive five-minute renewal headroom.
        self._token_expires_at = 0.0
        self._price_cache: dict[tuple[str, str], Optional[dict]] = {}
        self._item_cache: dict[str, Optional[dict]] = {}

    # -- auth ---------------------------------------------------------------

    def _refresh_token(self) -> bool:
        """Mint an application token, or refresh a user token when configured."""
        if not (config.EBAY_CLIENT_ID and config.EBAY_CLIENT_SECRET):
            return False
        basic = base64.b64encode(
            f"{config.EBAY_CLIENT_ID}:{config.EBAY_CLIENT_SECRET}".encode()
        ).decode()
        if config.EBAY_REFRESH_TOKEN:
            grant_data = {
                "grant_type": "refresh_token",
                "refresh_token": config.EBAY_REFRESH_TOKEN,
                "scope": "https://api.ebay.com/oauth/api_scope/buy.browse",
            }
        else:
            grant_data = {
                "grant_type": "client_credentials",
                "scope": "https://api.ebay.com/oauth/api_scope/buy.browse",
            }
        try:
            resp = self._client.post(
                f"{config.EBAY_API_BASE}/identity/v1/oauth2/token",
                headers={
                    "Authorization": f"Basic {basic}",
                    "Content-Type": "application/x-www-form-urlencoded",
                },
                data=grant_data,
            )
        except httpx.RequestError as exc:
            log.warning("eBay token refresh failed: %s", exc)
            return False
        if resp.status_code != 200:
            log.warning("eBay token refresh HTTP %s: %s", resp.status_code, resp.text[:200])
            return False
        payload = resp.json()
        self._token = payload.get("access_token", self._token)
        expires_in = float(payload.get("expires_in") or 7200)
        self._token_expires_at = time.monotonic() + max(expires_in - 300.0, 0.0)
        log.info("Minted fresh eBay %s access token.", grant_data["grant_type"])
        return True

    # -- search -------------------------------------------------------------

    def search(
        self,
        query: str,
        product_type: Optional[str],
        limit: Optional[int] = None,
        category_id: Optional[str] = None,
        sort_orders: tuple[str, ...] = ("newlyListed",),
        pages_per_sort: int = 1,
        price_max: Optional[float] = None,
    ) -> list[dict]:
        """Return normalized listing dicts for active eBay items matching query.

        Conditions are queried separately so newest ordinary used listings do
        not crowd for-parts inventory out of a small result window. Deep scans
        can combine newest-first with price-ascending and page via API offsets.
        """
        limit = limit or config.EBAY_SOURCE_MAX_RESULTS
        price_max = price_max or config.MAX_ASKING_PRICE
        pages_per_sort = max(1, pages_per_sort)
        sort_orders = tuple(dict.fromkeys(sort_orders)) or ("newlyListed",)
        condition_ids = [
            value.strip()
            for value in config.EBAY_CONDITION_IDS.split("|")
            if value.strip()
        ] or ["7000"]
        condition_ids.sort(key=lambda value: value != "7000")
        base_size, remainder = divmod(limit, len(condition_ids))
        out: list[dict] = []
        seen: set[int] = set()
        for sort_order in sort_orders:
            for index, condition_id in enumerate(condition_ids):
                condition_limit = base_size + (1 if index < remainder else 0)
                if condition_limit <= 0:
                    continue
                filt = (
                    f"price:[..{price_max}],priceCurrency:USD,"
                    f"conditionIds:{{{condition_id}}},buyingOptions:{{FIXED_PRICE}}"
                )
                request_limit = min(condition_limit, 200)
                for page in range(pages_per_sort):
                    params = {
                        "q": query,
                        "category_ids": category_id or config.EBAY_ROOT_CATEGORY_ID,
                        "limit": request_limit,
                        "offset": page * request_limit,
                        "sort": sort_order,
                        "filter": filt,
                        "fieldgroups": "EXTENDED",  # adds shortDescription
                    }
                    data = self._get_with_auth(
                        "/buy/browse/v1/item_summary/search", params
                    )
                    if data is None:
                        continue
                    items = data.get("itemSummaries") or []
                    for item in items:
                        norm = _normalize_item(item, product_type)
                        if norm is not None and norm["id"] not in seen:
                            seen.add(norm["id"])
                            out.append(norm)
                    if len(items) < request_limit:
                        break
        return out

    # -- price cross-check --------------------------------------------------

    def active_price_stats(
        self, make: str, model: str, category_id: Optional[str] = None
    ) -> Optional[dict]:
        """Active eBay asking-price stats for a model: {median, low, n}.

        Queried by the confirmed model name (not a noisy listing title), so it's
        a clean sanity-check on the Reverb resale comp. Asking prices skew high,
        so use it as a plausibility ceiling, not a resale value. Cached per model.
        Filters to working (non-parts) conditions.
        """
        query = f"{make} {model}".strip()
        if len(query) < 3:
            return None
        category_id = category_id or config.EBAY_ROOT_CATEGORY_ID
        cache_key = (query, category_id)
        if cache_key in self._price_cache:
            return self._price_cache[cache_key]

        filt = (
            "priceCurrency:USD,conditionIds:{2000|2500|3000},"
            "buyingOptions:{FIXED_PRICE}"
        )
        base_params = {
            "q": query,
            "category_ids": category_id,
            "limit": 30,
            "filter": filt,
        }
        raw_items = []
        complete = True
        try:
            for page in range(config.MARKET_SNAPSHOT_MAX_PAGES):
                params = {**base_params, "offset": page * 30}
                data = self._get_with_auth(
                    "/buy/browse/v1/item_summary/search", params
                )
                if not data:
                    complete = False
                    break
                page_items = data.get("itemSummaries") or []
                raw_items.extend(page_items)
                if len(page_items) < 30:
                    break
                if page == config.MARKET_SNAPSHOT_MAX_PAGES - 1:
                    complete = False
        except EbayAuthError:
            self._price_cache[cache_key] = None
            return None

        stats = None
        if raw_items:
            prices = []
            ages = []
            inventory = []
            wanted_tokens = {
                token for token in re.findall(r"[a-z0-9]+", model.lower())
                if len(token) >= 2 and any(char.isdigit() for char in token)
            }
            model_lower = model.lower()
            wants_pair = any(word in model_lower for word in ("pair", "2x", "set of 2"))
            wanted_generations = set(_GENERATION_RE.findall(model_lower))
            for it in raw_items:
                title = (it.get("title") or "").lower()
                title_tokens = set(re.findall(r"[a-z0-9]+", title))
                # Reuse the same strict product matcher used for candidate
                # listings. This prevents nearby variants such as BD-2W from
                # inflating BD-2 pricing or inventory history.
                if not matches_exact_target({"title": title}, query):
                    continue
                if wanted_tokens and not wanted_tokens.issubset(title_tokens):
                    continue
                title_is_pair = bool(_PAIR_WORDS & title_tokens)
                if title_is_pair != wants_pair:
                    continue
                title_generations = set(_GENERATION_RE.findall(title))
                if title_generations != wanted_generations and (
                    title_generations or wanted_generations
                ):
                    continue
                location = it.get("itemLocation") or {}
                if location.get("country") not in (None, "US"):
                    continue
                age_days = _listing_age_days(it.get("itemCreationDate"))
                pr = _money(it.get("price"))
                opts = it.get("shippingOptions") or []
                if opts:
                    pr += _money(opts[0].get("shippingCost"))
                item_id = it.get("itemId")
                if pr > 0 and item_id:
                    # Keep stale-but-live inventory in turnover snapshots. It is
                    # excluded only from the resale asking-price sample.
                    inventory.append({"id": item_id, "price": pr})
                if (
                    age_days is not None
                    and age_days > config.ACTIVE_ASK_MAX_AGE_DAYS
                ):
                    continue
                if pr > 0:
                    prices.append(pr)
                    if age_days is not None:
                        ages.append(age_days)
            if prices or inventory:
                stats = {
                    "n": len(prices),
                    "inventory": inventory,
                    "complete": complete,
                }
            if prices:
                ordered = sorted(prices)
                p25 = ordered[max(0, math.ceil(len(ordered) * 0.25) - 1)]
                p75 = ordered[
                    min(len(ordered) - 1, max(0, math.ceil(len(ordered) * 0.75) - 1))
                ]
                median_price = statistics.median(prices)
                stats.update({
                    "median": round(median_price, 2),
                    "p25": round(p25, 2),
                    "p75": round(p75, 2),
                    "dispersion_ratio": round((p75 - p25) / median_price, 4)
                    if median_price else None,
                    "low": min(prices),
                })
                if ages:
                    stats["median_age_days"] = round(statistics.median(ages), 1)
        self._price_cache[cache_key] = stats
        return stats

    def get_item_details(self, item_id: str) -> Optional[dict]:
        """Hydrate an eBay listing with description and structured identity.

        Search summaries omit model identity. getItem normally supplies Brand,
        Model, and MPN aspects, which are substantially safer than matching a
        seller's full promotional title against Reverb.
        """
        if not item_id:
            return None
        if item_id in self._item_cache:
            return self._item_cache[item_id]
        try:
            data = self._get_with_auth(f"/buy/browse/v1/item/{item_id}", {})
        except EbayAuthError:
            return None
        if not data:
            self._item_cache[item_id] = None
            return None
        aspects = {
            str(aspect.get("name") or "").strip().lower(): str(
                aspect.get("value") or ""
            ).strip()
            for aspect in (data.get("localizedAspects") or [])
            if isinstance(aspect, dict)
        }
        make = str(data.get("brand") or aspects.get("brand") or "").strip()
        model = str(aspects.get("model") or data.get("mpn") or aspects.get("mpn") or "").strip()
        if model.lower() in {"does not apply", "doesn't apply", "n/a", "na", "unknown"}:
            model = ""
        if make and model.lower().startswith(f"{make.lower()} "):
            model = model[len(make):].strip()
        description = html.unescape(
            _TAG_RE.sub(" ", data.get("description") or "")
        ).strip()
        location = data.get("itemLocation") or {}
        seller = data.get("seller") or {}
        returns = data.get("returnTerms") or {}
        details = {
            "make": make,
            "model": model,
            "mpn": data.get("mpn") or aspects.get("mpn"),
            "description": description,
            "seller_country": str(location.get("country") or "").upper(),
            "ebay_category_id": data.get("categoryId"),
            "ebay_category_path": data.get("categoryPath"),
            "local_pickup_only": _is_local_pickup_only_item(data),
            "seller_feedback_score": seller.get("feedbackScore"),
            "seller_feedback_percentage": seller.get("feedbackPercentage"),
            "returns_accepted": returns.get("returnsAccepted"),
        }
        self._item_cache[item_id] = details
        return details

    def get_item_description(self, item_id: str) -> Optional[str]:
        """Compatibility wrapper for callers that only need seller text."""
        details = self.get_item_details(item_id)
        return details.get("description") if details else None

    def _get_with_auth(self, path: str, params: dict) -> Optional[dict]:
        url = f"{config.EBAY_API_BASE}{path}"
        if (
            self._token_expires_at
            and time.monotonic() >= self._token_expires_at
            and not self._refresh_token()
        ):
            raise EbayAuthError("eBay application token renewal failed.")
        if not self._token and not self._refresh_token():
            raise EbayAuthError(
                "eBay has no usable token; set EBAY_TOKEN or the Production "
                "EBAY_CLIENT_ID/EBAY_CLIENT_SECRET."
            )
        for attempt in (1, 2):  # one retry after a refresh on 401
            try:
                resp = self._client.get(
                    url, params=params,
                    headers={
                        "Authorization": f"Bearer {self._token}",
                        "X-EBAY-C-MARKETPLACE-ID": config.EBAY_MARKETPLACE,
                    },
                )
            except httpx.RequestError as exc:
                log.warning("eBay Browse request error: %s", exc)
                return None
            if resp.status_code == 200:
                return resp.json()
            if resp.status_code in (401, 403) and attempt == 1 and self._refresh_token():
                continue  # retry once with the refreshed token
            if resp.status_code in (401, 403):
                raise EbayAuthError(
                    f"eBay Browse {resp.status_code}: token invalid/expired "
                    "(set Production EBAY_CLIENT_ID/EBAY_CLIENT_SECRET for "
                    "automatic renewal, or replace EBAY_TOKEN)."
                )
            log.warning("eBay Browse HTTP %s: %s", resp.status_code, resp.text[:200])
            return None
        return None

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "EbayBrowseClient":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


def _listing_age_days(value, now: Optional[datetime] = None) -> Optional[float]:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    current = now or datetime.now(timezone.utc)
    return max(
        0.0,
        (current - parsed.astimezone(timezone.utc)).total_seconds() / 86400,
    )


def _ebay_item_id(item_id: str) -> Optional[int]:
    """Extract the numeric id from an eBay itemId like 'v1|285930659431|0'."""
    try:
        return int(item_id.split("|")[1])
    except (IndexError, ValueError, AttributeError):
        return None


def _money(d: Optional[dict]) -> float:
    if isinstance(d, dict):
        try:
            return float(d.get("value"))
        except (TypeError, ValueError):
            return 0.0
    return 0.0


def _is_local_pickup_only_item(item: dict) -> bool:
    delivery_options = {
        str(option).upper()
        for availability in (item.get("estimatedAvailabilities") or [])
        if isinstance(availability, dict)
        for option in (availability.get("deliveryOptions") or [])
    }
    return bool(delivery_options) and delivery_options.issubset(
        {"SELLER_ARRANGED_LOCAL_PICKUP"}
    )


def _normalize_item(item: dict, product_type: Optional[str]) -> Optional[dict]:
    """eBay Browse item_summary -> the listing dict the pipeline expects."""
    lid = _ebay_item_id(item.get("itemId", ""))
    if lid is None:
        return None

    price = _money(item.get("price"))
    # Inbound shipping is part of acquisition cost.
    ship = 0.0
    opts = item.get("shippingOptions") or []
    shipping_costs = [
        _money(option.get("shippingCost"))
        for option in opts
        if isinstance(option, dict) and option.get("shippingCost") is not None
    ]
    if shipping_costs:
        ship = min(shipping_costs)
    elif any(
        str(option.get("shippingCostType") or "").upper() == "CALCULATED"
        for option in opts
        if isinstance(option, dict)
    ):
        # Browse omits the numeric quote for some calculated-shipping items,
        # even with a contextual ZIP. Treating that as free materially inflates
        # margins, so reserve the normal outbound cost for the same gear class.
        ship = float(
            config.SHIPPING_BY_TYPE.get(
                product_type or "", config.DEFAULT_SHIPPING_COST
            )
        )
    asking = round(price + ship, 2)

    cond_id = str(item.get("conditionId") or "")
    condition = _CONDITION_SLUG.get(cond_id, "good")

    title = item.get("title") or ""
    desc = " ".join(filter(None, [title, item.get("shortDescription") or ""]))

    family = _FAMILY_FULL_NAME.get(product_type or "")
    categories = [{"full_name": family}] if family else None
    ebay_categories = [
        {
            "id": category.get("categoryId"),
            "name": category.get("categoryName"),
        }
        for category in (item.get("categories") or [])
        if isinstance(category, dict)
    ]
    seller = item.get("seller") or {}
    returns = item.get("returnTerms") or {}

    return {
        "id": lid,
        "ebay_item_id": item.get("itemId"),  # full RESTful id for getItem
        "title": title,
        "make": "",
        "model": "",
        "condition": condition,
        "price": asking,
        "web_url": item.get("itemWebUrl"),
        "description": desc,
        "image_url": ((item.get("image") or {}).get("imageUrl")),
        "categories": categories,
        "ebay_categories": ebay_categories,
        "item_price": price,
        "inbound_shipping": ship,
        "source": "ebay",
        "seller_country": ((item.get("itemLocation") or {}).get("country") or "").upper(),
        "local_pickup_only": _is_local_pickup_only_item(item),
        "seller_feedback_score": seller.get("feedbackScore"),
        "seller_feedback_percentage": seller.get("feedbackPercentage"),
        "returns_accepted": returns.get("returnsAccepted"),
    }
