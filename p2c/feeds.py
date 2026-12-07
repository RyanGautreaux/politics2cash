"""
feeds.py -- fetch new posts from public sources.

Sources (all read-only, no login):
  * Truth Social's Mastodon-style API for @realDonaldTrump. Fastest when it
    works; often blocked for scripts, so failures are expected and tolerated.
  * trumpstruth.org RSS, a public archive of the same posts. Reliable, slower.
  * Bluesky author feeds via the public AppView (public.api.bsky.app).
  * Any other RSS feed you add in config.

Every post records created_at (when the author posted) and detected_at (when
this app saw it). The gap is the honest latency number the dashboard shows.
"""

import html
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Dict, List

import requests

from .config import Config, CONFIG
from .models import Post

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Politics2Cash/2.0"}
_TAG = re.compile(r"<[^>]+>")
_REPOST = re.compile(r"^\s*RT[\s:@]")


def strip_html(s: str) -> str:
    s = re.sub(r"<br\s*/?>|</p>", "\n", s or "", flags=re.I)
    return html.unescape(_TAG.sub("", s)).strip()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(timezone.utc)


# ----------------------------------------------------------------------------
def parse_mastodon_statuses(items: list, author: str) -> List[Post]:
    now = _now()
    out = []
    for it in items or []:
        if it.get("reblog"):
            continue                    # reposts of others are not the author's words
        text = strip_html(it.get("content", ""))
        if not text:
            continue
        out.append(Post(id="truth:" + str(it.get("id")), author=author, source="truth_api",
                        text=text, created_at=_iso(it["created_at"]), detected_at=now,
                        url=it.get("url", "")))
    return out


def fetch_truth_api(cfg: Config = CONFIG) -> List[Post]:
    url = (f"https://truthsocial.com/api/v1/accounts/{cfg.sources.truth_account_id}"
           "/statuses?exclude_replies=true&limit=20")
    r = requests.get(url, headers={**UA, "Accept": "application/json"}, timeout=10)
    r.raise_for_status()
    return parse_mastodon_statuses(r.json(), "realDonaldTrump")


# ----------------------------------------------------------------------------
def _child(el, local: str):
    for c in el:
        if c.tag.split("}")[-1] == local:
            return c
    return None


def parse_rss(xml_text: str, author: str, source: str) -> List[Post]:
    now = _now()
    root = ET.fromstring(xml_text)
    out = []
    for item in root.iter():
        if item.tag.split("}")[-1] != "item":
            continue
        desc = _child(item, "description")
        title = _child(item, "title")
        text = strip_html(desc.text if desc is not None and desc.text else
                          (title.text if title is not None else ""))
        if not text or _REPOST.match(text):
            continue                    # reposts are not the author's own words
        orig = _child(item, "originalUrl")
        link = _child(item, "link")
        guid = _child(item, "guid")
        url = (orig.text if orig is not None and orig.text else
               (link.text if link is not None else ""))
        pid = (orig.text or "") if orig is not None else ""
        m = re.search(r"/(\d{15,})$", pid)
        key = ("truth:" + m.group(1)) if m else (source + ":" + (
            (guid.text if guid is not None and guid.text else url) or text[:60]))
        pub = _child(item, "pubDate")
        try:
            created = parsedate_to_datetime(pub.text).astimezone(timezone.utc)
        except Exception:
            created = now
        out.append(Post(id=key, author=author, source=source, text=text,
                        created_at=created, detected_at=now, url=url or ""))
    return out


def fetch_rss(url: str, author: str, source: str) -> List[Post]:
    r = requests.get(url, headers=UA, timeout=15)
    r.raise_for_status()
    return parse_rss(r.text, author, source)


# ----------------------------------------------------------------------------
def parse_bluesky_feed(data: dict, author: str) -> List[Post]:
    now = _now()
    out = []
    for item in data.get("feed", []):
        if item.get("reason"):
            continue                    # repost
        post = item.get("post", {})
        rec = post.get("record", {})
        text = rec.get("text", "").strip()
        if not text:
            continue
        uri = post.get("uri", "")
        rkey = uri.rsplit("/", 1)[-1]
        out.append(Post(id="bsky:" + uri, author=author, source="bluesky", text=text,
                        created_at=_iso(rec.get("createdAt") or post.get("indexedAt")),
                        detected_at=now,
                        url=f"https://bsky.app/profile/{author}/post/{rkey}"))
    return out


def fetch_bluesky(handle: str) -> List[Post]:
    url = ("https://public.api.bsky.app/xrpc/app.bsky.feed.getAuthorFeed"
           f"?actor={handle}&limit=20&filter=posts_no_replies")
    r = requests.get(url, headers=UA, timeout=10)
    r.raise_for_status()
    return parse_bluesky_feed(r.json(), handle)


# ----------------------------------------------------------------------------
class FeedHub:
    """Polls every source, de-duplicates across them, remembers health."""

    def __init__(self, cfg: Config = CONFIG):
        self.cfg = cfg
        self.health: Dict[str, str] = {}

    def poll(self) -> List[Post]:
        posts: List[Post] = []
        src = self.cfg.sources
        if src.truth_api_enabled:
            try:
                got = fetch_truth_api(self.cfg)
                posts += got
                self.health["truth_api"] = f"ok ({len(got)})"
            except Exception as e:
                self.health["truth_api"] = f"unavailable: {str(e)[:80]}"
        try:
            got = fetch_rss(src.truth_archive_rss, "realDonaldTrump", "truth_archive")
            posts += got
            self.health["truth_archive"] = f"ok ({len(got)})"
        except Exception as e:
            self.health["truth_archive"] = f"error: {str(e)[:80]}"
        for h in src.bluesky_handles:
            try:
                got = fetch_bluesky(h)
                posts += got
                self.health[f"bluesky:{h}"] = f"ok ({len(got)})"
            except Exception as e:
                self.health[f"bluesky:{h}"] = f"error: {str(e)[:80]}"
        for url, author in src.extra_rss.items():
            try:
                got = fetch_rss(url, author, "rss")
                posts += got
                self.health[f"rss:{author}"] = f"ok ({len(got)})"
            except Exception as e:
                self.health[f"rss:{author}"] = f"error: {str(e)[:80]}"
        # Same post from two sources: keep the earliest detection, which is
        # the one from the faster source.
        uniq: Dict[str, Post] = {}
        for p in posts:
            if p.id not in uniq or p.detected_at < uniq[p.id].detected_at:
                uniq[p.id] = p
        return sorted(uniq.values(), key=lambda p: p.created_at)
