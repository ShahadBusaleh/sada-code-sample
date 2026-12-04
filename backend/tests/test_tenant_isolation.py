"""One tenant never sees another's posts, channels, comments, caches or patterns (backend/tenancy.py)."""

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import insert

from backend import analytics, auth, config, db, repository, tenancy
from backend.agents import audience_agent, behavior_analysis_agent, trend_prediction_agent, x_collector
from backend.channel_registry import DEMO_TENANT_ID

OTHER = "demo-42"
NOW = db.utcnow().replace(microsecond=0)


@pytest.fixture()
def engine(_isolated_database):
    """The demo tenant owns UC_OWNER, the other tenant owns UC_OTHER - both use the entity_key "main" on YouTube and X."""
    with _isolated_database.begin() as conn:
        conn.execute(insert(db.tenants), {"tenant_id": OTHER, "name_ar": "متجر",
                                          "status": "active", "created_at": NOW})
        for cid, tenant, platform in [("UC_OWNER", DEMO_TENANT_ID, "youtube"), ("UC_OTHER", OTHER, "youtube"),
                                      ("X_OWNER", DEMO_TENANT_ID, "x"), ("X_OTHER", OTHER, "x")]:
            conn.execute(insert(db.channels), {"channel_id": cid, "platform": platform, "entity_key": "main",
                                               "handle": f"@{cid}", "name_ar": cid, "subscriber_count": 1000})
            db.link_channels(conn, tenant, [cid], NOW)
        for i in range(12):
            for cid in ("UC_OWNER", "UC_OTHER"):
                published = NOW - timedelta(days=5 + i)
                conn.execute(insert(db.videos), {
                    "video_id": f"{cid}-{i}", "platform": "youtube", "channel_id": cid, "title": f"{cid} {i}",
                    "published_at": published, "content_type": "video", "topic": "news", "topic_source": "rule",
                    "view_count": 1000 + i * (10 if cid == "UC_OWNER" else 500), "like_count": 10, "comment_count": 1,
                    "first_seen_at": published, "stats_updated_at": NOW,
                })
        conn.execute(insert(db.audience_comments), [
            {"comment_id": f"c-{cid}", "platform": "youtube", "video_id": f"{cid}-0", "text": "رائع",
             "published_at": NOW - timedelta(days=1), "collected_at": NOW, "sentiment": "positive", "intent": "praise"}
            for cid in ("UC_OWNER", "UC_OTHER")
        ])
    for clear in (analytics.clear_cache, audience_agent.clear_cache, trend_prediction_agent.clear_cache):
        clear()
    return _isolated_database


def _video_ids() -> set[str]:
    return {v["video_id"] for v in repository.list_videos(limit=100)[1]}


def test_reads_see_only_the_current_tenants_posts(engine):
    assert all(v.startswith("UC_OWNER") for v in _video_ids()) and len(_video_ids()) == 12  # the default tenant
    with tenancy.use(OTHER):
        assert all(v.startswith("UC_OTHER") for v in _video_ids()) and len(_video_ids()) == 12
        assert {c["channel_id"] for c in repository.list_channels()} == {"UC_OTHER", "X_OTHER"}
        assert {r["channel_id"] for r in repository.analysis_records()} == {"UC_OTHER"}
        assert repository.collector_status()["total_videos"] == 12
        assert repository.get_video("UC_OWNER-0") is None  # another tenant's post is "not found"
        assert repository.get_video("UC_OTHER-0") is not None


def test_a_tenant_with_no_channels_sees_nothing(engine):
    with engine.begin() as conn:
        conn.execute(insert(db.tenants), {"tenant_id": "demo-7", "name_ar": "جديد", "status": "active", "created_at": NOW})
    with tenancy.use("demo-7"):
        assert repository.list_videos()[0] == 0 and repository.list_channels() == []
        assert analytics.summary(30)["totals"]["posts"] == 0


def test_caches_are_kept_per_tenant(engine):
    owner = analytics.summary(30)  # cached first, as the demo tenant
    with tenancy.use(OTHER):
        other = analytics.summary(30)
    assert {c["name_ar"] for c in owner["by_channel"]} == {"UC_OWNER"}
    assert {c["name_ar"] for c in other["by_channel"]} == {"UC_OTHER"}


def test_audience_data_stays_with_its_tenant(engine):
    with tenancy.use(OTHER):
        assert audience_agent.summary(30)["totals"]["classified"] == 1
        assert audience_agent.save_label("c-UC_OWNER", "positive", "praise") is False  # The demo tenant's comment: not found
        assert audience_agent.save_label("c-UC_OTHER", "positive", "praise") is True
        assert audience_agent.accuracy()["n"] == 1
    assert audience_agent.accuracy()["n"] == 0  # The demo tenant labelled nothing


def test_pattern_store_is_per_tenant(engine, tmp_path, monkeypatch):
    monkeypatch.setattr(behavior_analysis_agent, "STORE_PATH", tmp_path / "pattern_store.json")
    owner_patterns = behavior_analysis_agent.run()
    with tenancy.use(OTHER):
        other_patterns = behavior_analysis_agent.run()
        assert behavior_analysis_agent.load_store() == other_patterns
    assert behavior_analysis_agent.load_store() == owner_patterns
    assert (tmp_path / f"pattern_store.{OTHER}.json").exists()


def test_owner_collector_ignores_another_tenants_account_with_the_same_key(engine):
    assert {k: r["channel_id"] for k, r in x_collector._stored_accounts(engine).items()} == {"main": "X_OWNER"}


def test_tenant_ids_are_validated():
    for bad in ("", "../etc", "Bad 1", "a" * 41):
        with pytest.raises(ValueError):
            tenancy.validate(bad)


# --- API: the tenant comes from the login token ------------------------------------------------


@pytest.fixture()
def client(engine, monkeypatch):
    monkeypatch.setattr(config, "AUTH_ENABLED", True)
    from backend.api import app

    with TestClient(app) as c:
        yield c


def _get_ids(client, token: str) -> set[str]:
    res = client.get("/api/videos?limit=100", headers={"Authorization": f"Bearer {token}"})
    assert res.status_code == 200
    return {v["video_id"] for v in res.json()["items"]}


def test_api_serves_the_tokens_tenant(client):
    owner_token, _ = auth.issue_token()
    other_token, _ = auth.issue_token(OTHER)
    assert all(v.startswith("UC_OWNER") for v in _get_ids(client, owner_token))
    assert all(v.startswith("UC_OTHER") for v in _get_ids(client, other_token))
    res = client.get("/api/videos/UC_OWNER-0", headers={"Authorization": f"Bearer {other_token}"})
    assert res.status_code == 404


def test_api_rejects_a_token_without_tenant(client):
    import json
    import secrets
    import time

    payload = json.dumps({"exp": int(time.time()) + 60, "jti": secrets.token_hex(8)}).encode()
    old_token = f"{auth._b64(payload)}.{auth._sign(payload)}"  # the retired shared password's shape
    assert client.get("/api/videos", headers={"Authorization": f"Bearer {old_token}"}).status_code == 401
