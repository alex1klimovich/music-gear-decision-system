"""Configurable, polite ingestion for public used-gear web pages.

Supported page contracts:
  * Schema.org JSON-LD Product/Offer or ItemList
  * RSS/Atom feeds
  * Explicit CSS selectors supplied by the user

This client does not execute JavaScript, log in, solve CAPTCHAs, or bypass access
controls. Every source requires a domain allowlist and is checked against
robots.txt before fetching.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import logging
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Optional
from urllib.parse import quote_plus, urljoin, urlparse
from urllib.robotparser import RobotFileParser
from xml.etree import ElementTree

import httpx
from bs4 import BeautifulSoup

import config

log = logging.getLogger(__name__)
_PRICE_RE = re.compile(r"(?:US\s*)?\$\s*([0-9][0-9,]*(?:\.\d{1,2})?)")
_EXPIRED_PAGE_PATTERNS = (
    "this posting has expired",
    "this posting has been deleted by its author",
    "this posting has been flagged for removal",
    "this listing is no longer available",
)


@dataclass(frozen=True)
class WebSource:
    name: str
    search_url: str
    allowed_domains: tuple[str, ...]
    enabled: bool = True
    format: str = "auto"
    targets: tuple[str, ...] = ()
    condition: str = "used"
    seller_country: str = "US"
    selectors: dict[str, str] = field(default_factory=dict)
    detail_selectors: dict[str, str] = field(default_factory=dict)
    detail_limit: int = 0
    min_interval_sec: float = 2.0

    def accepts(self, query: str) -> bool:
        if not self.targets:
            return True
        lowered = query.casefold()
        return any(token.casefold() in lowered for token in self.targets)


def load_sources(path: str | Path) -> list[WebSource]:
    file = Path(path)
    if not file.exists():
        return []
    raw = json.loads(file.read_text(encoding="utf-8"))
    records = raw.get("sources", raw) if isinstance(raw, dict) else raw
    result = []
    for item in records:
        if not item.get("enabled", True):
            continue
        domains = tuple(item.get("allowed_domains") or ())
        if not domains:
            raise ValueError(f"Web source {item.get('name')!r} needs allowed_domains")
        result.append(WebSource(
            name=item["name"],
            search_url=item["search_url"],
            allowed_domains=domains,
            enabled=True,
            format=item.get("format", "auto"),
            targets=tuple(item.get("targets") or ()),
            condition=item.get("condition", "used"),
            seller_country=item.get("seller_country", "US"),
            selectors=dict(item.get("selectors") or {}),
            detail_selectors=dict(item.get("detail_selectors") or {}),
            detail_limit=max(0, int(item.get("detail_limit", 0))),
            min_interval_sec=float(item.get("min_interval_sec", 2.0)),
        ))
    return result


class GeneralWebClient:
    USER_AGENT = "MusicFlipBot/1.0 (+local personal deal monitor)"

    def __init__(self):
        self._client = httpx.Client(
            timeout=config.WEB_SOURCE_TIMEOUT_SEC,
            headers={"User-Agent": self.USER_AGENT, "Accept": "text/html, application/xml"},
            follow_redirects=False,
        )
        self._robots: dict[str, RobotFileParser] = {}
        self._last_request: dict[str, float] = {}

    def search(
        self,
        source: WebSource,
        query: str,
        product_type: str,
        limit: int = 30,
    ) -> list[dict]:
        if not source.enabled or not source.accepts(query):
            return []
        url = source.search_url.format(query=quote_plus(query))
        self._validate_url(url, source.allowed_domains)
        if not self._allowed_by_robots(url, source):
            log.warning("robots.txt disallows %s search: %s", source.name, url)
            return []
        self._throttle(source)
        try:
            response = self._client.get(url)
        except httpx.RequestError as exc:
            log.warning("%s request failed: %s", source.name, exc)
            return []
        if response.status_code != 200:
            log.warning("%s HTTP %s", source.name, response.status_code)
            return []
        content_type = response.headers.get("content-type", "").lower()
        if source.format in {"rss", "atom"} or "xml" in content_type:
            records = _parse_feed(response.text, url)
        else:
            records = _parse_html(response.text, url, source.selectors)
        if source.detail_selectors and source.detail_limit:
            for record in records[:source.detail_limit]:
                self._hydrate_detail(record, source)
        return [
            _normalize(record, source, product_type)
            for record in records[:limit]
            if record.get("title")
            and record.get("url")
            and record.get("price")
            and record.get("_active") is not False
        ]

    def _hydrate_detail(self, record: dict, source: WebSource) -> None:
        """Add fault text/condition from a public result's detail page."""
        url = str(record.get("url") or "")
        if not url:
            return
        self._validate_url(url, source.allowed_domains)
        if not self._allowed_by_robots(url, source):
            return
        self._throttle(source)
        try:
            response = self._client.get(url)
        except httpx.RequestError as exc:
            log.warning("%s detail request failed: %s", source.name, exc)
            return
        if response.status_code in {404, 410}:
            record["_active"] = False
            record["_expired_reason"] = f"HTTP {response.status_code}"
            return
        if response.status_code != 200:
            return
        if _expired_page(response.text):
            record["_active"] = False
            record["_expired_reason"] = "marketplace reports expired/removed"
            return
        record["_active"] = True
        soup = BeautifulSoup(response.text, "html.parser")
        description_selector = source.detail_selectors.get("description")
        condition_selector = source.detail_selectors.get("condition")
        description = soup.select_one(description_selector) if description_selector else None
        condition = soup.select_one(condition_selector) if condition_selector else None
        if description:
            record["description"] = description.get_text(" ", strip=True)
        if condition:
            record["condition"] = condition.get_text(" ", strip=True)

    def is_listing_active(self, url: str, source: WebSource) -> Optional[bool]:
        """Revalidate a public listing immediately before output or alerting."""
        self._validate_url(url, source.allowed_domains)
        if not self._allowed_by_robots(url, source):
            return None
        self._throttle(source)
        try:
            response = self._client.get(url)
        except httpx.RequestError as exc:
            log.warning("%s status check failed: %s", source.name, exc)
            return None
        if response.status_code in {404, 410}:
            return False
        if response.status_code != 200:
            return None
        return not _expired_page(response.text)

    def _allowed_by_robots(self, url: str, source: WebSource) -> bool:
        parsed = urlparse(url)
        origin = f"{parsed.scheme}://{parsed.netloc}"
        if origin not in self._robots:
            robots_url = f"{origin}/robots.txt"
            parser = RobotFileParser(robots_url)
            try:
                response = self._client.get(robots_url)
                if response.status_code == 200:
                    parser.parse(response.text.splitlines())
                elif 400 <= response.status_code < 500:
                    parser.parse([])
                else:
                    parser.parse(["User-agent: *", "Disallow: /"])
            except httpx.RequestError:
                # RFC 9309 treats unreachable robots as disallow; fail closed.
                parser.parse(["User-agent: *", "Disallow: /"])
            self._robots[origin] = parser
        return self._robots[origin].can_fetch(self.USER_AGENT, url)

    def _throttle(self, source: WebSource) -> None:
        previous = self._last_request.get(source.name, 0.0)
        delay = source.min_interval_sec - (time.monotonic() - previous)
        if delay > 0:
            time.sleep(delay)
        self._last_request[source.name] = time.monotonic()

    @staticmethod
    def _validate_url(url: str, allowed_domains: Iterable[str]) -> None:
        parsed = urlparse(url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise ValueError(f"Unsupported web-source URL: {url}")
        host = parsed.hostname.casefold()
        if not any(host == domain.casefold() or host.endswith(f".{domain.casefold()}") for domain in allowed_domains):
            raise ValueError(f"Host {host!r} is outside source allowlist")
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            return
        if not address.is_global:
            raise ValueError("Private/local web-source addresses are not allowed")

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "GeneralWebClient":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


def _walk_json(value: Any):
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from _walk_json(child)
    elif isinstance(value, list):
        for child in value:
            yield from _walk_json(child)


def _types(value: Any) -> set[str]:
    values = value if isinstance(value, list) else [value]
    return {str(item).rsplit("/", 1)[-1].casefold() for item in values if item}


def _parse_html(html: str, base_url: str, selectors: dict[str, str]) -> list[dict]:
    soup = BeautifulSoup(html, "html.parser")
    records: list[dict] = []
    seen_urls: set[str] = set()
    for script in soup.select('script[type="application/ld+json"]'):
        try:
            data = json.loads(script.string or script.get_text())
        except (TypeError, ValueError):
            continue
        for node in _walk_json(data):
            if "product" not in _types(node.get("@type")):
                continue
            offers = node.get("offers") or {}
            offers = offers[0] if isinstance(offers, list) and offers else offers
            if not isinstance(offers, dict):
                continue
            raw_url = node.get("url") or offers.get("url")
            # Search-page JSON-LD often omits item URLs. Treating an empty URL
            # as relative would turn the search page itself into a fake item
            # and prevent the explicit-card selector fallback from running.
            if not raw_url:
                continue
            url = urljoin(base_url, str(raw_url))
            price = _float_price(offers.get("price") or offers.get("lowPrice"))
            if url and price and url not in seen_urls:
                seen_urls.add(url)
                records.append({
                    "title": node.get("name"),
                    "description": node.get("description") or "",
                    "url": url,
                    "price": price,
                    "availability": offers.get("availability"),
                })
    if records or not selectors:
        return records

    container = selectors.get("container")
    for card in soup.select(container) if container else []:
        title_node = card.select_one(selectors.get("title", ""))
        link_node = card.select_one(selectors.get("url", ""))
        price_node = card.select_one(selectors.get("price", ""))
        description_node = card.select_one(selectors.get("description", "")) if selectors.get("description") else None
        if not (title_node and link_node and price_node):
            continue
        href = link_node.get("href")
        price = _float_price(price_node.get_text(" ", strip=True))
        if href and price:
            records.append({
                "title": title_node.get_text(" ", strip=True),
                "description": description_node.get_text(" ", strip=True) if description_node else "",
                "url": urljoin(base_url, href),
                "price": price,
            })
    return records


def _parse_feed(xml: str, base_url: str) -> list[dict]:
    try:
        root = ElementTree.fromstring(xml)
    except ElementTree.ParseError:
        return []
    records = []
    for node in root.findall(".//item") + root.findall(".//{*}entry"):
        title = node.findtext("title") or node.findtext("{*}title") or ""
        description = (
            node.findtext("description") or node.findtext("{*}summary") or ""
        )
        link_node = node.find("link")
        if link_node is None:
            link_node = node.find("{*}link")
        url = ""
        if link_node is not None:
            url = link_node.get("href") or link_node.text or ""
        price = _float_price(f"{title} {description}")
        if title and url and price:
            records.append({
                "title": title,
                "description": BeautifulSoup(description, "html.parser").get_text(" "),
                "url": urljoin(base_url, url),
                "price": price,
            })
    return records


def _float_price(value: Any) -> Optional[float]:
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value or "")
    match = _PRICE_RE.search(text)
    candidate = match.group(1) if match else text
    try:
        price = float(candidate.replace(",", "").strip())
    except ValueError:
        return None
    return price if price > 0 else None


