"""The accounts each tenant tracks, added by username - and the list the collectors work through.

Flow: a tenant adds "@name" on a platform (POST /api/accounts). The account is looked up once
on that platform (billed to the tenant), its channel row is stored and linked to the tenant, and
the next collector run backfills its posts. The demo tenant's accounts stay in backend/channel_registry.py.

A collector asks for `specs()`: one entry per account to collect, the demo tenant's first. An account two
tenants track is collected once and billed to the first of them (`tenant_ids[0]`); a tenant
without an active subscription, or at its data limit (billing.can_collect), is left out for now.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any, Callable, Iterable

from sqlalchemy import and_, delete, func, insert, select, update
from sqlalchemy.engine import Connection, Engine

from backend import billing, config, db, tenancy
from backend.channel_registry import DEMO_TENANT_ID

PLATFORMS = ("youtube", "instagram", "x")

_USERNAME_RE = {
    "x": re.compile(r"^[a-z0-9_]{1,15}$"),
    "instagram": re.compile(r"^[a-z0-9._]{1,30}$"),
    "youtube": re.compile(r"^[a-z0-9._-]{3,30}$"),
}
_PROFILE_URL_RE = re.compile(
    r"^(?:https?://)?(?:www\.|m\.|mobile\.)?(?:x\.com|twitter\.com|instagram\.com|youtube\.com)/([^/?#]+)", re.I
)


class AccountError(ValueError):
    """`code`: managed | invalid | duplicate | no_subscription | limit | not_found | unavailable | budget."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def normalize(platform: str, raw: str) -> str:
    """"@Name", "name" or a profile link -> "name" (lowercase). Raises AccountError("invalid")."""
    if platform not in PLATFORMS:
        raise AccountError("invalid", f"Unknown platform {platform!r}.")
    value = (raw or "").strip()
    if m := _PROFILE_URL_RE.match(value):
        value = m.group(1)
    value = value.lstrip("@").lower()
    if not _USERNAME_RE[platform].match(value):
        hint = " Use the channel's @handle." if platform == "youtube" else ""
        raise AccountError("invalid", f"{raw!r} is not a valid {platform} username.{hint}")
    return value


def entity_key_for(username: str) -> str:
    """Same username on several platforms -> one brand, as the demo tenant's entity_keys group its channels."""
    return re.sub(r"[^a-z0-9_]", "_", username)[:40]


def spec(tenant_id: str, username: str, entity_key: str, name_ar: str, default_topic: str,
         channel_id: str | None = None) -> dict[str, Any]:
    """`username` without "@" (YouTube: the handle); `handle` is how it's displayed and looked up."""
    username = username.lstrip("@")
    return {"tenant_id": tenant_id, "tenant_ids": [tenant_id], "username": username, "handle": f"@{username}",
            "entity_key": entity_key, "name_ar": name_ar, "default_topic": default_topic,
            "channel_id": channel_id, "demo": tenant_id == DEMO_TENANT_ID}


OWNER_NAME_AR = "شبكة صدى الإعلامية"


def owner_ar(tenant_id: str | None = None) -> str:
    """Who the posts belong to, for the LLM prompts: the broadcaster by name, another tenant by its own name."""
    tenant_id = tenant_id or tenancy.current()
    if tenant_id == DEMO_TENANT_ID:
        return OWNER_NAME_AR
    with db.get_engine().connect() as conn:
        name = conn.execute(select(db.tenants.c.name_ar).where(db.tenants.c.tenant_id == tenant_id)).scalar()
    return f"«{name}»" if name else "صاحب الحساب"


def for_owner(tenant_id: str | None = None) -> str:
    """"لشبكة صدى الإعلامية" or "لحساب «...»" - as in "أنت محلل أداء محتوى ..."."""
    owner = owner_ar(tenant_id)
    return f"ل{owner}" if owner == OWNER_NAME_AR else f"لحساب {owner}"


def owner_short(tenant_id: str | None = None) -> str:
    """The same in a few words, inside a sentence: "الشبكة" or "الحساب"."""
    return "الشبكة" if (tenant_id or tenancy.current()) == DEMO_TENANT_ID else "الحساب"


