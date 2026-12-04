"""X step of the Data Collector agent (see data_collector_agent.py).

For each tracked X account (backend/channel_registry.py), read the account's
own posts (no reposts/replies) and store them in the same `channels` /
`videos` / `video_snapshots` tables as YouTube, with platform = "x".

X bills per post returned, so this step is built to read every post ONCE:
- Newer posts: only posts newer than the newest one stored (`since_id`), and only once they are
  POST_SETTLE_DAYS old (`end_time`): a post is never re-read, so it is read when its counts have settled.
- Older posts: until an account's stored posts reach the lookback cutoff, keep
  paging back from the oldest one stored (`until_id`). On the first run both
  are the same thing: a backfill from now back to the cutoff.
- Per run, an account reads at most X_MAX_POSTS_PER_ACCOUNT posts (newer first).
  Stored posts are never re-read, so their metrics are as of collection time.
- Every page is stored as soon as it arrives, so posts already billed are kept
  even if the credit runs out mid-account.
- Hard budget: a run reads at most X_MAX_POSTS_PER_RUN posts, and all runs
  together at most X_TOTAL_POST_BUDGET (counted from the stored X snapshots,
  one per post read). Account ids are looked up once and then reused from the
  database, since user lookups are billed too.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta
from typing import Any, Iterable

from sqlalchemy import func, insert, select
from sqlalchemy.engine import Engine

from backend import accounts, billing, config, db, tenancy
from backend.agents.x_client import ARCHIVE_MIN_PAGE, MAX_PAGE, MIN_PAGE, XClient, parse_timestamp
from backend.channel_registry import BY_ENTITY, DEMO_TENANT_ID, X_ACCOUNTS
from backend.topics import classify_by_rules

logger = logging.getLogger("sada.collector.x")

# Follower counts are re-read once a day (a billed user lookup, ~$0.01 per account).
FOLLOWER_REFRESH_EVERY = timedelta(hours=24)

# Attached media show up in entities.urls as .../status/<id>/photo/1 or .../video/1.
_MEDIA_URL_RE = re.compile(r"/status/\d+/(photo|video)/\d+$")


def classify_content_type(post: dict[str, Any]) -> str:
    kinds = [
        m.group(1)
        for u in (post.get("entities") or {}).get("urls") or []
        if (m := _MEDIA_URL_RE.search(u.get("expanded_url") or ""))
    ]
    if "video" in kinds:
        return "video"
    if len(kinds) > 1:
        return "carousel"
    if kinds or (post.get("attachments") or {}).get("media_keys"):
        return "image"
    return "text"


def _int_or_none(value: Any) -> int | None:
    return int(value) if value is not None else None


def parse_post(post: dict[str, Any], channel_id: str, username: str, default_topic: str, now: datetime) -> dict[str, Any] | None:
    published = parse_timestamp(post.get("created_at"))
    if published is None:
        return None
    text = post.get("text") or ""
    metrics = post.get("public_metrics") or {}
    return {
        "video_id": post["id"],
        "platform": "x",
        "channel_id": channel_id,
        "title": text,
        "url": f"https://x.com/{username}/status/{post['id']}",
        "published_at": published,
        "duration_seconds": None,
        "content_type": classify_content_type(post),
        "topic": classify_by_rules(text, default_topic),
        "topic_source": "rule",
        "view_count": _int_or_none(metrics.get("impression_count")),  # X "views" = impressions
        "like_count": _int_or_none(metrics.get("like_count")),
        "comment_count": _int_or_none(metrics.get("reply_count")),
        "first_seen_at": now,
        "stats_updated_at": now,
    }


def posts_read_so_far(engine: Engine) -> int:
    """The demo tenant's X posts read across all runs (X_TOTAL_POST_BUDGET). Other tenants are capped by billing."""
    with engine.connect() as conn:
        return conn.execute(
            select(func.count())
            .select_from(db.video_snapshots.join(db.videos, db.video_snapshots.c.video_id == db.videos.c.video_id))
            .where(db.videos.c.platform == "x", ~db.videos.c.channel_id.in_(accounts.not_owners()))
        ).scalar() or 0