def _expired_page(body: str) -> bool:
    text = BeautifulSoup(body, "html.parser").get_text(" ", strip=True).casefold()
    return any(pattern in text for pattern in _EXPIRED_PAGE_PATTERNS)


def _condition(text: str, default: str) -> str:
    lowered = text.casefold()
    if any(token in lowered for token in ("for parts", "not working", "non-working", "broken", "does not power")):
        return "non-functioning"
    if "poor" in lowered:
        return "poor"
    if "fair" in lowered:
        return "fair"
    if "like new" in lowered or "mint" in lowered or "excellent" in lowered:
        return "excellent"
    if "very good" in lowered:
        return "very-good"
    if "good" in lowered:
        return "good"
    return "good" if default in {"used", "preowned", "pre-owned"} else default


def _normalize(record: dict, source: WebSource, product_type: str) -> dict:
    url = str(record["url"])
    stable_id = int(hashlib.sha256(url.encode("utf-8")).hexdigest()[:15], 16)
    text = f"{record.get('title', '')} {record.get('description', '')}"
    return {
        "id": stable_id,
        "title": record.get("title"),
        "description": record.get("description") or "",
        "price": float(record["price"]),
        "condition": _condition(
            f"{record.get('condition', '')} {text}", source.condition
        ),
        "web_url": url,
        "source": f"web:{source.name}",
        "seller_country": source.seller_country,
        "product_type": product_type,
        "categories": [{"full_name": product_type.replace("-", " ").title()}],
        "listing_active": record.get("_active"),
    }
