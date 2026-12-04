"""Synthetic demo data, so the whole platform runs without any API key or real dataset.

The real project collects posts from official YouTube, Instagram and X accounts. None of that data
is in this repository: everything here is generated, for fictional "Demo" channels, with fixed
random seed so every run builds the same dataset. Timestamps are relative to the moment you run
it, so "trending now" and "alerts" always have fresh activity to show.

Signal is baked in on purpose, so the agents have something real to find:
  - shorts beat long videos; live streams trail (content-type patterns)
  - evening posts (20:00-23:00 Riyadh time) beat early-morning ones (timing patterns)
  - sports and national-event posts outperform, religious programmes trail (topic patterns)
  - a handful of recent posts spike or flop against their peers (alerts)
  - audience comments carry sentiment/intent labels, with a blind "human" sample (accuracy)

    python -m backend.sample_data              # load into an empty database (no-op if it has posts)
    python -m backend.sample_data --reset      # wipe the database first, then load
    python -m backend.sample_data --export sample_data.json   # also write the rows as JSON
"""

from __future__ import annotations

import argparse
import json
import math
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import func, insert, select

from backend import db
from backend.channel_registry import DEMO_TENANT_ID

SEED = 2026
DAYS = 60
RIYADH = timezone(timedelta(hours=3))

# Fictional accounts. channel_id doubles as the platform id; "DEMO_" marks every row as synthetic.
CHANNELS: list[dict[str, Any]] = [
    {"channel_id": "DEMO_YT_NEWS", "platform": "youtube", "entity_key": "demo_news", "handle": "@DemoNewsTV",
     "name_ar": "صدى الإخبارية (تجريبي)", "default_topic": "news", "per_day": 7, "base": 9000, "followers": 1_850_000},
    {"channel_id": "DEMO_YT_SPORTS", "platform": "youtube", "entity_key": "demo_sports", "handle": "@DemoSportsTV",
     "name_ar": "صدى الرياضية (تجريبي)", "default_topic": "sports", "per_day": 5, "base": 14000, "followers": 2_300_000},
    {"channel_id": "DEMO_YT_ONE", "platform": "youtube", "entity_key": "demo_one", "handle": "@DemoChannelOne",
     "name_ar": "قناة صدى الأولى (تجريبي)", "default_topic": "entertainment", "per_day": 4, "base": 6000, "followers": 980_000},
    {"channel_id": "DEMO_YT_QURAN", "platform": "youtube", "entity_key": "demo_quran", "handle": "@DemoQuranTV",
     "name_ar": "صدى القرآن (تجريبي)", "default_topic": "quran_prayer", "per_day": 3, "base": 5000, "followers": 1_200_000},
    {"channel_id": "DEMO_IG_NEWS", "platform": "instagram", "entity_key": "demo_news", "handle": "@demo.news",
     "name_ar": "صدى الإخبارية (تجريبي)", "default_topic": "news", "per_day": 3, "base": 2500, "followers": 640_000},
    {"channel_id": "DEMO_IG_SPORTS", "platform": "instagram", "entity_key": "demo_sports", "handle": "@demosports",
     "name_ar": "صدى الرياضية (تجريبي)", "default_topic": "sports", "per_day": 3, "base": 4200, "followers": 910_000},
    {"channel_id": "DEMO_X_NEWS", "platform": "x", "entity_key": "demo_news", "handle": "@DemoNews",
     "name_ar": "صدى الإخبارية (تجريبي)", "default_topic": "news", "per_day": 8, "base": 22000, "followers": 3_100_000},
    {"channel_id": "DEMO_X_SPORTS", "platform": "x", "entity_key": "demo_sports", "handle": "@demosports",
     "name_ar": "صدى الرياضية (تجريبي)", "default_topic": "sports", "per_day": 6, "base": 30000, "followers": 2_700_000},
]

