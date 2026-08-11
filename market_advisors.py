"""Public market advisors used as conservative resale/liquidity evidence."""

from __future__ import annotations

import html
import json
import logging
import re
import time
import urllib.robotparser
from dataclasses import dataclass
from typing import Optional
from urllib.parse import urlparse

import httpx

import config
import store

log = logging.getLogger(__name__)

_ADVISOR_TAG_RE = re.compile(r"<price-advisor\b[^>]*>", re.IGNORECASE | re.DOTALL)
_ATTR_RE = re.compile(r'([:\w-]+)="([^"]*)"')


@dataclass(frozen=True)
class PriceAdvisor:
    source: str
    url: str
    condition: str
    sell_fast: float
    recommended: float
    max_value: float
    days_low: int
    days_high: int

    def as_record(self) -> dict:
        return {
            "url": self.url,
            "condition": self.condition,
            "sell_fast": self.sell_fast,
            "recommended": self.recommended,
            "max_value": self.max_value,
            "days_low": self.days_low,
            "days_high": self.days_high,
        }


def parse_sweetwater_advisor(
    body: str,
    url: str,
    preferred_condition: str = "Good",
) -> PriceAdvisor:
    """Parse the server-rendered Price Advisor component attributes."""
    tag_match = _ADVISOR_TAG_RE.search(body)
    if not tag_match:
        raise ValueError("Sweetwater Price Advisor component not found")
    attrs = {
        name: html.unescape(value)
        for name, value in _ATTR_RE.findall(tag_match.group(0))
    }
    try:
        conditions = json.loads(attrs[":conditions"])
        prices = json.loads(attrs[":price-by-condition"])
    except (KeyError, json.JSONDecodeError) as exc:
        raise ValueError("Sweetwater Price Advisor data is malformed") from exc

    by_name = {str(row["name"]).casefold(): str(row["id"]) for row in conditions}
    condition_id = by_name.get(preferred_condition.casefold())
    if condition_id is None:
        condition_id = by_name.get("good") or next(iter(prices), None)
    values = prices.get(str(condition_id)) if condition_id is not None else None
    if not values:
        raise ValueError("Sweetwater Price Advisor has no usable condition prices")
    condition_name = next(
        (str(row["name"]) for row in conditions if str(row["id"]) == str(condition_id)),
        preferred_condition,
    )
    try:
        sell_fast = float(values["min"])
        recommended = float(values["mid"])
        max_value = float(values["max"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("Sweetwater Price Advisor prices are invalid") from exc
    if not (0 < sell_fast <= recommended <= max_value):
        raise ValueError("Sweetwater Price Advisor prices are inconsistent")
    return PriceAdvisor(
        source="sweetwater",
        url=url,
        condition=condition_name,
        sell_fast=sell_fast,
        recommended=recommended,
        max_value=max_value,
        days_low=config.PRICE_ADVISOR_SELL_FAST_DAYS_LOW,
        days_high=config.PRICE_ADVISOR_SELL_FAST_DAYS_HIGH,
    )


class SweetwaterAdvisorClient:
    """Polite reader for explicitly configured public Price Advisor pages."""

    def __init__(self) -> None:
        self._client = httpx.Client(
            timeout=config.WEB_SOURCE_TIMEOUT_SEC,
            follow_redirects=True,
            headers={"User-Agent": "MusicFlipBot/1.0 (+local research tool)"},
        )
        self._robots_checked = False
        self._robots_allowed = False
        self._last_request = 0.0

    def close(self) -> None:
        self._client.close()

    def _allowed(self, url: str) -> bool:
        if self._robots_checked:
            return self._robots_allowed
        self._robots_checked = True
        parsed = urlparse(url)
        robots_url = f"{parsed.scheme}://{parsed.netloc}/robots.txt"
        try:
            response = self._client.get(robots_url)
        except httpx.HTTPError:
            return False
        if response.status_code == 200:
            parser = urllib.robotparser.RobotFileParser()
            parser.parse(response.text.splitlines())
            self._robots_allowed = parser.can_fetch("MusicFlipBot/1.0", url)
        elif 400 <= response.status_code < 500:
            self._robots_allowed = True
        else:
            self._robots_allowed = False
        return self._robots_allowed

    def fetch(self, url: str) -> PriceAdvisor:
        parsed = urlparse(url)
        if parsed.scheme != "https" or parsed.hostname != "www.sweetwater.com":
            raise ValueError("Price Advisor URL must be an HTTPS Sweetwater URL")
        if not self._allowed(url):
            raise ValueError("Sweetwater robots.txt does not allow this advisor page")
        delay = config.MIN_REQUEST_INTERVAL_SEC - (time.monotonic() - self._last_request)
        if delay > 0:
            time.sleep(delay)
        response = self._client.get(url)
        self._last_request = time.monotonic()
        response.raise_for_status()
        return parse_sweetwater_advisor(
            response.text,
            str(response.url),
            preferred_condition=config.PRICE_ADVISOR_CONDITION,
        )


def refresh_price_advisor(
    conn,
    client: SweetwaterAdvisorClient,
    product_key: str,
) -> Optional[dict]:
    """Refresh configured evidence; preserve the previous record on failure."""
    url = config.SWEETWATER_PRICE_GUIDES.get(product_key)
    if not url:
        return None
    if not store.market_advisor_due(
        conn,
        product_key,
        "sweetwater",
        min_hours=config.PRICE_ADVISOR_REFRESH_HOURS,
    ):
        history = store.market_history(conn, product_key)
        return next(iter(history["advisors"]), None)
    try:
        evidence = client.fetch(url)
    except (httpx.HTTPError, ValueError) as exc:
        log.warning("Price Advisor unavailable for %s: %s", product_key, exc)
        history = store.market_history(conn, product_key)
        return next(iter(history["advisors"]), None)
    store.record_market_advisor(
        conn, product_key, evidence.source, evidence.as_record()
    )
    return {"source": evidence.source, **evidence.as_record()}