def x_specs(engine: Engine, tenant_ids: Iterable[str] | None = None) -> list[dict[str, Any]]:
    """The demo tenant's registry first (unless the run is for other tenants only), then the tenants' accounts."""
    owner = [] if tenant_ids is not None and DEMO_TENANT_ID not in tenant_ids else [
        accounts.spec(DEMO_TENANT_ID, e["username"], e["entity_key"], BY_ENTITY[e["entity_key"]]["name_ar"],
                      BY_ENTITY[e["entity_key"]]["default_topic"])
        for e in X_ACCOUNTS
    ]
    return accounts.merge(owner + accounts.tenant_specs(engine, "x", tenant_ids))


def _stored_accounts(engine: Engine) -> dict[str, dict[str, Any]]:
    """entity_key -> stored registry channel row, so ids aren't looked up (and billed) again."""
    with engine.connect() as conn:
        return {
            r.entity_key: r._asdict()
            for r in conn.execute(
                select(db.channels).where(db.channels.c.platform == "x", tenancy.owns(db.channels.c.channel_id, DEMO_TENANT_ID))
            )
        }


def _stored_count(engine: Engine, channel_id: str) -> int:
    with engine.connect() as conn:
        return conn.execute(select(func.count()).select_from(db.videos).where(db.videos.c.channel_id == channel_id)).scalar() or 0


def _edge_post(engine: Engine, channel_id: str, newest: bool) -> tuple[str, datetime] | None:
    """(id, published_at) of the account's newest or oldest stored post."""
    order = db.videos.c.published_at.desc() if newest else db.videos.c.published_at.asc()
    with engine.connect() as conn:
        row = conn.execute(
            select(db.videos.c.video_id, db.videos.c.published_at)
            .where(db.videos.c.channel_id == channel_id)
            .order_by(order)
            .limit(1)
        ).first()
    return (row.video_id, db.as_utc(row.published_at)) if row else None


def _store_channel(engine: Engine, user: dict[str, Any], spec: dict[str, Any], now: datetime) -> None:
    metrics = user.get("public_metrics") or {}
    row = {
        "channel_id": user["id"],
        "platform": "x",
        "entity_key": spec["entity_key"],
        "handle": f"@{user['username']}",
        "name_ar": spec["name_ar"],
        "title": user.get("name") or spec["name_ar"],
        "uploads_playlist_id": None,
        "subscriber_count": _int_or_none(metrics.get("followers_count")),
        "video_count": _int_or_none(metrics.get("tweet_count")),
        "view_count": None,
        "updated_at": now,
    }
    with engine.begin() as conn:
        accounts.store_channel(conn, row, spec, now)


def _channel_row(engine: Engine, channel_id: str | None) -> dict[str, Any] | None:
    if not channel_id:
        return None
    with engine.connect() as conn:
        row = conn.execute(select(db.channels).where(db.channels.c.channel_id == channel_id)).first()
    return row._asdict() if row else None


def _store_posts(engine: Engine, rows: list[dict[str, Any]], now: datetime) -> tuple[int, int]:
    if not rows:
        return 0, 0
    with engine.begin() as conn:
        ids = [r["video_id"] for r in rows]
        existing = set(conn.execute(select(db.videos.c.video_id).where(db.videos.c.video_id.in_(ids))).scalars())
        db.upsert(
            conn, db.videos, rows, "video_id",
            ["title", "url", "content_type", "view_count", "like_count", "comment_count", "stats_updated_at"],
        )
        conn.execute(
            insert(db.video_snapshots),
            [
                {"video_id": r["video_id"], "captured_at": now, "view_count": r["view_count"],
                 "like_count": r["like_count"], "comment_count": r["comment_count"]}
                for r in rows
            ],
        )
    new = sum(1 for r in rows if r["video_id"] not in existing)
    return new, len(rows) - new