# Titles per topic. Each one hits a keyword rule in backend/topics.py, so the topic is what the
# collector's rule classifier would assign.
TITLES: dict[str, list[str]] = {
    "news": ["عاجل | مجلس الوزراء يقر قرارات جديدة لخدمات المواطنين", "نشرة الأخبار | أبرز أحداث اليوم في {city}",
             "الأرصاد: أمطار رعدية متوقعة على {city} هذا الأسبوع", "الدفاع المدني يدعو إلى الحذر مع موجة الأمطار في {city}",
             "مراسلنا من {city}: انطلاق العام الدراسي في المدارس"],
    "sports": ["ملخص مباراة {team1} و{team2} في الدوري", "أهداف مباراة {team1} أمام {team2} كاملة",
               "تصريحات مدرب {team1} بعد المباراة", "منتخبنا يستعد لبطولة كأس الخليج", "لاعب {team1} يتحدث عن الموسم الجديد"],
    "national_event": ["احتفالات اليوم الوطني في {city}", "يوم التأسيس | قصة الدولة السعودية الأولى",
                       "رؤية 2030 | مشاريع تغيّر وجه {city}"],
    "quran_prayer": ["صلاة الفجر من المسجد الحرام", "تلاوة خاشعة من سورة {surah}", "خطبة الجمعة من المسجد النبوي",
                     "صلاة العشاء من المسجد الحرام"],
    "religious": ["برنامج فتاوى | {q}", "تفسير سورة {surah} | الحلقة {n}", "محاضرة: الآداب المشروعة في السفر"],
    "economy": ["أسعار النفط اليوم وتأثيرها على السوق المالية", "الاقتصاد السعودي ينمو في الربع الثالث",
                "استثمار جديد بقيمة {n} مليار في قطاع الصناعة"],
    "tech": ["الذكاء الاصطناعي في الإعلام: ماذا تغيّر؟", "ابتكار سعودي في تقنية الطاقة", "الأمن السيبراني ونصائح للحماية"],
    "tourism": ["ديرتنا | جولة في {city}", "السياحة في العلا: وجهة الشتاء", "موسم الرياض يفتح أبوابه"],
    "drama": ["مسلسل صدى الأيام | الحلقة {n}", "مشهد مؤثر من المسلسل", "كواليس مسلسل الحارة | الحلقة {n}"],
    "entertainment": ["مسابقة فكر واكسب | الجولة {n}", "تحدي الشارع مع الجمهور", "حفل غنائي في {city}"],
    "talk_show": ["لقاء خاص مع ضيف الحلقة حول {x}", "بودكاست صدى | حوار عن {x}"],
}
CITIES = ["الرياض", "جدة", "الدمام", "أبها", "تبوك", "حائل", "المدينة المنورة", "الطائف"]
TEAMS = ["فريق الصقور", "فريق النجوم", "فريق الاتحاد الشمالي", "فريق الساحل", "فريق الواحة", "فريق الجبل"]
SURAHS = ["الكهف", "يس", "الرحمن", "الملك", "مريم", "طه"]
QUESTIONS = ["هل يجوز تأخير الصلاة في السفر؟", "حكم الصيام في الأيام الحارة", "ما حكم الزكاة على الراتب؟"]
SUBJECTS = ["الإعلام الرقمي", "صناعة المحتوى", "ريادة الأعمال", "الرياضة المجتمعية", "الكتب والقراءة"]

# Which topics each account posts, with weights.
TOPIC_MIX: dict[str, dict[str, int]] = {
    "demo_news": {"news": 6, "economy": 2, "national_event": 1, "tech": 1, "tourism": 1, "talk_show": 1},
    "demo_sports": {"sports": 9, "national_event": 1, "talk_show": 1},
    "demo_one": {"drama": 3, "entertainment": 3, "tourism": 2, "talk_show": 2, "national_event": 1, "tech": 1},
    "demo_quran": {"quran_prayer": 6, "religious": 4},
}
TOPIC_LIFT = {"sports": 1.6, "national_event": 2.2, "religious": 0.65, "quran_prayer": 0.85, "economy": 0.8, "drama": 1.25}