def history_cutoff(s: dict[str, Any], now: datetime, owner_cutoff: datetime) -> datetime:
    """The oldest post worth collecting for an account: the demo tenant's window, or TENANT_MAX_LOOKBACK_DAYS."""
    return owner_cutoff if s["demo"] else now - timedelta(days=config.TENANT_MAX_LOOKBACK_DAYS)


def history_complete(s: dict[str, Any], stored: int, oldest: datetime | None, cutoff: datetime, now: datetime,
                     min_days: bool = True) -> bool:
    """Has a tenant account's history gone back far enough? Its oldest stored post reached the cutoff, or it
    holds TENANT_TARGET_POSTS posts reaching back TENANT_MIN_LOOKBACK_DAYS (`min_days=False`: X, the count
    alone). The demo tenant's accounts keep their own rules - this is False for them."""
    if s["demo"] or oldest is None:
        return False
    oldest = db.as_utc(oldest)
    if oldest <= cutoff + timedelta(days=1):
        return True
    return stored >= config.TENANT_TARGET_POSTS and (
        not min_days or oldest <= now - timedelta(days=config.TENANT_MIN_LOOKBACK_DAYS))


def history_days(tenant_id: str | None = None) -> int:
    """How far back the tenant's posts reach, for "everything collected" in the analyses."""
    tenant_id = tenant_id or tenancy.current()
    return config.COLLECTOR_LOOKBACK_DAYS if tenant_id == DEMO_TENANT_ID else max(
        config.COLLECTOR_LOOKBACK_DAYS, config.TENANT_MAX_LOOKBACK_DAYS)


def tenant_specs(engine: Engine, platform: str, tenant_ids: Iterable[str] | None = None) -> list[dict[str, Any]]:
    """Active tenants' accounts on `platform` (not the demo tenant's), leaving out tenants that may not collect now."""
    a, t = db.tenant_accounts.c, db.tenants.c
    stmt = (
        select(db.tenant_accounts)
        .join(db.tenants, a.tenant_id == t.tenant_id)
        .where(a.platform == platform, t.status == "active", a.tenant_id != DEMO_TENANT_ID)
        .order_by(a.created_at, a.id)
    )
    if tenant_ids is not None:
        stmt = stmt.where(a.tenant_id.in_(list(tenant_ids)))
    with engine.connect() as conn:
        rows = conn.execute(stmt).mappings().all()
    allowed: dict[str, bool] = {}
    out = []
    for r in rows:
        if r["tenant_id"] not in allowed:
            allowed[r["tenant_id"]] = billing.can_collect(r["tenant_id"])
        if allowed[r["tenant_id"]]:
            out.append(spec(r["tenant_id"], r["username"], r["entity_key"], r["name_ar"], r["default_topic"], r["channel_id"]))
    return out


