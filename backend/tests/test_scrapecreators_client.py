"""Instagram through Scrape Creators (agents/scrapecreators_client.py), faked from the documented responses."""

import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import func, select

from backend import config, db, instagram_import
from backend.agents import data_collector_agent as collector
from backend.agents import instagram_collector
from backend.agents.scrapecreators_client import ScrapeCreatorsInstagramClient
from backend.channel_registry import DEMO_TENANT_ID

NOW = datetime(2026, 10, 18, 12, 0, tzinfo=timezone.utc)
PAGE = 12  # posts per /v2/instagram/user/posts page


class FakeScrapeCreators:
    """In-memory api.scrapecreators.com: /v1/instagram/profile and /v2/instagram/user/posts."""

    def __init__(self):
        self.accounts: dict[str, dict] = {}
        self.requests: list[httpx.Request] = []
        self.status: int | None = None  # force every response to this HTTP status

    def add_account(self, handle, user_id, followers=1000):
        self.accounts[handle] = {"id": user_id, "followers": followers, "posts": []}

    def add_post(self, handle, post_id, age, likes=100, comments=10, media_type=1, product="feed", hidden=False):
        acc = self.accounts[handle]
        acc["posts"].append({
            "id": f"{post_id}_{acc['id']}", "code": f"C{post_id}", "media_type": media_type, "product_type": product,
            "taken_at": int((NOW - age).timestamp()), "like_count": 0 if hidden else likes, "comment_count": comments,
            "play_count": 999, "caption": {"text": f"منشور {post_id}"}, "url": f"https://www.instagram.com/p/C{post_id}/",
            "user": {"pk": acc["id"], "username": handle},
            **({"like_and_view_counts_disabled": True} if hidden else {}),
        })
        acc["posts"].sort(key=lambda p: -p["taken_at"])

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.status:
            return httpx.Response(self.status, json={"success": False, "message": "err"})
        handle = request.url.params["handle"]
        acc = self.accounts.get(handle)
        if acc is None:  # documented confirmed-unavailable branch: success=true, HTTP 404, 0 credits
            return httpx.Response(404, json={"success": True, "credits_charged": 0, "error": "not_found",
                                             "errorStatus": 404, "message": "Profile is unavailable on Instagram"})
        if request.url.path == "/v1/instagram/profile":
            return httpx.Response(200, json={"success": True, "credits_charged": 1, "data": {"user": {
                "id": acc["id"], "username": handle, "full_name": handle,
                "edge_followed_by": {"count": acc["followers"]}, "edge_owner_to_timeline_media": {"count": len(acc["posts"])},
            }}})
        start = int(request.url.params.get("next_max_id", 0))
        page = acc["posts"][start : start + PAGE]
        more = start + PAGE < len(acc["posts"])
        return httpx.Response(200, json={"success": True, "credits_charged": 1, "items": page, "num_results": len(page),
                                         "more_available": more, "next_max_id": str(start + PAGE) if more else None})

    def credits(self) -> int:
        return sum(1 for r in self.requests)


@pytest.fixture()
def sc(monkeypatch):
    fake = FakeScrapeCreators()
    monkeypatch.setattr(instagram_collector, "INSTAGRAM_ACCOUNTS", [
        {"entity_key": "demo_sports", "username": "demosports"},
        {"entity_key": "demo_news", "username": "demo.news"},
    ])
    return fake


def _client(fake, max_credits=100):
    return ScrapeCreatorsInstagramClient("sc-key", max_credits, http=httpx.Client(transport=httpx.MockTransport(fake.handler)),
                                         backoff_seconds=0)


def _run(fake, now=NOW, max_credits=100):
    return collector.run("cli", instagram_client=_client(fake, max_credits), engine=db.get_engine(), now=now,
                         quota_budget=100, lookback_days=60, llm_classify_limit=0, platforms=("instagram",))


def _posts() -> dict:
    with db.get_engine().connect() as conn:
        return {r.video_id: r for r in conn.execute(select(db.videos))}


def test_collects_posts_in_the_same_shape_as_the_graph_api(sc):
    sc.add_account("demosports", "2246016244", followers=3_000_000)
    sc.add_account("demo.news", "555")
    sc.add_post("demosports", "4001", timedelta(hours=5), likes=500, comments=20, media_type=2, product="clips")
    sc.add_post("demosports", "4002", timedelta(days=3), media_type=8, hidden=True)
    sc.add_post("demosports", "4003", timedelta(days=90))  # outside the 60-day window

    result = _run(sc)

    assert result["status"] == "success" and result["new_videos"] == 2
    posts = _posts()
    assert set(posts) == {"4001", "4002"}  # "<post id>_<account id>" -> the post id
    reel, carousel = posts["4001"], posts["4002"]
    assert reel.platform == "instagram" and reel.content_type == "short" and reel.channel_id == "2246016244"
    assert reel.url == "https://www.instagram.com/p/C4001/" and reel.like_count == 500 and reel.comment_count == 20
    assert reel.view_count is None  # play counts are not stored: Instagram's metric stays likes + comments
    assert carousel.content_type == "carousel" and carousel.like_count is None  # hidden likes: NULL, never 0
    with db.get_engine().connect() as conn:
        channel = conn.execute(select(db.channels).where(db.channels.c.channel_id == "2246016244")).one()
        linked = conn.execute(select(db.tenant_channels.c.tenant_id).where(db.tenant_channels.c.channel_id == "2246016244")).scalar()
    assert channel.subscriber_count == 3_000_000 and channel.entity_key == "demo_sports" and linked == DEMO_TENANT_ID