CONTENT_TYPES = {
    "youtube": {"short": (5, 1.9), "video": (6, 1.0), "live": (1, 0.45)},
    "instagram": {"video": (4, 1.7), "image": (4, 1.0), "carousel": (2, 1.15)},
    "x": {"video": (3, 1.8), "image": (4, 1.0), "text": (3, 0.55)},
}
# Riyadh posting hours (weights) and how each hour performs.
HOURS = {7: 2, 9: 3, 11: 3, 13: 3, 15: 3, 17: 3, 19: 3, 20: 3, 21: 3, 22: 2, 23: 1}
HOUR_LIFT = {7: 0.55, 9: 0.75, 20: 1.55, 21: 1.6, 22: 1.45, 23: 1.3}

SNAPSHOT_AGES_H = (1, 3, 6, 12, 24, 36, 48, 72, 96, 120, 168, 240, 336, 504, 720)

COMMENTS: dict[tuple[str, str], list[str]] = {
    ("positive", "praise"): ["ما شاء الله تغطية رائعة 👏", "شكراً للفريق على هذا المحتوى المميز", "أفضل برنامج على القناة",
                             "تقرير ممتاز ومعلومات مفيدة", "الله يعطيكم العافية، شغل احترافي", "إخراج جميل جداً"],
    ("negative", "criticism"): ["الصوت ضعيف في المقطع", "المقطع قصير جداً ما وضح الفكرة", "التغطية متأخرة للأسف",
                                "كثرة الإعلانات تضايق", "الجودة أقل من المعتاد", "العنوان ما يطابق المحتوى"],
    ("neutral", "request"): ["نتمنى تنزلون الحلقة كاملة", "ياليت تسوون تقرير عن مدينة حائل", "نبي ترجمة للمقاطع",
                             "ممكن تعيدون عرض البرنامج بالليل؟", "اتمنى تغطون دوري الدرجة الأولى"],
    ("neutral", "question"): ["متى موعد الحلقة الجاية؟", "وين أقدر أشوف المباراة كاملة؟", "كم مدة البرنامج؟",
                              "هل فيه إعادة للبث؟", "مين المذيع في هذي الحلقة؟"],
    ("positive", "reaction"): ["فرحة كبيرة بالفوز 🎉", "يوم تاريخي للوطن 🇸🇦", "خبر جميل الحمد لله", "مبروك للجميع"],
    ("negative", "reaction"): ["خسارة مؤلمة للفريق", "الله يحفظ الجميع من الأمطار", "حزين على النتيجة"],
    ("neutral", "other"): ["أول تعليق", "متابع من الكويت", "👍", "تم"],
}
COMMENT_WEIGHTS = {("positive", "praise"): 30, ("negative", "criticism"): 14, ("neutral", "request"): 12,
                   ("neutral", "question"): 14, ("positive", "reaction"): 14, ("negative", "reaction"): 6, ("neutral", "other"): 10}


def _pick(rng: random.Random, weights: dict) -> Any:
    keys = list(weights)
    vals = [w[0] if isinstance(w, tuple) else w for w in weights.values()]
    return rng.choices(keys, weights=vals)[0]


def _title(rng: random.Random, topic: str) -> str:
    t1, t2 = rng.sample(TEAMS, 2)
    return rng.choice(TITLES[topic]).format(x=rng.choice(SUBJECTS), city=rng.choice(CITIES), team1=t1, team2=t2,
                                            surah=rng.choice(SURAHS), q=rng.choice(QUESTIONS), n=rng.randint(1, 30))