def merge(specs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One entry per account (usernames are case-insensitive); later tenants join the first one's entry."""
    by_name: dict[str, dict[str, Any]] = {}
    for s in specs:
        first = by_name.get(s["username"].lower())
        if first is None:
            by_name[s["username"].lower()] = {**s, "tenant_ids": list(s["tenant_ids"])}
        else:
            first["tenant_ids"] += [t for t in s["tenant_ids"] if t not in first["tenant_ids"]]
            first["channel_id"] = first["channel_id"] or s["channel_id"]
    return list(by_name.values())


def store_channel(conn: Connection, row: dict[str, Any], s: dict[str, Any], now: datetime) -> None:
    """Upsert an account's channel row and link it to every tenant tracking it.

    entity_key and name_ar are a tenant's own names: the demo tenant's registry sets them, another tenant's
    only names a channel nobody stored before - it never renames one the demo tenant (or another tenant) tracks."""
    update_cols = [c for c in row if c != "channel_id" and (s["demo"] or c not in ("entity_key", "name_ar"))]
    db.upsert(conn, db.channels, [row], "channel_id", update_cols)
    for tenant_id in s["tenant_ids"]:
        db.link_channels(conn, tenant_id, [row["channel_id"]], now)
    others = [t for t in s["tenant_ids"] if t != DEMO_TENANT_ID]
    if others:
        a = db.tenant_accounts.c
        conn.execute(
            update(db.tenant_accounts)
            .where(a.tenant_id.in_(others), a.platform == row["platform"], func.lower(a.username) == s["username"].lower())
            .values(channel_id=row["channel_id"], last_error=None)
        )
    db.record_followers(conn, [row], now)


def report_error(bind: Engine | Connection, platform: str, s: dict[str, Any], message: str) -> None:
    """Show a tenant why its account wasn't collected (the demo tenant's errors stay in the collector run).
    Pass the open connection when inside a transaction (SQLite allows one writer)."""
    others = [t for t in s["tenant_ids"] if t != DEMO_TENANT_ID]
    if not others:
        return
    if isinstance(bind, Engine):
        with bind.begin() as conn:
            return report_error(conn, platform, s, message)
    a = db.tenant_accounts.c
    bind.execute(
        update(db.tenant_accounts)
        .where(a.tenant_id.in_(others), a.platform == platform, func.lower(a.username) == s["username"].lower())
        .values(last_error=message[:300])
    )


def not_owners():
    """Subquery: channels other tenants track and the demo tenant doesn't - they don't count against the demo tenant's X budgets."""
    t = db.tenant_channels.c
    owner = select(t.channel_id).where(t.tenant_id == DEMO_TENANT_ID)
    return select(t.channel_id).where(t.tenant_id != DEMO_TENANT_ID, ~t.channel_id.in_(owner))


def payers(conn: Connection, channel_ids: Iterable[str]) -> dict[str, str]:
    """channel_id -> the tenant its collection is billed to: the demo tenant when the demo tenant tracks it, else the first to add it."""
    t = db.tenant_channels.c
    out: dict[str, tuple[bool, datetime, str]] = {}
    for channel_id, tenant_id, added_at in conn.execute(
        select(t.channel_id, t.tenant_id, t.added_at).where(t.channel_id.in_(list(channel_ids)))
    ):
        key = (tenant_id != DEMO_TENANT_ID, db.as_utc(added_at), tenant_id)
        if channel_id not in out or key < out[channel_id]:
            out[channel_id] = key
    return {c: k[2] for c, k in out.items()}


# --- Adding and removing accounts (the API) -------------------------------------------------


Lookup = Callable[[str, str, str], dict[str, Any]]


def _int_or_none(value: Any) -> int | None:
    return int(value) if value is not None else None


def lookup_live(tenant_id: str, platform: str, username: str) -> dict[str, Any]:
    """Find the account on its platform and return its channel row (without the tenant's names).
    The lookup is billed to the tenant. Raises AccountError("not_found" | "unavailable")."""
    now = db.utcnow()
    if platform == "youtube":
        if not config.YOUTUBE_API_KEY:
            raise AccountError("unavailable", "YouTube collection is not configured (YOUTUBE_API_KEY).")
        from backend.agents.youtube_client import YouTubeClient

        client = YouTubeClient(config.YOUTUBE_API_KEY)
        try:
            item = client.channel_by_handle(f"@{username}")
        finally:
            billing.record(tenant_id, "youtube_units", client.units_used)
        if item is None:
            raise AccountError("not_found", f"No YouTube channel @{username}.")
        stats = item.get("statistics", {})
        return {"channel_id": item["id"], "platform": "youtube", "handle": f"@{username}",
                "title": item["snippet"]["title"],
                "uploads_playlist_id": item["contentDetails"]["relatedPlaylists"]["uploads"],
                "subscriber_count": _int_or_none(stats.get("subscriberCount")),
                "video_count": _int_or_none(stats.get("videoCount")),
                "view_count": _int_or_none(stats.get("viewCount")), "updated_at": now}
    if platform == "x":
        if not config.X_ENABLED:
            raise AccountError("unavailable", "X collection is not configured (X_BEARER_TOKEN).")
        from backend.agents.x_client import XClient

        client = XClient(config.X_BEARER_TOKEN)
        try:
            found, _ = client.users_by_username([username])
        finally:
            billing.record(tenant_id, "x_users", client.users_read)
        user = found.get(username.lower())
        if user is None:
            raise AccountError("not_found", f"No X account @{username}.")
        metrics = user.get("public_metrics") or {}
        return {"channel_id": user["id"], "platform": "x", "handle": f"@{user['username']}",
                "title": user.get("name"), "uploads_playlist_id": None,
                "subscriber_count": _int_or_none(metrics.get("followers_count")),
                "video_count": _int_or_none(metrics.get("tweet_count")), "view_count": None, "updated_at": now}
    if not config.INSTAGRAM_ENABLED:
        raise AccountError("unavailable", "Instagram collection is not configured (SCRAPECREATORS_API_KEY).")
    from backend.agents.instagram_client import InstagramAccountNotFound, InstagramClient
    from backend.agents.scrapecreators_client import ScrapeCreatorsInstagramClient

    if config.INSTAGRAM_PROVIDER == "scrapecreators":
        client = ScrapeCreatorsInstagramClient(config.SCRAPECREATORS_API_KEY, 5)
    else:
        client = InstagramClient(config.META_ACCESS_TOKEN, config.INSTAGRAM_BUSINESS_ACCOUNT_ID, config.META_GRAPH_API_VERSION)
    try:
        account, _, _ = client.media_page(username)
    except InstagramAccountNotFound:
        raise AccountError("not_found", f"No public Instagram account @{username} (private accounts can't be read).")
    finally:
        billing.record(tenant_id, "scrapecreators_credits", getattr(client, "credits", 0))
    return {"channel_id": account["id"], "platform": "instagram", "handle": f"@{account.get('username') or username}",
            "title": account.get("name"), "uploads_playlist_id": None,
            "subscriber_count": _int_or_none(account.get("followers_count")),
            "video_count": _int_or_none(account.get("media_count")), "view_count": None, "updated_at": now}


def add(tenant_id: str, platform: str, raw_username: str, name_ar: str | None = None,
        default_topic: str = "other", lookup: Lookup | None = None) -> dict[str, Any]:
    """Look the account up (lookup_live unless given), store it and link it to the tenant.
    Returns the account as list_accounts() does."""
    if tenant_id == DEMO_TENANT_ID:
        raise AccountError("managed", "The demo tenant's accounts are managed in backend/channel_registry.py.")
    username = normalize(platform, raw_username)
    a = db.tenant_accounts.c
    engine = db.get_engine()
    with engine.connect() as conn:
        if conn.execute(select(a.id).where(a.tenant_id == tenant_id, a.platform == platform, a.username == username)).first():
            raise AccountError("duplicate", f"@{username} is already added on {platform}.")
        count = conn.execute(select(func.count()).select_from(db.tenant_accounts).where(a.tenant_id == tenant_id)).scalar()
    if not billing.has_access(tenant_id):
        raise AccountError("no_subscription", "Subscribe to a plan to add accounts.")
    limit = billing.max_accounts(tenant_id)
    if limit is not None and count >= limit:
        raise AccountError("limit", f"Your plan allows {limit} accounts. Upgrade to add more.")
    if not billing.can_collect(tenant_id):
        raise AccountError("budget", "This period's data limit is reached.")

    row = (lookup or lookup_live)(tenant_id, platform, username)
    name_ar = (name_ar or "").strip()[:200] or row.get("title") or f"@{username}"
    now = db.utcnow()
    s = spec(tenant_id, username, entity_key_for(username), name_ar, default_topic, row["channel_id"])
    with engine.begin() as conn:
        store_channel(conn, {**row, "entity_key": s["entity_key"], "name_ar": name_ar}, s, now)  # first: the account references it
        conn.execute(insert(db.tenant_accounts).values(
            tenant_id=tenant_id, platform=platform, username=username, entity_key=s["entity_key"], name_ar=name_ar,
            default_topic=default_topic, channel_id=row["channel_id"], created_at=now,
        ))
    _clear_caches()
    return next(x for x in list_accounts(tenant_id)["accounts"] if x["platform"] == platform and x["username"] == username)


def remove(tenant_id: str, account_id: int) -> bool:
    """Stop tracking an account: its posts leave the tenant's dashboard (they stay stored for others)."""
    a = db.tenant_accounts.c
    with db.get_engine().begin() as conn:
        row = conn.execute(select(db.tenant_accounts).where(a.id == account_id, a.tenant_id == tenant_id)).mappings().first()
        if row is None:
            return False
        conn.execute(delete(db.tenant_accounts).where(a.id == account_id))
        if row["channel_id"]:
            t = db.tenant_channels.c
            conn.execute(delete(db.tenant_channels).where(and_(t.tenant_id == tenant_id, t.channel_id == row["channel_id"])))
    _clear_caches()
    return True


def list_accounts(tenant_id: str | None = None) -> dict[str, Any]:
    """The tenant's accounts with what was collected so far. The demo tenant's come from the registry (read-only)."""
    tenant_id = tenant_id or tenancy.current()
    c, v = db.channels.c, db.videos.c
    posts = select(v.channel_id, func.count().label("n"), func.max(v.first_seen_at).label("last")).group_by(v.channel_id).subquery()
    with db.get_engine().connect() as conn:
        if tenant_id == DEMO_TENANT_ID:
            rows = conn.execute(
                select(c.channel_id, c.platform, c.handle, c.name_ar, c.title, c.subscriber_count, posts.c.n, posts.c.last)
                .outerjoin(posts, posts.c.channel_id == c.channel_id)
                .where(tenancy.owns(c.channel_id, DEMO_TENANT_ID))
                .order_by(c.platform, c.name_ar)
            ).mappings().all()
            accounts = [{"id": None, "platform": r["platform"], "username": r["handle"].lstrip("@").lower(),
                         "handle": r["handle"], "name_ar": r["name_ar"], "title": r["title"],
                         "followers": r["subscriber_count"], "posts": int(r["n"] or 0),
                         "last_collected_at": db.as_utc(r["last"]), "status": "active", "error": None}
                        for r in rows]
            return {"managed": True, "max_accounts": None, "accounts": accounts}
        a = db.tenant_accounts.c
        rows = conn.execute(
            select(db.tenant_accounts, c.title, c.subscriber_count, posts.c.n, posts.c.last)
            .outerjoin(db.channels, c.channel_id == a.channel_id)
            .outerjoin(posts, posts.c.channel_id == a.channel_id)
            .where(a.tenant_id == tenant_id)
            .order_by(a.created_at, a.id)
        ).mappings().all()
    accounts = []
    for r in rows:
        n = int(r["n"] or 0)
        status = "error" if r["last_error"] else ("active" if n else "pending")  # pending: first collection not done yet
        accounts.append({"id": r["id"], "platform": r["platform"], "username": r["username"], "handle": f"@{r['username']}",
                         "name_ar": r["name_ar"], "title": r["title"], "followers": r["subscriber_count"], "posts": n,
                         "last_collected_at": db.as_utc(r["last"]), "status": status, "error": r["last_error"]})
    return {"managed": False, "max_accounts": billing.max_accounts(tenant_id), "accounts": accounts}


def collecting_tenants(engine: Engine, tenant_ids: Iterable[str] | None = None) -> list[str]:
    """The demo tenant (unless the run is for other tenants) and every active tenant with an account."""
    a, t = db.tenant_accounts.c, db.tenants.c
    stmt = (select(a.tenant_id).distinct().join(db.tenants, a.tenant_id == t.tenant_id)
            .where(t.status == "active", a.tenant_id != DEMO_TENANT_ID))
    with engine.connect() as conn:
        others = sorted(conn.execute(stmt).scalars())
    if tenant_ids is None:
        return [DEMO_TENANT_ID, *others]
    wanted = set(tenant_ids)
    return [x for x in [DEMO_TENANT_ID, *others] if x in wanted]


def _clear_caches() -> None:
    from backend import analytics
    from backend.agents import audience_agent, trend_prediction_agent

    for clear in (analytics.clear_cache, audience_agent.clear_cache, trend_prediction_agent.clear_cache):
        clear()