def test_sends_the_key_and_caches_the_profile_for_a_day(sc):
    sc.add_account("demosports", "1")
    sc.add_account("demo.news", "2")
    _run(sc)
    profile = next(r for r in sc.requests if r.url.path == "/v1/instagram/profile")
    assert profile.headers["x-api-key"] == "sc-key" and profile.url.params["cache_max_age"] == "1d"


def test_a_post_from_a_scraper_export_is_updated_not_duplicated(sc, tmp_path):
    export = tmp_path / "dataset_instagram-scraper_2026-10-17_18-01-36-700.json"
    export.write_text(json.dumps([{
        "id": "4009284733315874573", "ownerId": "2246016244", "ownerUsername": "demosports", "type": "Image",
        "productType": "feed", "url": "https://www.instagram.com/p/Dej1zkMsH8N/", "caption": "منشور",
        "timestamp": (NOW - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%S.000Z"), "likesCount": 7, "commentsCount": 0,
    }]), encoding="utf-8")
    instagram_import.import_file(export)
    sc.add_account("demosports", "2246016244")
    sc.add_account("demo.news", "555")
    sc.add_post("demosports", "4009284733315874573", timedelta(days=1), likes=42)

    _run(sc)

    posts = _posts()
    assert list(posts) == ["4009284733315874573"] and posts["4009284733315874573"].like_count == 42
    with db.get_engine().connect() as conn:
        assert conn.execute(select(func.count()).select_from(db.channels)).scalar() == 2  # one per account


def test_pages_back_to_the_window_then_rereads_only_recent_posts(sc):
    sc.add_account("demosports", "1")
    sc.add_account("demo.news", "2")
    for n in range(70):  # a post a day for 70 days: the 60-day window ends on page 6
        sc.add_post("demosports", str(n), timedelta(days=n, hours=1))
    _run(sc)
    assert len(_posts()) == 60
    first = len(sc.requests)

    sc.requests.clear()
    result = _run(sc, now=NOW + timedelta(hours=1))

    assert first == (1 + 6) + (1 + 1)  # demosports: profile + 6 pages; demo.news: profile + 1 page
    assert len(sc.requests) == 4  # backfilled: profile + newest page per account
    assert result["updated_videos"] == 7  # the posts from the last 7 days got a fresh snapshot


def test_unavailable_account_is_reported_and_costs_nothing(sc):
    sc.add_account("demosports", "1")
    sc.add_post("demosports", "1", timedelta(hours=2))

    result = _run(sc)

    assert result["status"] == "partial" and "demo.news" in result["error"]
    assert result["new_videos"] == 1


def test_credit_budget_stops_the_run_cleanly(sc):
    sc.add_account("demosports", "1")
    sc.add_account("demo.news", "2")
    for n in range(30):
        sc.add_post("demosports", str(n), timedelta(days=2 * n, hours=1))

    result = _run(sc, max_credits=3)

    assert result["status"] == "partial" and "credit budget" in result["error"]
    assert len(sc.requests) == 3  # never a request past the budget


def test_invalid_key_fails_instagram_with_a_clear_message(sc):
    sc.status = 401
    result = _run(sc)
    assert result["status"] == "failed" and "SCRAPECREATORS_API_KEY" in result["error"]


def test_provider_setting_picks_the_client(monkeypatch):
    captured = {}
    monkeypatch.setattr(config, "INSTAGRAM_ENABLED", True)
    monkeypatch.setattr(config, "INSTAGRAM_PROVIDER", "scrapecreators")
    monkeypatch.setattr(config, "SCRAPECREATORS_API_KEY", "sc-key")

    def fake_collect(engine, client, now, cutoff, tenant_ids=None):
        captured["client"] = client
        return {"new": 0, "updated": 0, "errors": []}

    monkeypatch.setattr(instagram_collector, "collect", fake_collect)
    collector.run("cli", engine=db.get_engine(), now=NOW, llm_classify_limit=0, platforms=("instagram",))
    assert isinstance(captured["client"], ScrapeCreatorsInstagramClient)


def test_posts_read_before_the_budget_runs_out_are_kept(sc):
    sc.add_account("demosports", "1")
    sc.add_account("demo.news", "2")
    for n in range(70):
        sc.add_post("demosports", str(n), timedelta(days=n, hours=1))

    result = _run(sc, max_credits=3)  # profile + 2 pages, then the budget stops it

    assert result["status"] == "partial" and "credit budget" in result["error"]
    assert result["new_videos"] == 24 and len(_posts()) == 24  # both pages that were paid for are stored


def test_a_busy_account_is_paged_once_then_only_refreshed(sc, monkeypatch):
    # More history than INSTAGRAM_MAX_PAGES_PER_ACCOUNT pages reach: the window can't be filled,
    # so the first run goes as deep as allowed and later runs only re-read recent posts.
    monkeypatch.setattr(config, "INSTAGRAM_MAX_PAGES_PER_ACCOUNT", 2)
    monkeypatch.setattr(config, "INSTAGRAM_REFRESH_DAYS", 1)
    sc.add_account("demosports", "1")
    sc.add_account("demo.news", "2")
    for n in range(300):  # 5 posts a day for 60 days
        sc.add_post("demosports", str(n), timedelta(hours=n * 24 // 5 + 1))
    _run(sc)
    assert len(_posts()) == 24

    sc.requests.clear()
    _run(sc, now=NOW + timedelta(hours=1))
    sports_pages = [r for r in sc.requests if r.url.path.endswith("/user/posts") and r.url.params["handle"] == "demosports"]
    assert len(sports_pages) == 1  # a 1-day refresh is 1 page; re-backfilling would have read 2
