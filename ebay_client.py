"""eBay sold-comp cross-check.

eBay's official sold data (Marketplace Insights) is partner-gated, so for the
MVP we scrape the public "sold / completed" search results. This is best-effort:
the HTML can change and eBay may rate-limit, so every call degrades gracefully
(returns None) and the caller keeps using Reverb data.

Be a good citizen: a realistic User-Agent + self-imposed min delay between calls.
"""

from __future__ import annotations

import logging
import re
import statistics
import time
from typing import Optional
from urllib.parse import urlencode

import httpx
from bs4 import BeautifulSoup

import config

log = logging.getLogger(__name__)

_PRICE_RE = re.compile(r"\$([\d,]+(?:\.\d{2})?)")

# Full browser-like header set; eBay 403/503s thin requests. Even so, scraping
# is intermittent — treat results as best-effort.
_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://www.ebay.com/",
    "sec-ch-ua": '"Chromium";v="124", "Google Chrome";v="124", "Not-A.Brand";v="99"',
    "sec-ch-ua-mobile": "?0",
    "sec-ch-ua-platform": '"macOS"',
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "same-origin",
    "Sec-Fetch-User": "?1",
    "Upgrade-Insecure-Requests": "1",
    "Connection": "keep-alive",
}


class EbayClient:
    BASE = "https://www.ebay.com/sch/i.html"

    def __init__(self):
        self._client = httpx.Client(headers=_HEADERS, timeout=20.0, follow_redirects=True)
        self._last_request_at = 0.0
        self._primed = False
        # Circuit breaker: if eBay keeps blocking, stop trying so it doesn't add
        # latency to every listing. Resets on the next successful response.
        self._consecutive_failures = 0
        self._tripped = False

    def _throttle(self) -> None:
        elapsed = time.monotonic() - self._last_request_at
        wait = config.EBAY_MIN_REQUEST_INTERVAL_SEC - elapsed
        if wait > 0:
            time.sleep(wait)

    def _prime(self) -> None:
        """Hit the homepage once to pick up session cookies before searching."""
        if self._primed:
            return
        try:
            self._client.get("https://www.ebay.com/")
        except httpx.RequestError as exc:
            log.debug("eBay prime failed: %s", exc)
        self._primed = True
        self._last_request_at = time.monotonic()

    def get_sold_stats(
        self, query: str, max_results: int = 60
    ) -> Optional[dict]:
        """Scrape eBay sold/completed listings and aggregate prices.

        Returns {median, n, low, high} or None when nothing usable is found.
        """
        if not query.strip() or self._tripped:
            return None

        params = {
            "_nkw": query,
            "LH_Sold": 1,
            "LH_Complete": 1,
            "_ipg": min(max_results, 240),
            "_sop": 13,  # most recently ended first
        }
        url = f"{self.BASE}?{urlencode(params)}"

        self._prime()

        resp = None
        for attempt in range(1, 3):  # one retry; eBay 503s intermittently
            self._throttle()
            try:
                resp = self._client.get(url)
                self._last_request_at = time.monotonic()
            except httpx.RequestError as exc:
                log.warning("eBay request failed for '%s': %s", query, exc)
                self._record_failure()
                return None
            if resp.status_code == 200:
                break
            log.info("eBay HTTP %s for '%s' (attempt %d)", resp.status_code, query, attempt)
            time.sleep(config.EBAY_MIN_REQUEST_INTERVAL_SEC * attempt)

        if resp is None or resp.status_code != 200:
            self._record_failure()
            return None

        self._consecutive_failures = 0  # success: reset breaker
        prices = _parse_sold_prices(resp.text, limit=max_results)
        if not prices:
            log.info("eBay: no sold prices parsed for '%s'", query)
            return None

        return {
            "median": round(statistics.median(prices), 2),
            "n": len(prices),
            "low": min(prices),
            "high": max(prices),
        }

    def _record_failure(self) -> None:
        self._consecutive_failures += 1
        if self._consecutive_failures >= config.EBAY_CIRCUIT_BREAKER_THRESHOLD:
            self._tripped = True
            log.warning(
                "eBay circuit breaker tripped after %d failures; "
                "skipping eBay for the rest of this session.",
                self._consecutive_failures,
            )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "EbayClient":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


def _parse_price_text(text: str) -> Optional[float]:
    """Parse a price cell; average the endpoints of a range ('$40 to $60')."""
    matches = _PRICE_RE.findall(text)
    if not matches:
        return None
    values = []
    for m in matches:
        try:
            values.append(float(m.replace(",", "")))
        except ValueError:
            continue
    if not values:
        return None
    return round(sum(values) / len(values), 2)


def _parse_sold_prices(html: str, limit: int) -> list[float]:
    """Extract sold prices from eBay search-result HTML.

    Skips the leading 'Shop on eBay' placeholder card and any item without a
    real price. Robust to minor markup drift by falling back across selectors.
    """
    soup = BeautifulSoup(html, "html.parser")
    items = soup.select("li.s-item") or soup.select("li.s-card")
    prices: list[float] = []

    for item in items:
        title_el = item.select_one(".s-item__title") or item.select_one(".s-card__title")
        title = title_el.get_text(" ", strip=True) if title_el else ""
        if not title or title.lower().startswith("shop on ebay"):
            continue

        price_el = item.select_one(".s-item__price") or item.select_one(".s-card__price")
        if not price_el:
            continue
        price = _parse_price_text(price_el.get_text(" ", strip=True))
        if price is None:
            continue
        prices.append(price)
        if len(prices) >= limit:
            break

    return prices
