"""RSS / Atom 订阅源解析（主题订阅的来源发现）。"""

from __future__ import annotations

import logging
import xml.etree.ElementTree as ET
from urllib.parse import urljoin, urlparse

import httpx

from nia.utils.config import Config
from nia.utils.url_safety import is_safe_url

logger = logging.getLogger(__name__)


def looks_like_feed(url: str) -> bool:
    path = (urlparse(url).path or "").lower()
    return any(tok in path for tok in (".xml", ".rss", ".atom", "/feed", "/rss", "format=rss"))


def parse_feed(xml_text: str, base_url: str, limit: int = 10) -> list[dict]:
    """解析 RSS2/RDF/Atom，返回 [{url,title,published}]。解析失败返回 []。"""
    try:
        root = ET.fromstring((xml_text or "").strip())
    except Exception as e:
        logger.debug("feed parse failed for %s: %s", base_url, e)
        return []
    out: list[dict] = []
    seen: set[str] = set()

    def add(link: str, title: str, published: str = "") -> None:
        link = (link or "").strip()
        if not link:
            return
        link = urljoin(base_url, link)
        if not link.startswith(("http://", "https://")) or link in seen:
            return
        seen.add(link)
        out.append({"url": link, "title": (title or "").strip()[:200], "published": published[:40]})

    # RSS 2.0 / RDF
    for item in root.iter():
        tag = item.tag.split("}")[-1].lower()
        if tag not in ("item", "entry"):
            continue
        link = ""
        title = ""
        published = ""
        for child in item:
            ctag = child.tag.split("}")[-1].lower()
            if ctag == "link":
                link = (child.text or "").strip() or child.attrib.get("href", "")
            elif ctag == "title":
                title = child.text or ""
            elif ctag in ("pubdate", "published", "updated", "date"):
                published = child.text or ""
        add(link, title, published)
        if len(out) >= limit:
            break
    return out


def fetch_feed_links(feed_url: str, limit: int = 5, timeout: float | None = None) -> list[dict]:
    """抓取 RSS/Atom 并提取条目链接。"""
    ok, reason = is_safe_url(feed_url, resolve=True)
    if not ok:
        logger.info("feed blocked by url safety: %s (%s)", feed_url, reason)
        return []
    kwargs: dict = {
        "timeout": httpx.Timeout(timeout or Config.CRAWL_REQUEST_TIMEOUT, connect=10.0),
        "follow_redirects": True,
        "trust_env": False,
        "headers": {"User-Agent": "Mozilla/5.0 (compatible; NIAFeedReader/1.0)"},
    }
    if Config.CRAWL_PROXY_URL:
        kwargs["proxy"] = Config.CRAWL_PROXY_URL
    try:
        with httpx.Client(**kwargs) as client:
            resp = client.get(feed_url)
            if resp.status_code >= 400:
                return []
            return parse_feed(resp.text, str(resp.url), limit=limit)
    except Exception as e:
        logger.info("feed fetch failed for %s: %s", feed_url, e)
        return []
