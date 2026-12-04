"""Instagram step of the Data Collector agent (see data_collector_agent.py).

For each tracked Instagram account (backend/channel_registry.py), read posts
newest-first through Business Discovery and store them in the same `channels` /
`videos` / `video_snapshots` tables as YouTube, with platform = "instagram".

Decision logic:
- Until an account's lookback window is backfilled, page back to the cutoff.
- An account is backfilled once its stored posts reach the cutoff, or once one run
  paged as deep as it ever will (INSTAGRAM_MAX_PAGES_PER_ACCOUNT, or the account's
  oldest post) - recorded in app_meta, so a busy account isn't re-paged every run.
- After that, only re-read the last INSTAGRAM_REFRESH_DAYS. Older posts barely
  move, and every call costs (Scrape Creators credits, Business Discovery's hourly limit).
- Posts already read are stored even when a rate limit or credit budget stops the run.
Every post read gets a snapshot, so likes/comments velocity is available.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any, Iterable

from sqlalchemy import and_, func, insert, select, update
from sqlalchemy.engine import Engine

from backend import accounts, billing, config, db
from backend.agents.instagram_client import (
    InstagramAccountNotFound,
    InstagramClient,
    InstagramRateLimited,
    parse_timestamp,
)
from backend.channel_registry import BY_ENTITY, INSTAGRAM_ACCOUNTS, DEMO_TENANT_ID
from backend.topics import classify_by_rules

logger = logging.getLogger("sada.collector.instagram")

# A tenant account's one-off backfill may page this deep to reach TENANT_TARGET_POSTS (~12 posts a page).
TENANT_BACKFILL_MAX_PAGES = 30

_CONTENT_TYPES = {"IMAGE": "image", "VIDEO": "video", "CAROUSEL_ALBUM": "carousel"}


def classify_content_type(item: dict[str, Any]) -> str:
    if item.get("media_product_type") == "REELS":
        return "short"
    return _CONTENT_TYPES.get(item.get("media_type", ""), "image")


def _int_or_none(value: Any) -> int | None:
    return int(value) if value is not None else None


def parse_media(item: dict[str, Any], channel_id: str, default_topic: str, now: datetime) -> dict[str, Any] | None:
    published = parse_timestamp(item.get("timestamp"))
    if published is None:
        return None
    caption = item.get("caption") or ""
    return {
        "video_id": item["id"],
        "platform": "instagram",
        "channel_id": channel_id,
        "title": caption,
        "url": item.get("permalink"),
        "published_at": published,
        "duration_seconds": None,
        "content_type": classify_content_type(item),
        "topic": classify_by_rules(caption, default_topic),
        "topic_source": "rule",
        "view_count": None,  # not exposed for accounts we don't own
        "like_count": _int_or_none(item.get("like_count")),  # absent when the account hides likes
        "comment_count": _int_or_none(item.get("comments_count")),
        "first_seen_at": now,
        "stats_updated_at": now,
    }


def _backfill_key(channel_id: str) -> str:
    return f"instagram_backfilled:{channel_id}"


def _mark_backfilled(engine: Engine, channel_id: str, now: datetime) -> None:
    key, value = _backfill_key(channel_id), now.isoformat(timespec="seconds")
    with engine.begin() as conn:
        if conn.execute(select(db.app_meta.c.key).where(db.app_meta.c.key == key)).first():
            conn.execute(update(db.app_meta).where(db.app_meta.c.key == key).values(value=value))
        else:
            conn.execute(insert(db.app_meta).values(key=key, value=value))


def _is_backfilled(engine: Engine, channel_id: str, cutoff: datetime) -> bool:
    with engine.connect() as conn:
        if conn.execute(select(db.app_meta.c.key).where(db.app_meta.c.key == _backfill_key(channel_id))).first():
            return True
        oldest = conn.execute(
            select(func.min(db.videos.c.published_at)).where(
                and_(db.videos.c.channel_id == channel_id, db.videos.c.platform == "instagram")
            )
        ).scalar()
    return oldest is not None and db.as_utc(oldest) <= cutoff + timedelta(days=1)


def instagram_specs(engine: Engine, tenant_ids: Iterable[str] | None = None) -> list[dict[str, Any]]:
    """The demo tenant's registry first (unless the run is for other tenants only), then the tenants' accounts."""
    owner = [] if tenant_ids is not None and DEMO_TENANT_ID not in tenant_ids else [
        accounts.spec(DEMO_TENANT_ID, e["username"], e["entity_key"], BY_ENTITY[e["entity_key"]]["name_ar"],
                      BY_ENTITY[e["entity_key"]]["default_topic"])
        for e in INSTAGRAM_ACCOUNTS
    ]
    return accounts.merge(owner + accounts.tenant_specs(engine, "instagram", tenant_ids))


def _store(engine: Engine, account: dict[str, Any], spec: dict[str, Any], rows: list[dict[str, Any]], now: datetime) -> tuple[int, int]:
    channel_row = {
        "channel_id": account["id"],
        "platform": "instagram",
        "entity_key": spec["entity_key"],
        "handle": f"@{account.get('username', '')}",
        "name_ar": spec["name_ar"],
        "title": account.get("name") or spec["name_ar"],
        "uploads_playlist_id": None,
        "subscriber_count": _int_or_none(account.get("followers_count")),
        "video_count": _int_or_none(account.get("media_count")),
        "view_count": None,
        "updated_at": now,
    }
    with engine.begin() as conn:
        accounts.store_channel(conn, channel_row, spec, now)
        if not rows:
            return 0, 0
        ids = [r["video_id"] for r in rows]
        existing = set(conn.execute(select(db.videos.c.video_id).where(db.videos.c.video_id.in_(ids))).scalars())
        db.upsert(
            conn, db.videos, rows, "video_id",
            ["title", "url", "content_type", "like_count", "comment_count", "stats_updated_at"],
        )
        conn.execute(
            insert(db.video_snapshots),
            [
                {"video_id": r["video_id"], "captured_at": now, "view_count": None,
                 "like_count": r["like_count"], "comment_count": r["comment_count"]}
                for r in rows
            ],
        )
    new = sum(1 for r in rows if r["video_id"] not in existing)
    return new, len(rows) - new


def _bill(client: Any, payer: str, credits_before: int, now: datetime) -> int:
    """Record the credits spent since `credits_before` (Scrape Creators; the Graph API is free). Returns the new total."""
    credits = getattr(client, "credits", 0)
    billing.record(payer, "scrapecreators_credits", credits - credits_before, now)
    return credits


def _over_data_quota(payer: str, read: int) -> bool:
    """Would another page pass the payer's data quota? `read`: rows held but not recorded yet."""
    left = billing.data_left(payer)
    return left is not None and left <= read


