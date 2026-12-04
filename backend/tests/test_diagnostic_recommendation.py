from backend.agents import alerts_diagnosis_agent as diag


# --- Task 4: diagnosis of real collected posts ---

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import insert

from backend import config, db
from backend.api import app
from backend.tests.helpers import link_to_owner

_NOW = db.utcnow().replace(microsecond=0, minute=0, second=0)


@pytest.fixture()
def real_engine(_isolated_database):
    with _isolated_database.begin() as conn:
        conn.execute(insert(db.channels), {"channel_id": "UC1", "platform": "youtube", "entity_key": "demo_sports", "handle": "@r", "name_ar": "الرياضية"})
        link_to_owner(conn)
    return _isolated_database


def _add(engine, vid, *, views, hour_utc=17, days_ago=5, duration=60, title="عنوان", topic="sports", likes=10):
    published = (_NOW - timedelta(days=days_ago)).replace(hour=hour_utc)
    with engine.begin() as conn:
        conn.execute(insert(db.videos), {
            "video_id": vid, "platform": "youtube", "channel_id": "UC1", "title": title, "url": f"https://www.youtube.com/watch?v={vid}",
            "published_at": published, "duration_seconds": duration, "content_type": "short", "topic": topic, "topic_source": "rule",
            "view_count": views, "like_count": likes, "comment_count": 1, "first_seen_at": published, "stats_updated_at": _NOW,
        })


def _seed_peers(engine):
    # Strong peers publish around 20:00 Riyadh (17 UTC), ~60 s, with a question mark; weak ones at 03:00 Riyadh.
    for i in range(6):
        _add(engine, f"top{i}", views=50000 + i * 1000, hour_utc=17, duration=60, title=f"هل تعرف؟ {i}", days_ago=4 + i % 3)
    for i in range(3):
        _add(engine, f"weak{i}", views=3000 + i * 100, hour_utc=0, duration=200, title=f"خبر {i}", days_ago=4 + i)


def test_underperformer_gets_evidence_cited_specific_factors(real_engine):
    _seed_peers(real_engine)
    _add(real_engine, "under", views=2000, hour_utc=0, duration=200, title="خبر عادي", days_ago=5)
    _add(real_engine, "over", views=90000, hour_utc=17, duration=60, title="هل تعرف؟ سؤال", days_ago=5)

    under = diag.diagnose_video("under")
    over = diag.diagnose_video("over")
    assert not under["low_confidence"] and not over["low_confidence"]
    assert len(under["contributing_factors"]) >= 3  # level + hour + duration (+ title)
    peer_urls = {f"https://www.youtube.com/watch?v={p}" for p in [f"top{i}" for i in range(6)] + [f"weak{i}" for i in range(3)] + ["under", "over"]}
    for f in under["contributing_factors"] + over["contributing_factors"]:
        assert f["evidence_url_or_ref"] in peer_urls  # every factor cites a real comparable post
        assert f["supporting_metric"]
    assert under["diagnosis"] != over["diagnosis"]
    reasons_under = " ".join(f["reason"] for f in under["contributing_factors"])
    assert "أقل" in reasons_under and "ساعة النشر" in reasons_under and "مدة المقطع" in reasons_under


def test_no_comparables_is_low_confidence(real_engine):
    _add(real_engine, "alone", views=1000)
    result = diag.diagnose_video("alone")
    assert result["low_confidence"] is True
    assert result["contributing_factors"] == []


def test_comparables_outside_14_days_are_ignored(real_engine):
    for i in range(6):
        _add(real_engine, f"far{i}", views=10000, days_ago=40)
    _add(real_engine, "target", views=100, days_ago=5)
    assert diag.diagnose_video("target")["low_confidence"] is True


def test_unknown_video_returns_none(real_engine):
    assert diag.diagnose_video("nope") is None