def collect(engine: Engine, client: XClient, now: datetime, cutoff: datetime, result: dict[str, Any] | None = None,
            tenant_ids: Iterable[str] | None = None) -> dict[str, Any]:
    """Collect every registered account within the post budget. Per-account problems are
    reported, not raised; auth and rate-limit errors propagate so the caller stops the X step.
    Pass `result` to keep the counts of posts stored before such an error.

    Every post and lookup is billed to the account's payer. The demo tenant reads within X_TOTAL_POST_BUDGET;
    every other tenant within what its monthly cap still pays for (billing.units_left)."""
    result = result if result is not None else {}
    result.update({"new": 0, "updated": 0, "errors": []})
    specs = x_specs(engine, tenant_ids)
    remaining = config.X_MAX_POSTS_PER_RUN  # this run, every tenant together
    allowance: dict[str, int | None] = {}  # posts each payer may still read; None = no limit

    def allowed(payer: str) -> int | None:
        if payer not in allowance:
            allowance[payer] = (config.X_TOTAL_POST_BUDGET - posts_read_so_far(engine) if payer == DEMO_TENANT_ID
                                else billing.units_left(payer, "x_posts"))
        return allowance[payer]

    if any(s["demo"] for s in specs) and allowed(DEMO_TENANT_ID) < MIN_PAGE:
        result["errors"].append(f"x: total post budget reached (X_TOTAL_POST_BUDGET={config.X_TOTAL_POST_BUDGET}) - nothing read")
        specs = [s for s in specs if not s["demo"]]
    all_specs = specs
    capped: set[str] = set()  # payers whose monthly cap stopped their reading this run
    for s in specs:
        left = allowed(s["tenant_ids"][0])
        if s["tenant_ids"][0] != DEMO_TENANT_ID and left is not None and left < MIN_PAGE:
            capped.add(s["tenant_ids"][0])
    specs = [s for s in specs if s["tenant_ids"][0] not in capped]

    def report_capped() -> None:
        for s in all_specs:
            if s["tenant_ids"][0] in capped:
                accounts.report_error(engine, "x", s, "monthly usage cap reached")

    if remaining < MIN_PAGE or not specs:
        report_capped()
        return result

    owner_stored = _stored_accounts(engine)
    stored = [owner_stored.get(s["entity_key"]) if s["demo"] else _channel_row(engine, s["channel_id"]) for s in specs]
    to_lookup = [
        s["username"] for s, row in zip(specs, stored)
        if row is None or row["updated_at"] is None or db.as_utc(row["updated_at"]) < now - FOLLOWER_REFRESH_EVERY
    ]
    looked_up: dict[str, dict[str, Any]] = {}
    if to_lookup:
        by_name = {s["username"].lower(): s for s in specs}
        looked_up, missing = client.users_by_username(to_lookup)
        for username in looked_up:  # billed per user returned
            billing.record(by_name[username]["tenant_ids"][0], "x_users", 1, now)
        for username in missing:
            msg = f"x @{username}: account not found"
            logger.warning(msg)
            if by_name[username.lower()]["demo"]:
                result["errors"].append(msg)
            accounts.report_error(engine, "x", by_name[username.lower()], "account not found")

    targets: list[tuple[str, str, str, str]] = []  # (channel_id, username, default_topic, payer)
    spec_of: dict[str, dict[str, Any]] = {}
    for s, row in zip(specs, stored):
        payer = s["tenant_ids"][0]
        if (user := looked_up.get(s["username"].lower())) is not None:
            _store_channel(engine, user, s, now)  # new account, or its daily follower refresh
            targets.append((user["id"], user["username"], s["default_topic"], payer))
        elif row is not None:
            targets.append((row["channel_id"], row["handle"].lstrip("@"), s["default_topic"], payer))
        else:
            continue  # not found - already reported
        spec_of[targets[-1][0]] = s

    # Per account: how far back (the demo tenant: the run's cutoff; others: TENANT_MAX_LOOKBACK_DAYS), how many posts
    # one run may read, and - for other tenants - how many more the backfill still needs to reach
    # TENANT_TARGET_POSTS. On X the count alone decides: no minimum span, every post is billed.
    since = {cid: accounts.history_cutoff(s, now, cutoff) for cid, s in spec_of.items()}
    per_run = {cid: config.X_MAX_POSTS_PER_ACCOUNT if s["demo"] else config.TENANT_X_MAX_POSTS_PER_ACCOUNT
               for cid, s in spec_of.items()}
    needed = {cid: None if s["demo"] else max(config.TENANT_TARGET_POSTS - _stored_count(engine, cid), 0)
              for cid, s in spec_of.items()}

    read: dict[str, int] = {}
    # Each post is read once (billed per read) and never again: only once its engagement has settled.
    settled = now - timedelta(days=config.POST_SETTLE_DAYS)

    def read_page(account: tuple[str, str, str, str], window: dict[str, Any], token: str | None) -> tuple[list[dict[str, Any]], str | None]:
        """One page (timeline, or full-archive search when `window` has "archive") within the
        account's, the payer's and the run's caps; stored and billed as soon as it arrives."""
        nonlocal remaining
        channel_id, username, default_topic, payer = account
        archive = window.get("archive", False)
        backfilling = "start_time" in window  # pass 1 (since_id) always reads what's new
        window = {k: v for k, v in window.items() if k != "archive"}
        left = allowed(payer)
        cap = min(MAX_PAGE, per_run[channel_id] - read.get(channel_id, 0), remaining, MAX_PAGE if left is None else left)
        if backfilling and needed[channel_id] is not None:
            cap = min(cap, needed[channel_id])
        if cap < (ARCHIVE_MIN_PAGE if archive else MIN_PAGE):
            if left is not None and left < (ARCHIVE_MIN_PAGE if archive else MIN_PAGE):
                capped.add(payer)  # The demo tenant: X_TOTAL_POST_BUDGET; another tenant: its monthly cap
            return [], None
        if archive:
            posts, token = client.archive_posts(username, cap, pagination_token=token, **window)
        else:
            posts, token = client.user_posts(channel_id, cap, pagination_token=token, **window)
        read[channel_id] = read.get(channel_id, 0) + len(posts)
        remaining -= len(posts)
        if needed[channel_id] is not None:
            needed[channel_id] = max(needed[channel_id] - len(posts), 0)
        if left is not None:
            allowance[payer] = left - len(posts)
        billing.record(payer, "x_posts", len(posts), now)
        rows = [r for p in posts if (r := parse_post(p, channel_id, username, default_topic, now)) is not None]
        new, updated = _store_posts(engine, rows, now)
        result["new"] += new
        result["updated"] += updated
        return rows, (token if posts else None)

    # Pass 1 - what's new since the last run, for every account first, so "now" stays fresh everywhere.
    backfill: list[dict[str, Any]] = []
    skipped = False
    for account in targets:
        newest = _edge_post(engine, account[0], newest=True)
        start = since[account[0]]
        if newest is None:
            backfill.append({"edge": settled, "account": account, "window": {"start_time": start, "end_time": settled}, "token": None})
            continue  # first run: the backfill below reads now -> cutoff
        if remaining < MIN_PAGE:
            skipped = True
            break
        token: str | None = None
        while True:
            _, token = read_page(account, {"since_id": newest[0], "end_time": settled}, token)
            if not token:
                break
        oldest = _edge_post(engine, account[0], newest=False)
        if oldest[1] > start + timedelta(days=1) and needed[account[0]] != 0:
            backfill.append({"edge": oldest[1], "account": account,
                             "window": {"until_id": oldest[0], "start_time": start}, "token": None})

    # Pass 2 - backfill toward the cutoff one page at a time, always for the account whose history
    # is currently shortest, so a limited budget evens out how far back the accounts reach.
    while backfill:
        if remaining < MIN_PAGE:
            skipped = True
            break
        item = max(backfill, key=lambda b: b["edge"])
        rows, item["token"] = read_page(item["account"], item["window"], item["token"])
        if rows:
            item["edge"] = min(r["published_at"] for r in rows)
        if item["token"]:
            continue
        cid = item["account"][0]
        cap_left = per_run[cid] - read.get(cid, 0) >= ARCHIVE_MIN_PAGE and (needed[cid] is None or needed[cid] >= ARCHIVE_MIN_PAGE)
        if not item["window"].get("archive") and cap_left and item["edge"] > since[cid] + timedelta(days=1):
            # The timeline ended before the cutoff: it only reaches the latest ~3,200 tweets.
            # Continue from the oldest post stored so far through full-archive search.
            item["window"] = {"start_time": since[cid], "end_time": min(item["edge"], settled), "archive": True}
            continue
        backfill.remove(item)  # window complete, or the account's cap reached

    if skipped or DEMO_TENANT_ID in capped:
        result["errors"].append("x: post budget reached (X_MAX_POSTS_PER_RUN / X_TOTAL_POST_BUDGET) - remaining backfill waits for the next run")
    capped.discard(DEMO_TENANT_ID)
    report_capped()
    return result