def collect(engine: Engine, client: InstagramClient, now: datetime, cutoff: datetime,
            tenant_ids: Iterable[str] | None = None) -> dict[str, Any]:
    """Collect every registered account. Per-account problems are reported, not raised. A rate limit
    or credit budget hit while paging stores the posts read so far and ends the step with an error;
    one hit on an account's first page, and auth errors, propagate so the caller can stop the step.
    Each page is billed to the account's payer; a payer at its limits stops being paged."""
    result = {"new": 0, "updated": 0, "errors": []}
    page_cost = config.COST_SCRAPECREATORS_CREDIT_USD if config.INSTAGRAM_PROVIDER == "scrapecreators" else 0.0
    for spec in instagram_specs(engine, tenant_ids):
        username, default_topic, payer = spec["username"], spec["default_topic"], spec["tenant_ids"][0]
        if not billing.can_collect(payer, page_cost):
            accounts.report_error(engine, "instagram", spec, "monthly usage cap reached")
            continue
        credits = getattr(client, "credits", 0)
        try:
            account, items, after = client.media_page(username)
        except InstagramAccountNotFound:
            msg = f"instagram @{username}: not found or not a business account"
            logger.warning(msg)
            if spec["demo"]:
                result["errors"].append(msg)
            accounts.report_error(engine, "instagram", spec, "not found, or the account is private")
            continue
        finally:
            credits = _bill(client, payer, credits, now)

        account_cutoff = accounts.history_cutoff(spec, now, cutoff)
        backfilling = not _is_backfilled(engine, account["id"], account_cutoff)
        stop_at = account_cutoff if backfilling else max(account_cutoff, now - timedelta(days=config.INSTAGRAM_REFRESH_DAYS))
        # Another tenant's backfill pages until TENANT_TARGET_POSTS (covering TENANT_MIN_LOOKBACK_DAYS) instead.
        max_pages = config.INSTAGRAM_MAX_PAGES_PER_ACCOUNT if spec["demo"] or not backfilling else TENANT_BACKFILL_MAX_PAGES
        target_reached_at = now - timedelta(days=config.TENANT_MIN_LOOKBACK_DAYS)
        rows: list[dict[str, Any]] = []
        pages = 1
        capped = False
        try:
            while True:
                reached_stop = False
                for item in items:
                    row = parse_media(item, account["id"], default_topic, now)
                    if row is None:
                        continue
                    if row["published_at"] < stop_at or (
                        backfilling and not spec["demo"] and len(rows) >= config.TENANT_TARGET_POSTS
                        and row["published_at"] < target_reached_at
                    ):
                        reached_stop = True
                        break
                    rows.append(row)
                if reached_stop or not after or pages >= max_pages:
                    break
                if not billing.can_spend(payer, page_cost) or _over_data_quota(payer, len(rows)):
                    capped = True  # keep what was read; the rest of the window waits for the next period
                    break
                try:
                    _, items, after = client.media_page(username, after)
                finally:
                    credits = _bill(client, payer, credits, now)
                pages += 1
        except InstagramRateLimited as e:
            # Keep what was already paid for, then stop the Instagram step: the next run resumes.
            new, updated = _store(engine, account, spec, rows, now)
            billing.record(payer, "data_items", new, now)
            result["new"] += new
            result["updated"] += updated
            result["errors"].append(f"instagram: {e}")
            return result

        new, updated = _store(engine, account, spec, rows, now)
        billing.record(payer, "data_items", new, now)
        if capped:
            accounts.report_error(engine, "instagram", spec, "monthly usage cap reached")
        elif backfilling:
            _mark_backfilled(engine, account["id"], now)  # as deep as it will go: cutoff, oldest post or page limit
        result["new"] += new
        result["updated"] += updated
    return result