def test_uses_llm_wording_when_available_and_falls_back_when_not(real_engine, monkeypatch):
    _seed_peers(real_engine)
    _add(real_engine, "under", views=2000, hour_utc=0, duration=200, title="خبر عادي")
    monkeypatch.setattr(diag.llm_client, "generate_json", lambda p: '{"diagnosis": "تشخيص من النموذج", "recommendations": ["توصية"]}')
    assert diag.diagnose_video("under")["diagnosis"].startswith("تشخيص من النموذج")

    def boom(_prompt):
        raise RuntimeError("no key")

    monkeypatch.setattr(diag.llm_client, "generate_json", boom)
    with real_engine.begin() as conn:
        conn.execute(db.diagnoses.delete())  # no saved wording to reuse
    fallback = diag.diagnose_video("under")
    assert "أقل من المعتاد" in fallback["diagnosis"] and fallback["recommendations"]


def test_diagnose_video_endpoint(real_engine, monkeypatch):
    monkeypatch.setattr(config, "AUTH_ENABLED", False)
    monkeypatch.setattr(diag.llm_client, "generate_json", lambda p: (_ for _ in ()).throw(RuntimeError("no key")))
    _seed_peers(real_engine)
    _add(real_engine, "under", views=2000, hour_utc=0, duration=200)
    with TestClient(app) as client:
        res = client.post("/api/diagnose/video", json={"video_id": "under"})
        assert res.status_code == 200 and res.json()["contributing_factors"]
        assert client.post("/api/diagnose/video", json={"video_id": "missing"}).status_code == 404


@pytest.mark.parametrize(
    "reply",
    [
        '{"diagnosis": "تشخيص", "recommendations": "توصية واحدة"}',  # a string, not a list
        '{"diagnosis": "", "recommendations": ["توصية"]}',
        '["not", "an", "object"]',
        "not json",
    ],
)
def test_malformed_llm_reply_never_reaches_the_user(real_engine, monkeypatch, reply):
    _seed_peers(real_engine)
    _add(real_engine, "under", views=2000, hour_utc=0, duration=200, title="خبر عادي")
    monkeypatch.setattr(diag.llm_client, "generate_json", lambda p: reply)
    result = diag.diagnose_video("under")
    assert result["diagnosis"].strip()
    assert result["recommendations"] and all(len(r) > 1 for r in result["recommendations"])


def test_same_evidence_reuses_the_saved_wording_without_a_new_llm_call(real_engine, monkeypatch):
    _seed_peers(real_engine)
    _add(real_engine, "under", views=2000, hour_utc=0, duration=200, title="خبر عادي")
    calls = []
    monkeypatch.setattr(diag.llm_client, "generate_json",
                        lambda p: calls.append(p) or '{"diagnosis": "تشخيص محفوظ", "recommendations": ["توصية"]}')

    first, second = diag.diagnose_video("under"), diag.diagnose_video("under")
    assert len(calls) == 1
    assert first["from_cache"] is False and second["from_cache"] is True
    assert second["diagnosis"] == first["diagnosis"] and second["recommendations"] == ["توصية"]

    # New numbers for the post -> different evidence -> worded again.
    with real_engine.begin() as conn:
        conn.execute(db.videos.update().where(db.videos.c.video_id == "under").values(view_count=900))
    assert diag.diagnose_video("under")["from_cache"] is False and len(calls) == 2


def test_fallback_wording_is_not_cached(real_engine, monkeypatch):
    _seed_peers(real_engine)
    _add(real_engine, "under", views=2000, hour_utc=0, duration=200, title="خبر عادي")
    monkeypatch.setattr(diag.llm_client, "generate_json", lambda p: (_ for _ in ()).throw(RuntimeError("down")))
    diag.diagnose_video("under")
    monkeypatch.setattr(diag.llm_client, "generate_json", lambda p: '{"diagnosis": "من النموذج", "recommendations": ["توصية"]}')
    assert diag.diagnose_video("under")["diagnosis"].startswith("من النموذج")
