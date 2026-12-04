"""Instagram through Scrape Creators (api.scrapecreators.com), a drop-in for instagram_client.py.

`media_page()` returns the same (account, posts, cursor) shape as the Graph API client, in
Graph field names, so instagram_collector.py, the tables and every agent are unchanged.
No Meta app or business account is needed: one API key (SCRAPECREATORS_API_KEY).

What differs from the Graph API, and how it is kept consistent:
- Post ids: Scrape Creators returns "<post id>_<account id>". Only the post id is kept, the
  same id the Instagram scraper exports use (backend/instagram_import.py), so a post imported
  from an export and later collected here is one row, not two.
- Views: play counts are returned but not stored - Instagram's metric stays likes + comments
  everywhere (repository.analysis_records), as with the Graph API.
- Hidden likes (`like_and_view_counts_disabled`) are stored as NULL, never as 0.

Billing is per request in credits (`credits_charged` in every response); `max_credits` is a
hard stop per run. Follower counts come from the profile endpoint, cached up to a day
(`cache_max_age`), which costs 0 credits when served from cache.
"""

from __future__ import annotations

import logging
import re
import time
from datetime import datetime, timezone
from typing import Any

import httpx

from backend.agents.instagram_client import (
    InstagramAccountNotFound,
    InstagramApiError,
    InstagramAuthError,
    InstagramRateLimited,
)

logging.getLogger("httpx").setLevel(logging.WARNING)

API_URL = "https://api.scrapecreators.com"
PROFILE_CACHE_MAX_AGE = "1d"  # the API accepts 1d, 3d, 7d, 14d or 30d
_USERNAME_RE = re.compile(r"^[A-Za-z0-9._]{1,30}$")
_CURSOR_RE = re.compile(r"^[!-~]{1,500}$")  # printable, no spaces: sent URL-encoded as a query parameter
# Scrape Creators media_type -> Graph API media_type
_MEDIA_TYPES = {1: "IMAGE", 2: "VIDEO", 8: "CAROUSEL_ALBUM"}


class CreditBudgetReached(InstagramRateLimited):
    """This run's credit budget is spent - the run stops cleanly and the next one resumes."""


class ScrapeCreatorsInstagramClient:
    def __init__(
        self,
        api_key: str,
        max_credits: int,
        http: httpx.Client | None = None,
        max_retries: int = 3,
        backoff_seconds: float = 1.0,
    ):
        if not api_key:
            raise InstagramApiError("SCRAPECREATORS_API_KEY must be set.")
        self._http = http or httpx.Client(timeout=45)
        self._http.headers["x-api-key"] = api_key
        self._max_credits = max_credits
        self._max_retries = max_retries
        self._backoff = backoff_seconds
        self.calls = 0
        self.credits = 0  # what this client was billed

    def _get(self, path: str, params: dict[str, Any]) -> dict[str, Any]:
        if self.credits >= self._max_credits:
            raise CreditBudgetReached(f"Scrape Creators credit budget for this run ({self._max_credits}) reached.")
        last_error: Exception | None = None
        for attempt in range(self._max_retries + 1):
            try:
                res = self._http.get(f"{API_URL}{path}", params=params)
            except httpx.TransportError as e:
                last_error = e
            else:
                self.calls += 1
                body = _json(res)
                self.credits += int(body.get("credits_charged") or 0)
                if res.status_code == 200 and body.get("success", True) and not body.get("errorStatus"):
                    return body
                if res.status_code == 401:
                    raise InstagramAuthError("Scrape Creators API key is invalid - check SCRAPECREATORS_API_KEY.")
                if res.status_code == 402:
                    raise InstagramAuthError("Scrape Creators account is out of credits.")
                if res.status_code == 429:
                    raise InstagramRateLimited("Scrape Creators rate limit reached.")
                if res.status_code in (403, 404) or body.get("errorStatus") in (403, 404):
                    # Private, age-restricted, unavailable or missing profile (0 credits).
                    raise InstagramAccountNotFound(body.get("message") or "profile not available")
                if res.status_code < 500:
                    raise InstagramApiError(f"Scrape Creators error {res.status_code}: {body.get('message', '')}".strip())
                last_error = InstagramApiError(f"Scrape Creators error {res.status_code}")
            if attempt < self._max_retries:
                time.sleep(self._backoff * (2**attempt))
        raise InstagramApiError(f"Scrape Creators request failed after {self._max_retries + 1} attempts: {last_error}")

    def media_page(self, username: str, after: str | None = None) -> tuple[dict[str, Any], list[dict[str, Any]], str | None]:
        """(account profile - first page only, posts newest-first in Graph shape, cursor for the next page or None)."""
        if not _USERNAME_RE.match(username):
            raise InstagramApiError(f"Invalid Instagram username: {username!r}")
        if after is not None and not _CURSOR_RE.match(after):
            raise InstagramApiError("Invalid paging cursor")
        account: dict[str, Any] = {}
        if after is None:
            profile = self._get("/v1/instagram/profile", {"handle": username, "cache_max_age": PROFILE_CACHE_MAX_AGE})
            account = parse_profile(profile)
        params = {"handle": username}
        if after:
            params["next_max_id"] = after
        page = self._get("/v2/instagram/user/posts", params)
        items = [p for p in (parse_item(i) for i in page.get("items") or []) if p is not None]
        cursor = page.get("next_max_id") if page.get("more_available") else None
        return account, items, cursor


def _json(res: httpx.Response) -> dict[str, Any]:
    try:
        body = res.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


def parse_profile(body: dict[str, Any]) -> dict[str, Any]:
    user = (body.get("data") or {}).get("user") or {}
    if not user.get("id"):
        raise InstagramAccountNotFound("profile not available")
    return {
        "id": str(user["id"]),
        "username": user.get("username"),
        "name": user.get("full_name"),
        "followers_count": (user.get("edge_followed_by") or {}).get("count"),
        "media_count": (user.get("edge_owner_to_timeline_media") or {}).get("count"),
    }


def parse_item(item: dict[str, Any]) -> dict[str, Any] | None:
    """One Scrape Creators post as a Graph API media object (see instagram_collector.parse_media)."""
    raw_id, taken_at = str(item.get("id") or item.get("pk") or ""), item.get("taken_at")
    if not raw_id or not taken_at:
        return None
    code = item.get("code")
    hidden = bool(item.get("like_and_view_counts_disabled"))
    return {
        "id": raw_id.split("_", 1)[0],  # "<post id>_<account id>" -> the post id the scraper exports use
        "caption": (item.get("caption") or {}).get("text") or "",
        "media_type": _MEDIA_TYPES.get(item.get("media_type"), "IMAGE"),
        "media_product_type": "REELS" if item.get("product_type") == "clips" else "FEED",
        "timestamp": datetime.fromtimestamp(int(taken_at), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+0000"),
        "like_count": None if hidden else item.get("like_count"),
        "comments_count": item.get("comment_count"),
        "permalink": item.get("url") or (f"https://www.instagram.com/p/{code}/" if code else None),
    }