def _growth(age_h: float, content_type: str, pace: float = 1.0) -> float:
    """Share of a post's 30-day engagement reached at age_h: fast at first, then a long tail (shorts and
    X posts front-load, long videos keep growing). `pace` varies per post, so no two curves are identical."""
    k = {"short": 3.0, "live": 8.0, "text": 1.0, "image": 1.5, "carousel": 2.0}.get(content_type, 6.0) * pace
    return min(1.0, math.log1p(age_h / k) / math.log1p(720 / k))


def generate(now: datetime | None = None) -> dict[str, list[dict[str, Any]]]:
    """All rows, keyed by table name. Deterministic for a given `now` (to the minute)."""
    now = (now or db.utcnow()).replace(second=0, microsecond=0)
    rng = random.Random(SEED)
    out: dict[str, list[dict[str, Any]]] = {k: [] for k in (
        "channels", "tenant_channels", "videos", "video_snapshots", "audience_comments", "audience_labels", "follower_snapshots")}

    for ch in CHANNELS:
        platform = ch["platform"]
        out["channels"].append({
            "channel_id": ch["channel_id"], "platform": platform, "entity_key": ch["entity_key"], "handle": ch["handle"],
            "name_ar": ch["name_ar"], "title": ch["name_ar"], "uploads_playlist_id": None, "subscriber_count": ch["followers"],
            "video_count": None, "view_count": None, "updated_at": now,
        })
        out["tenant_channels"].append({"tenant_id": DEMO_TENANT_ID, "channel_id": ch["channel_id"], "added_at": now - timedelta(days=DAYS)})

        # Followers: steady growth with a bump around a big event two weeks ago.
        for d in range(DAYS, -1, -1):
            growth = 1 - 0.0009 * d - (0.012 if d > 14 else 0)
            out["follower_snapshots"].append({"channel_id": ch["channel_id"], "captured_at": now - timedelta(days=d, hours=1),
                                              "followers": int(ch["followers"] * growth)})

        mix = TOPIC_MIX.get(ch["entity_key"], {ch["default_topic"]: 1})
        n_posts = ch["per_day"] * DAYS
        for i in range(n_posts):
            day = rng.uniform(0, DAYS)
            local = (now - timedelta(days=day)).astimezone(RIYADH)
            hour = _pick(rng, HOURS)
            published = local.replace(hour=hour, minute=rng.randint(0, 59)).astimezone(timezone.utc)
            if published > now - timedelta(minutes=40):
                published = now - timedelta(minutes=rng.randint(40, 600))
            hour = published.astimezone(RIYADH).hour
            age_h = (now - published).total_seconds() / 3600

            topic = _pick(rng, mix)
            content_type = _pick(rng, CONTENT_TYPES[platform])
            lift = CONTENT_TYPES[platform][content_type][1] * TOPIC_LIFT.get(topic, 1.0) * HOUR_LIFT.get(hour, 1.0)
            final = ch["base"] * lift * rng.lognormvariate(0, 0.45)
            # A few recent posts take off or flop - what the alerts agent should catch.
            if 8 < age_h < 24 * 6 and rng.random() < 0.025:
                final *= rng.choice([5.0, 7.5, 0.18, 0.12])

            pace = rng.lognormvariate(0, 0.7)
            vid = f"DEMO_{platform[:2].upper()}_{ch['entity_key'][5:]}_{i:04d}"
            settled = final * _growth(age_h, content_type, pace)
            like_rate = {"youtube": 0.035, "instagram": 0.92, "x": 0.012}[platform]
            comment_rate = {"youtube": 0.004, "instagram": 0.08, "x": 0.0015}[platform]
            views = None if platform == "instagram" else int(settled)
            likes = int(settled * like_rate * rng.uniform(0.7, 1.3))
            comments = int(settled * comment_rate * rng.uniform(0.6, 1.4))
            out["videos"].append({
                "video_id": vid, "platform": platform, "channel_id": ch["channel_id"], "title": _title(rng, topic),
                "url": f"https://example.com/demo/{vid}", "published_at": published,
                "duration_seconds": {"short": rng.randint(20, 59), "video": rng.randint(240, 1800), "live": rng.randint(3600, 9000)}.get(content_type),
                "content_type": content_type, "topic": topic, "topic_source": "rule", "view_count": views,
                "like_count": likes, "comment_count": comments, "first_seen_at": published + timedelta(minutes=30),
                "stats_updated_at": now - timedelta(minutes=20),
            })

            # Time series: the growth curve at fixed ages, plus two fresh reads for posts under two days old.
            ages = [a for a in SNAPSHOT_AGES_H if a < age_h]
            if age_h < 48:
                ages += [max(age_h - 2.5, 0.6), age_h - 0.4]
            if platform == "x":
                ages = [a for a in ages if a >= 24][:1] or ages[-1:]  # X is read once, after it settles
            for a in sorted(set(round(a, 2) for a in ages)):
                share = _growth(a, content_type, pace)
                out["video_snapshots"].append({
                    "video_id": vid, "captured_at": published + timedelta(hours=a),
                    "view_count": None if platform == "instagram" else int(final * share),
                    "like_count": int(final * share * like_rate), "comment_count": int(final * share * comment_rate),
                })

            # Audience comments on about one post in six.
            if rng.random() < 0.16 and age_h > 2:
                for _ in range(rng.randint(3, 9)):
                    sentiment, intent = _pick(rng, COMMENT_WEIGHTS)
                    cid = f"{vid}_c{len(out['audience_comments']):05d}"
                    when = published + timedelta(hours=rng.uniform(0.2, min(age_h, 72)))
                    out["audience_comments"].append({
                        "comment_id": cid, "platform": platform, "video_id": vid, "text": rng.choice(COMMENTS[(sentiment, intent)]),
                        "published_at": when, "like_count": rng.randint(0, 40), "collected_at": now - timedelta(minutes=20),
                        "sentiment": sentiment, "intent": intent, "classified_at": now - timedelta(minutes=15),
                    })

    # A blind "human" review of 120 comments that agrees with the classifier ~88% of the time.
    for c in rng.sample(out["audience_comments"], min(120, len(out["audience_comments"]))):
        sentiment, intent = c["sentiment"], c["intent"]
        if rng.random() < 0.12:
            sentiment, intent = rng.choice(list(COMMENT_WEIGHTS))
        out["audience_labels"].append({"comment_id": c["comment_id"], "sentiment": sentiment, "intent": intent,
                                       "labeled_at": now - timedelta(days=rng.randint(0, 10))})
    return out


