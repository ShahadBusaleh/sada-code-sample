"""Audience step of the Data Collector agent: what the audience says about the broadcaster's posts.

- YouTube: the most relevant top-level comments (one commentThreads call = 1 quota
  unit, up to 100 comments) for the most-viewed videos published 1-7 days ago.
- X: other people's replies to the most-seen the broadcaster's posts published 12h-6.5d ago
  (X's recent search only reaches 7 days back). Billed per reply like posts, so
  X_REPLY_BUDGET is a hard cap across all runs, counted from stored replies.

Each post is read once. Only the comment text, time and like count are stored -
no author name, handle or id - so the analysis is about the audience as a whole,
never about individuals. Classification happens later in audience_agent.py.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta
from typing import Any, Iterable

from sqlalchemy import exists, func, select
from sqlalchemy.engine import Engine

from backend import accounts, billing, config, db
from backend.agents.x_client import XClient
from backend.agents.x_client import parse_timestamp as parse_x_timestamp
from backend.agents.youtube_client import CommentsDisabled, YouTubeClient, top_comments
from backend.channel_registry import DEMO_TENANT_ID

logger = logging.getLogger("sada.collector.audience")

# @handles identify people (the reply-to prefix on X names everyone in the thread), and
# links carry no opinion - both are removed before anything is stored.
_MENTION_RE = re.compile(r"@[\w.\-]+")
_URL_RE = re.compile(r"https?://\S+")

# A tenant's newly added YouTube channel: comments of this many of its most-viewed posts, once (1 unit each).
TENANT_COMMENT_BACKFILL_POSTS = 10


def clean_text(text: str) -> str:
    return " ".join(_URL_RE.sub(" ", _MENTION_RE.sub(" ", text or "")).split())


def _parse_youtube_ts(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value.replace("Z", "+00:00")) if value else None


def _candidates(engine: Engine, platform: str, newest: datetime, oldest: datetime, per_account: int,
                tenant_ids: Iterable[str] | None = None) -> list[dict[str, Any]]:
    """Each account's most-viewed posts in [oldest, newest] that have comments and none collected yet
    (only `tenant_ids`' accounts, when given).

    Picked per account so one high-volume channel can't take the whole budget."""
    v, c, a = db.videos.c, db.channels.c, db.audience_comments.c
    stmt = (
        select(v.video_id, v.view_count, c.handle, c.channel_id)
        .join(db.channels, v.channel_id == c.channel_id)
        .where(v.platform == platform, v.published_at >= oldest, v.published_at <= newest)
        .where(func.coalesce(v.comment_count, 0) > 0)
        .where(~exists().where(a.video_id == v.video_id))
        .order_by(func.coalesce(v.view_count, 0).desc())
    )
    if tenant_ids is not None:
        t = db.tenant_channels.c
        stmt = stmt.where(v.channel_id.in_(select(t.channel_id).where(t.tenant_id.in_(list(tenant_ids)))))
    taken: dict[str, int] = {}
    out = []
    with engine.connect() as conn:
        for r in conn.execute(stmt):
            if taken.get(r.channel_id, 0) < per_account:
                taken[r.channel_id] = taken.get(r.channel_id, 0) + 1
                out.append(r._asdict())
    # Interleave accounts (best post of each, then second best, ...) so a budget cut stays fair.
    rank: dict[str, int] = {}
    keyed = []
    for r in out:
        rank[r["channel_id"]] = rank.get(r["channel_id"], 0) + 1
        keyed.append((rank[r["channel_id"]], -(r["view_count"] or 0), r))
    return [r for *_, r in sorted(keyed, key=lambda k: (k[0], k[1]))]


def _store(engine: Engine, rows: list[dict[str, Any]]) -> int:
    rows = [{**r, "text": clean_text(r["text"])} for r in rows]
    rows = [r for r in rows if r["text"] and r["published_at"] is not None]  # mention/link-only: nothing said
    if not rows:
        return 0
    with engine.begin() as conn:
        db.upsert(conn, db.audience_comments, rows, "comment_id", ["like_count"])
    return len(rows)


def _history_candidates(engine: Engine, platform: str, now: datetime, per_account: int,
                        tenant_ids: Iterable[str] | None = None) -> list[dict[str, Any]]:
    """Another tenant's accounts with no comments collected yet: their most-viewed posts of the past
    180 days, once - so a new tenant's audience page isn't empty until its next posts age a day."""
    t, v, a = db.tenant_channels.c, db.videos.c, db.audience_comments.c
    stmt = select(t.channel_id).distinct().where(t.tenant_id != DEMO_TENANT_ID, ~t.channel_id.in_(
        select(v.channel_id).join(db.audience_comments, a.video_id == v.video_id)))
    if tenant_ids is not None:
        stmt = stmt.where(t.tenant_id.in_(list(tenant_ids)))
    with engine.connect() as conn:
        channel_ids = set(conn.execute(stmt).scalars())
    if not channel_ids:
        return []
    picked = _candidates(engine, platform, now - timedelta(days=1), now - timedelta(days=180), per_account, tenant_ids)
    return [p for p in picked if p["channel_id"] in channel_ids]


def collect_youtube(engine: Engine, client: YouTubeClient, now: datetime, tenant_ids: Iterable[str] | None = None) -> int:
    """Returns comments stored. QuotaExceeded propagates so the caller ends the YouTube step."""
    stored = 0
    posts = _candidates(engine, "youtube", now - timedelta(days=1), now - timedelta(days=7), config.AUDIENCE_YT_VIDEOS_PER_RUN, tenant_ids)
    recent = {p["video_id"] for p in posts}
    posts += [p for p in _history_candidates(engine, "youtube", now, TENANT_COMMENT_BACKFILL_POSTS, tenant_ids)
              if p["video_id"] not in recent]
    with engine.connect() as conn:
        payer = accounts.payers(conn, {p["channel_id"] for p in posts})
    for post in posts:
        p = payer.get(post["channel_id"], DEMO_TENANT_ID)
        left = billing.data_left(p)
        if left == 0:
            continue
        before = client.units_used
        try:
            comments = top_comments(client, post["video_id"], min(config.AUDIENCE_YT_COMMENTS_PER_VIDEO, left or config.AUDIENCE_YT_COMMENTS_PER_VIDEO))
        except CommentsDisabled:
            continue
        finally:
            billing.record(p, "youtube_units", client.units_used - before, now)
        billing.record(p, "data_items", len(comments), now)
        stored += _store(engine, [
            {"comment_id": f"yt:{c['comment_id']}", "platform": "youtube", "video_id": post["video_id"],
             "text": c["text"], "published_at": _parse_youtube_ts(c["published_at"]),
             "like_count": c["like_count"], "collected_at": now}
            for c in comments
        ])
    return stored


def replies_read_so_far(engine: Engine) -> int:
    """Replies read on the demo tenant's posts across all runs (X_REPLY_BUDGET). Other tenants are capped by billing."""
    a, v = db.audience_comments.c, db.videos.c
    with engine.connect() as conn:
        return conn.execute(
            select(func.count()).select_from(db.audience_comments.join(db.videos, a.video_id == v.video_id))
            .where(a.platform == "x", ~v.channel_id.in_(accounts.not_owners()))
        ).scalar() or 0


def collect_x(engine: Engine, client: XClient, now: datetime, tenant_ids: Iterable[str] | None = None) -> dict[str, Any]:
    """Returns {"stored": n, "errors": [...]}. Auth/credit errors propagate (pages already stored are kept).
    Replies are billed like posts to the post's payer; another tenant's stop at its monthly cap."""
    result: dict[str, Any] = {"stored": 0, "errors": []}
    if config.X_REPLY_BUDGET <= 0:
        return result
    posts = _candidates(engine, "x", now - timedelta(hours=12), now - timedelta(days=6, hours=12), config.AUDIENCE_X_POSTS_PER_RUN, tenant_ids)
    with engine.connect() as conn:
        payer = accounts.payers(conn, {p["channel_id"] for p in posts})
    # Replies each payer may still read: the demo tenant within X_REPLY_BUDGET, the others within their cap (None = no limit).
    allowance: dict[str, int | None] = {}
    for post in posts:
        p = payer.get(post["channel_id"], DEMO_TENANT_ID)
        if p not in allowance:
            allowance[p] = (config.X_REPLY_BUDGET - replies_read_so_far(engine) if p == DEMO_TENANT_ID
                            else billing.units_left(p, "x_posts"))
    if posts and all(left is not None and left < 10 for left in allowance.values()):  # recent search returns at least 10 per call
        if DEMO_TENANT_ID in allowance:
            result["errors"].append(f"x replies: budget reached (X_REPLY_BUDGET={config.X_REPLY_BUDGET})")
        return result
    for post in posts:
        p = payer.get(post["channel_id"], DEMO_TENANT_ID)
        left = allowance[p]
        if left is not None and left < 10:
            if p == DEMO_TENANT_ID and "x replies: budget reached mid-run" not in result["errors"]:
                result["errors"].append("x replies: budget reached mid-run")
            continue
        replies = client.replies(post["video_id"], post["handle"].lstrip("@"), min(config.X_REPLIES_PER_POST, left or config.X_REPLIES_PER_POST))
        if left is not None:
            allowance[p] = left - len(replies)
        billing.record(p, "x_posts", len(replies), now)
        result["stored"] += _store(engine, [
            {"comment_id": f"x:{r['id']}", "platform": "x", "video_id": post["video_id"], "text": r.get("text") or "",
             "published_at": parse_x_timestamp(r.get("created_at")),
             "like_count": (r.get("public_metrics") or {}).get("like_count"), "collected_at": now}
            for r in replies
        ])
    return result