TABLES = ["channels", "tenant_channels", "videos", "video_snapshots", "audience_comments", "audience_labels", "follower_snapshots"]


def load(reset: bool = False, now: datetime | None = None) -> dict[str, int]:
    """Insert the demo rows. Without `reset`, does nothing when the database already has posts."""
    engine = db.get_engine()
    if reset:
        db.drop_db(engine)
    db.init_db(engine)
    with engine.connect() as conn:
        if conn.execute(select(func.count()).select_from(db.videos)).scalar():
            return {}
    rows = generate(now)
    with engine.begin() as conn:
        for name in TABLES:
            table = getattr(db, name)
            for i in range(0, len(rows[name]), 5000):
                conn.execute(insert(table), rows[name][i : i + 5000])
    return {name: len(rows[name]) for name in TABLES}


def export(path: Path, now: datetime | None = None) -> None:
    rows = generate(now)
    path.write_text(json.dumps(rows, ensure_ascii=False, indent=1, default=lambda d: d.isoformat()), encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--reset", action="store_true", help="drop every table first")
    parser.add_argument("--export", type=Path, help="also write the generated rows to this JSON file")
    args = parser.parse_args(argv)
    counts = load(reset=args.reset)
    print(json.dumps(counts) if counts else "The database already has posts - nothing loaded (use --reset to replace them).")
    if args.export:
        export(args.export)
        print(f"Wrote {args.export}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
