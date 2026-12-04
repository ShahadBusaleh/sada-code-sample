"""Audience Analysis agent - what the broadcaster's audience says, and how it grows.

- Goal: Turn public comments (YouTube) and replies (X) on the broadcaster's posts into an
  aggregate picture: sentiment, what people ask for, praise or criticize, which
  posts drive discussion, and follower growth per account.
- Input: `audience_comments` and `follower_snapshots` (filled by the Data
  Collector's audience step, audience_collector.py), joined to posts/channels.
- Tools: the LLM (llm_client: Groq, Gemini or OpenAI) classifies comment batches; everything else is
  deterministic aggregation.
- Evidence: every share comes with its sample size; every intent lists real
  example comments with a link to the post they were written on.
- Privacy: no author data exists in the database; output is aggregate only.
- Failure/fallback: without an LLM key, comments stay unclassified and the
  summary says so (classified < comments). Unclassified is never counted as neutral.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import threading
import time
from collections import Counter
from datetime import timedelta
from typing import Any

from sqlalchemy import bindparam, func, select, update

from backend import db, repository, saudi_context, tenancy
from backend.channel_registry import DEMO_TENANT_ID
from backend.agents import llm_client

logger = logging.getLogger("sada.audience")

SENTIMENTS = ("positive", "negative", "neutral")
INTENTS = {
    "praise": "إشادة وثناء",
    "criticism": "انتقاد وملاحظات",
    "request": "طلبات واقتراحات محتوى",
    "question": "أسئلة واستفسارات",
    "abuse": "تنمر وإساءة",
    "reaction": "تفاعل مع الحدث نفسه",
    "spam": "إعلانات وسبام",
    "other": "أخرى",
}
# Not about the broadcaster or its content -> neutral toward the broadcaster by definition, whatever tone the model read.
OWNER_NEUTRAL_INTENTS = ("reaction", "spam", "other")
# Kept apart from criticism so the owner can act on feedback without reading insults: the page
# hides their text until asked, and they never feed the themes or their recommendations.
SENSITIVE_INTENTS = ("abuse",)
BATCH_SIZE = 100  # comments per LLM request (free keys allow ~20 requests/day)
MIN_FOR_SHARE = 10  # fewer classified comments than this -> shares are null, not a guess
EXAMPLES_PER_INTENT = 3
CACHE_TTL_SECONDS = 60

_cache: dict[tuple[str, int, str | None], tuple[float, dict[str, Any]]] = {}  # (tenant, days, platform)
_lock = threading.Lock()


def clear_cache() -> None:
    with _lock:
        _cache.clear()


# ---------------------------------------------------------------------------
# Classification (LLM)
# ---------------------------------------------------------------------------


def _voice() -> dict[str, str]:
    """How the prompts name the posts' owner: the broadcaster and its channels, or the tenant's own account."""
    if tenancy.current() == DEMO_TENANT_ID:
        return {"who": "لشبكة صدى الإعلامية", "posts_of": "قنوات الشبكة",
                "about": "الشبكة وقنواتها ومحتواها وتغطيتها ومذيعيها", "about_short": "الشبكة/القناة/المحتوى/التغطية",
                "owner": "الشبكة", "team": "لفريق المحتوى في الشبكة"}
    from backend import accounts

    owner = accounts.owner_ar()
    return {"who": f"لحساب {owner}", "posts_of": f"حساب {owner}",
            "about": "صاحب الحساب ومحتواه ومنتجاته أو خدماته", "about_short": "صاحب الحساب/المحتوى/المنتج",
            "owner": "صاحب الحساب", "team": "لصاحب الحساب"}


def classify_pending(limit: int) -> int:
    """Classify up to `limit` of the current tenant's unclassified comments (its LLM usage is billed
    to it). Returns how many were classified."""
    if limit <= 0:
        return 0
    a, v = db.audience_comments.c, db.videos.c
    with db.get_engine().connect() as conn:
        pending = conn.execute(
            select(a.comment_id, a.text, v.title)
            .join(db.videos, a.video_id == v.video_id)
            .where(a.sentiment.is_(None), tenancy.owns(v.channel_id))
            .order_by(a.collected_at.desc())
            .limit(limit)
        ).all()
    classified = 0
    voice = _voice()
    for i in range(0, len(pending), BATCH_SIZE):
        batch = pending[i : i + BATCH_SIZE]
        # A reply only makes sense against its post («خرافي» under a launch vs under a price rise),
        # so each post is listed once and every comment points to it.
        posts: dict[str, str] = {}
        for _, _, title in batch:
            posts.setdefault(title or "", f"P{len(posts)}")
        post_lines = "\n".join(f"{ref}: {title[:120].replace(chr(10), ' ')}" for title, ref in posts.items())
        lines = "\n".join(
            f"{n} | {posts[title or '']} | {text[:300].replace(chr(10), ' ')}" for n, (_, text, title) in enumerate(batch)
        )
        prompt = (
            f"أنت محلل جمهور {voice['who']}. هذه تعليقات الجمهور على منشورات {voice['posts_of']}.\n"
            f"المطلوب قياس موقف الجمهور من {voice['about']} - وليس من الخبر أو الحدث نفسه.\n"
            f'- "s": المشاعر تجاه {voice["about_short"]}: "positive" أو "negative" أو "neutral". '
            f'إذا لم يتحدث التعليق عن {voice["owner"]} أو محتواه فهو "neutral".\n'
            '- "i": نوع التعليق (واحد فقط):\n'
            f'  "praise": مدح {voice["about_short"]}.\n'
            f'  "criticism": انتقاد {voice["about_short"]} أو الجودة أو الخدمة، ولو كان حاداً أو ساخراً، '
            "ما دام عن المحتوى أو العمل لا عن الشخص.\n"
            f'  "request": طلب أو اقتراح محتوى أو خدمة من {voice["owner"]}.\n'
            f'  "question": سؤال موجّه إلى {voice["owner"]} أو عن المحتوى، بلا شكوى.\n'
            '  "abuse": تنمر أو إساءة شخصية: شتم، ألفاظ نابية، سخرية من الشكل أو الصوت أو اللهجة أو الأصل أو العائلة، '
            "تحقير أو تهديد أو دعاء بالشر على شخص - سواء كان موجّهاً لصاحب الحساب أو مذيعيه أو ضيوفه أو لمعلّق آخر. "
            'الفرق: "المحتوى ضعيف وممل" = criticism، "وجهك يجيب الهم يا فاشل" = abuse.\n'
            '  "reaction": تفاعل مع الحدث أو الخبر نفسه وليس مع القناة: دعاء، تعاطف، فرح أو غضب من الحدث، '
            'رأي في الفرق أو التحكيم أو الأطراف. مثال: "الله ينتقم من المعتدين" أو "الحكم ظلم الهلال" = reaction و neutral.\n'
            '  "spam": إعلانات، روابط، أرقام تواصل، «متابعة متبادلة»، ترويج لحساب أو منتج آخر.\n'
            '  "other": كلام لا علاقة له، أو تعليق لا يمكن فهمه بثقة (إيموجي وحيد بلا سياق، ردّ على شخص لا نراه) - لا تخمّن.\n'
            f"{saudi_context.audience_guide()}"
            "المنشورات (اقرأ كل تعليق في سياق منشوره):\n"
            f"{post_lines}\n"
            "كل سطر بالشكل: رقم | رمز المنشور | نص التعليق.\n"
            f"{lines}\n"
            'أعد كائن JSON فقط يربط كل رقم بنتيجته، مثال: {"0": {"s": "positive", "i": "praise"}}'
        )
        try:
            mapping = json.loads(llm_client.generate_json(prompt))
        except (llm_client.MissingApiKeyError, llm_client.QuotaExhaustedError, llm_client.DeadlineExceededError) as e:
            logger.warning("Audience classification stopped: %s", e)  # the rest wait for the next run
            break
        except Exception:
            logger.exception("Audience classification batch failed")
            continue
        now = db.utcnow()
        updates = []
        for n, (comment_id, _, _) in enumerate(batch):
            label = mapping.get(str(n)) if isinstance(mapping, dict) else None
            if not isinstance(label, dict):
                continue
            s, intent = label.get("s"), label.get("i")
            if s in SENTIMENTS and intent in INTENTS:  # anything else stays unclassified
                if intent in OWNER_NEUTRAL_INTENTS:
                    s = "neutral"
                updates.append({"cid": comment_id, "s": s, "i": intent, "at": now})
        if updates:
            with db.get_engine().begin() as conn:
                conn.execute(
                    update(db.audience_comments)
                    .where(db.audience_comments.c.comment_id == bindparam("cid"))
                    .values(sentiment=bindparam("s"), intent=bindparam("i"), classified_at=bindparam("at")),
                    updates,
                )
            classified += len(updates)
    if classified:
        clear_cache()
    return classified


# ---------------------------------------------------------------------------
# Summary
# ---------------------------------------------------------------------------


def _shares(rows: list[dict[str, Any]]) -> dict[str, Any]:
    classified = [r for r in rows if r["sentiment"] is not None]
    counts = Counter(r["sentiment"] for r in classified)
    enough = len(classified) >= MIN_FOR_SHARE
    share = lambda k: round(counts[k] / len(classified), 4) if enough else None  # noqa: E731
    return {
        "comments": len(rows),
        "classified": len(classified),
        # About the demo tenant / the channel / its content (not reactions to the news, not off-topic):
        # the meaningful base for "how does the audience feel about us".
        "directed": sum(1 for r in classified if r["intent"] not in OWNER_NEUTRAL_INTENTS),
        "positive": counts["positive"],
        "negative": counts["negative"],
        "neutral": counts["neutral"],
        "positive_share": share("positive"),
        "negative_share": share("negative"),
        # (positive - negative) / classified, -1..1
        "net_sentiment": round((counts["positive"] - counts["negative"]) / len(classified), 4) if enough else None,
    }


def _comment_rows(days: int, platform: str | None) -> list[dict[str, Any]]:
    a, v, c = db.audience_comments.c, db.videos.c, db.channels.c
    stmt = (
        select(a.comment_id, a.platform, a.video_id, a.text, a.published_at, a.like_count, a.sentiment, a.intent,
               c.entity_key, c.name_ar.label("channel_name_ar"), v.url)
        .join(db.videos, a.video_id == v.video_id)
        .join(db.channels, v.channel_id == c.channel_id)
        .where(a.published_at >= db.utcnow() - timedelta(days=days), tenancy.owns(v.channel_id))
    )
    if platform:
        stmt = stmt.where(a.platform == platform)
    with db.get_engine().connect() as conn:
        return [r._asdict() for r in conn.execute(stmt)]


def _follower_growth(days: int, platform: str | None) -> list[dict[str, Any]]:
    f, c = db.follower_snapshots.c, db.channels.c
    stmt = (
        select(f.channel_id, f.captured_at, f.followers, c.platform, c.entity_key, c.name_ar)
        .join(db.channels, f.channel_id == c.channel_id)
        .where(f.captured_at >= db.utcnow() - timedelta(days=days), tenancy.owns(f.channel_id))
        .order_by(f.channel_id, f.captured_at)
    )
    if platform:
        stmt = stmt.where(c.platform == platform)
    series: dict[str, list[Any]] = {}
    with db.get_engine().connect() as conn:
        for r in conn.execute(stmt):
            series.setdefault(r.channel_id, []).append(r)
    out = []
    for points in series.values():
        first, last = points[0], points[-1]
        span_days = (db.as_utc(last.captured_at) - db.as_utc(first.captured_at)).total_seconds() / 86400
        out.append({
            "platform": first.platform,
            "entity_key": first.entity_key,
            "name_ar": first.name_ar,
            "first_at": db.as_utc(first.captured_at),
            "last_at": db.as_utc(last.captured_at),
            "first": first.followers,
            "last": last.followers,
            # Growth needs two measurements a meaningful time apart - otherwise null, never 0.
            "change": last.followers - first.followers if len(points) > 1 and span_days >= 0.5 else None,
            "change_pct": round((last.followers - first.followers) / first.followers, 5)
            if len(points) > 1 and span_days >= 0.5 and first.followers else None,
            "points": [{"at": db.as_utc(p.captured_at), "followers": p.followers} for p in points],
        })
    out.sort(key=lambda g: g["last"], reverse=True)
    return out


def build_summary(days: int = 30, platform: str | None = None) -> dict[str, Any]:
    rows = _comment_rows(days, platform)

    by_channel = []
    grouped: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for r in rows:
        grouped.setdefault((r["platform"], r["entity_key"]), []).append(r)
    for (p, key), group in grouped.items():
        by_channel.append({"platform": p, "entity_key": key, "name_ar": group[0]["channel_name_ar"], **_shares(group)})
    by_channel.sort(key=lambda x: x["comments"], reverse=True)

    classified = [r for r in rows if r["intent"] is not None]
    intents = []
    for intent, label in INTENTS.items():
        group = [r for r in classified if r["intent"] == intent]
        if not group:
            continue
        top = sorted(group, key=lambda r: r["like_count"] or 0, reverse=True)[:EXAMPLES_PER_INTENT]
        intents.append({
            "intent": intent,
            "label_ar": label,
            "sensitive": intent in SENSITIVE_INTENTS,
            "count": len(group),
            "share": round(len(group) / len(classified), 4) if len(classified) >= MIN_FOR_SHARE else None,
            "examples": [
                {"text": r["text"][:280], "url": r["url"], "platform": r["platform"],
                 "channel_name_ar": r["channel_name_ar"], "like_count": r["like_count"], "sentiment": r["sentiment"]}
                for r in top
            ],
        })
    intents.sort(key=lambda x: x["count"], reverse=True)

    per_post: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        per_post.setdefault(r["video_id"], []).append(r)
    discussed = []
    for video_id, group in sorted(per_post.items(), key=lambda kv: len(kv[1]), reverse=True)[:5]:
        video = repository.get_video(video_id)
        if video:
            video.pop("snapshots", None)
            discussed.append({"video": video, **_shares(group)})

    return {
        "generated_at": db.utcnow(),
        "days": days,
        "platform": platform,
        "totals": _shares(rows),
        "by_channel": by_channel,
        "intents": intents,
        "discussed_posts": discussed,
        "follower_growth": _follower_growth(days, platform),
    }


def summary(days: int = 30, platform: str | None = None) -> dict[str, Any]:
    """Cached for CACHE_TTL_SECONDS per (tenant, days, platform)."""
    key = (tenancy.current(), days, platform)
    now = time.monotonic()
    with _lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < CACHE_TTL_SECONDS:
            return hit[1]
    result = build_summary(days, platform)
    with _lock:
        _cache[key] = (now, result)
    return result


# ---------------------------------------------------------------------------
# Human review: blind labels and measured accuracy
# ---------------------------------------------------------------------------
#
# A reviewer labels comments WITHOUT seeing the agent's label (no anchoring); the
# agent's accuracy is then measured on every comment both have labeled. Same
# definitions as the classifier, including "reaction"/"other" => neutral toward the broadcaster.

MIN_FOR_ACCURACY = 30  # below this the numbers are shown as preliminary


def review_queue(limit: int = 1) -> list[dict[str, Any]]:
    """Next agent-classified comments with no human label yet - text only, never the agent's label."""
    a, l, v, c = db.audience_comments.c, db.audience_labels.c, db.videos.c, db.channels.c
    stmt = (
        select(a.comment_id, a.text, a.platform, c.name_ar.label("channel_name_ar"), v.url, v.title)
        .join(db.videos, a.video_id == v.video_id)
        .join(db.channels, v.channel_id == c.channel_id)
        .outerjoin(db.audience_labels, l.comment_id == a.comment_id)
        .where(a.sentiment.isnot(None), l.comment_id.is_(None), tenancy.owns(v.channel_id))
        .order_by(func.substr(a.comment_id, -3), a.comment_id)  # spread across posts/accounts, deterministic
        .limit(limit)
    )
    with db.get_engine().connect() as conn:
        return [r._asdict() for r in conn.execute(stmt)]


def save_label(comment_id: str, sentiment: str, intent: str) -> bool:
    if sentiment not in SENTIMENTS or intent not in INTENTS:
        raise ValueError("invalid label")
    if intent in OWNER_NEUTRAL_INTENTS:
        sentiment = "neutral"
    with db.get_engine().begin() as conn:
        exists_ = conn.execute(
            select(db.audience_comments.c.comment_id)
            .join(db.videos, db.videos.c.video_id == db.audience_comments.c.video_id)
            .where(db.audience_comments.c.comment_id == comment_id, tenancy.owns(db.videos.c.channel_id))
        ).first()
        if not exists_:
            return False
        db.upsert(conn, db.audience_labels,
                  [{"comment_id": comment_id, "sentiment": sentiment, "intent": intent, "labeled_at": db.utcnow()}],
                  "comment_id", ["sentiment", "intent", "labeled_at"])
    return True


def _scores(pairs: list[tuple[str, str]], classes: list[str]) -> dict[str, Any]:
    """Accuracy, macro-F1, Cohen's kappa and per-class precision/recall over (human, model) pairs."""
    n = len(pairs)
    correct = sum(h == m for h, m in pairs)
    per_class, f1s = [], []
    for k in classes:
        tp = sum(h == k and m == k for h, m in pairs)
        pred = sum(m == k for _, m in pairs)
        true = sum(h == k for h, _ in pairs)
        if true == 0 and pred == 0:
            continue
        precision = tp / pred if pred else 0.0
        recall = tp / true if true else 0.0
        f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
        f1s.append(f1)
        per_class.append({"label": k, "precision": round(precision, 3), "recall": round(recall, 3), "f1": round(f1, 3), "support": true})
    p_o = correct / n
    p_e = sum((sum(h == k for h, _ in pairs) / n) * (sum(m == k for _, m in pairs) / n) for k in classes)
    kappa = (p_o - p_e) / (1 - p_e) if p_e < 1 else 1.0
    return {
        "accuracy": round(p_o, 3),
        "macro_f1": round(sum(f1s) / len(f1s), 3) if f1s else None,
        "kappa": round(kappa, 3),
        "per_class": per_class,
    }


def accuracy() -> dict[str, Any]:
    a, l, v = db.audience_comments.c, db.audience_labels.c, db.videos.c
    with db.get_engine().connect() as conn:
        rows = conn.execute(
            select(l.sentiment, l.intent, a.sentiment.label("m_sentiment"), a.intent.label("m_intent"))
            .join(db.audience_comments, a.comment_id == l.comment_id)
            .join(db.videos, v.video_id == a.video_id)
            .where(a.sentiment.isnot(None), tenancy.owns(v.channel_id))
        ).all()
        pending = conn.execute(
            select(func.count()).select_from(db.audience_comments)
            .join(db.videos, v.video_id == a.video_id)
            .outerjoin(db.audience_labels, l.comment_id == a.comment_id)
            .where(a.sentiment.isnot(None), l.comment_id.is_(None), tenancy.owns(v.channel_id))
        ).scalar() or 0
    n = len(rows)
    result: dict[str, Any] = {
        "n": n,
        "pending": pending,
        "min_for_accuracy": MIN_FOR_ACCURACY,
        "preliminary": n < MIN_FOR_ACCURACY,
        "model": llm_client.get_model(),
        "sentiment": None,
        "intent": None,
    }
    if n:
        result["sentiment"] = _scores([(r.sentiment, r.m_sentiment) for r in rows], list(SENTIMENTS))
        result["intent"] = _scores([(r.intent, r.m_intent) for r in rows], list(INTENTS))
    return result


# ---------------------------------------------------------------------------
# Themes: what the audience asks for / criticizes, turned into recommendations
# ---------------------------------------------------------------------------
#
# The LLM groups request + criticism comments into themes and words one actionable
# recommendation per theme. Everything countable is computed here, not by the model:
# members are validated indices into the comments sent, counts and accounts come from
# the data, and a theme needs MIN_THEME_EVIDENCE real comments to be shown.

THEME_KINDS = ("request", "criticism")
MIN_THEME_EVIDENCE = 2
MAX_THEME_INPUT = 300


def _theme_comments(days: int, platform: str | None) -> list[dict[str, Any]]:
    rows = [r for r in _comment_rows(days, platform) if r["intent"] in THEME_KINDS]
    rows.sort(key=lambda r: r["like_count"] or 0, reverse=True)
    return rows[:MAX_THEME_INPUT]


def build_themes(days: int = 30, platform: str | None = None) -> dict[str, Any]:
    from backend.topics import TOPICS

    rows = _theme_comments(days, platform)
    result: dict[str, Any] = {"generated_at": db.utcnow(), "days": days, "platform": platform,
                              "n_comments": len(rows), "themes": [], "status": "ok"}
    if len(rows) < MIN_THEME_EVIDENCE:
        result["status"] = "not_enough_comments"
        return result
    lines = "\n".join(
        f"{i} | {r['intent']} | {r['channel_name_ar']} | {r['text'][:220].replace(chr(10), ' ')}" for i, r in enumerate(rows)
    )
    topics = ", ".join(f'"{k}" ({v})' for k, v in TOPICS.items())
    voice = _voice()
    prompt = (
        f"أنت محلل جمهور {voice['who']}. هذه طلبات الجمهور وانتقاداته ل{voice['posts_of']}.\n"
        "كل سطر: رقم | النوع (request طلب / criticism انتقاد) | القناة | النص.\n"
        f"{lines}\n\n"
        f"{saudi_context.audience_guide()}"
        "جمّعها في 3 إلى 6 مواضيع واضحة، كل موضوع يجمع تعليقات تقول الشيء نفسه تقريباً. لكل موضوع أعد:\n"
        '- "title": عنوان قصير وواضح بالعربية (أقل من 8 كلمات)\n'
        '- "kind": "request" أو "criticism"\n'
        f'- "recommendation": توصية عملية واحدة {voice["team"]} (جملة واحدة تبدأ بفعل، بفصحى سعودية سهلة)\n'
        f'- "topic": أقرب موضوع من القائمة: {topics}\n'
        '- "members": أرقام التعليقات التي تنتمي لهذا الموضوع فقط\n'
        "لا تخترع مواضيع لا تدعمها التعليقات. تجاهل التعليقات التي لا تنتمي لأي موضوع.\n"
        "تجاهل أيضاً أي تعليقات هي في الحقيقة تفاعل مع الخبر أو الحدث نفسه (دعاء، تنديد بطرف، رأي في الحكم أو الفرق) "
        f"وليست طلباً من {voice['owner']} أو انتقاداً لمحتواه.\n"
        'أعد JSON فقط بالشكل: {"themes": [ ... ]}'
    )
    try:
        data = json.loads(llm_client.generate_json(prompt))
    except llm_client.MissingApiKeyError:
        result["status"] = "no_llm"
        return result
    except Exception:
        logger.exception("Audience theme extraction failed")
        result["status"] = "llm_failed"
        return result

    used: set[int] = set()
    for t in (data.get("themes") if isinstance(data, dict) else None) or []:
        if not isinstance(t, dict) or t.get("kind") not in THEME_KINDS:
            continue
        raw_members = t.get("members") if isinstance(t.get("members"), list) else []
        indices = {int(m) for m in raw_members if isinstance(m, int) or (isinstance(m, str) and m.strip().isdigit())}
        members = sorted(m for m in indices if 0 <= m < len(rows) and m not in used)
        if len(members) < MIN_THEME_EVIDENCE:
            continue  # not enough real comments behind it - never shown
        used.update(members)
        group = [rows[m] for m in members]
        accounts = Counter((r["platform"], r["entity_key"], r["channel_name_ar"]) for r in group)
        (top_platform, top_entity, _), _ = accounts.most_common(1)[0]
        result["themes"].append({
            "title": str(t.get("title") or "")[:80],
            "kind": t["kind"],
            "recommendation": str(t.get("recommendation") or "")[:300],
            "topic": t.get("topic") if t.get("topic") in TOPICS else "other",
            "count": len(group),
            "likes": sum(r["like_count"] or 0 for r in group),
            "accounts": [{"platform": p, "entity_key": k, "name_ar": n, "count": c} for (p, k, n), c in accounts.most_common()],
            "main_platform": top_platform,
            "main_entity_key": top_entity,
            "examples": [{"text": r["text"][:200], "url": r["url"], "channel_name_ar": r["channel_name_ar"],
                          "platform": r["platform"], "like_count": r["like_count"]} for r in group[:3]],
        })
    result["themes"].sort(key=lambda t: t["count"], reverse=True)
    return result


# The collector classifies new comments every run, so the exact comment set keeps changing.
# A view's latest analysis stands until this many new requests/criticisms arrive or it gets
# this old - a few more comments rarely change the themes.
THEMES_REDO_NEW_COMMENTS = 15
THEMES_REDO_AFTER = timedelta(days=7)


def _themes_key(platform: str | None, rows: list[dict[str, Any]]) -> str:
    """The comments themselves decide: two windows holding the same comments share one analysis."""
    ids = sorted(r["comment_id"] for r in rows)
    return hashlib.sha1(json.dumps([platform, ids]).encode("utf-8")).hexdigest()


def _themes_view_key(days: int, platform: str | None) -> str:
    """The latest analysis of one view (tenant, period, platform), whatever comments it held."""
    return hashlib.sha1(json.dumps(["view", tenancy.current(), days, platform]).encode("utf-8")).hexdigest()


def themes(days: int = 30, platform: str | None = None) -> dict[str, Any]:
    """One LLM call per view until there is something new to say, saved in the database.

    The same comments always give the saved result back - across page loads, restarts and
    seed imports. Otherwise the view's latest analysis is reused while fewer than
    THEMES_REDO_NEW_COMMENTS new comments arrived since and it is younger than THEMES_REDO_AFTER;
    `new_comments` says how many it hasn't seen. Failures (no key, model down) are not saved,
    so the next call retries.
    """
    rows = _theme_comments(days, platform)
    ids = {r["comment_id"] for r in rows}
    key, view_key = _themes_key(platform, rows), _themes_view_key(days, platform)
    t = db.audience_themes.c
    with db.get_engine().connect() as conn:
        saved = {r.cache_key: r for r in conn.execute(
            select(t.cache_key, t.result, t.created_at).where(t.cache_key.in_([key, view_key])))}
    if key in saved:
        return {**json.loads(saved[key].result), "days": days, "from_cache": True, "new_comments": 0}
    if view_key in saved:
        latest = json.loads(saved[view_key].result)
        new = len(ids - set(latest.pop("comment_ids", [])))
        fresh = db.utcnow() - db.as_utc(saved[view_key].created_at) < THEMES_REDO_AFTER
        if latest.get("status") == "ok" and fresh and new < THEMES_REDO_NEW_COMMENTS:
            return {**latest, "days": days, "from_cache": True, "new_comments": new}
    result = build_themes(days, platform)
    if result["status"] in ("ok", "not_enough_comments"):
        now = db.utcnow()
        rows_out = [
            {"cache_key": key, "result": json.dumps(result, ensure_ascii=False, default=str), "created_at": now},
            {"cache_key": view_key, "result": json.dumps({**result, "comment_ids": sorted(ids)}, ensure_ascii=False, default=str),
             "created_at": now},
        ]
        with db.get_engine().begin() as conn:
            db.upsert(conn, db.audience_themes, rows_out, "cache_key", ["result", "created_at"])
    return {**result, "from_cache": False, "new_comments": 0}


def reset_classification(intents: list[str]) -> int:
    """Mark the current tenant's comments with these intents unclassified, so the next runs label them
    again with today's categories (e.g. bullying split out of criticism). Human labels are kept."""
    a, v = db.audience_comments.c, db.videos.c
    owned = select(v.video_id).where(tenancy.owns(v.channel_id))
    with db.get_engine().begin() as conn:
        n = conn.execute(
            update(db.audience_comments)
            .where(a.intent.in_(intents), a.video_id.in_(owned))
            .values(sentiment=None, intent=None, classified_at=None)
        ).rowcount
    clear_cache()
    return n

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    parser = argparse.ArgumentParser(description="Classify collected audience comments with the LLM.")
    parser.add_argument("--limit", type=int, default=500, help="comments to classify")
    parser.add_argument("--reclassify", nargs="+", choices=list(INTENTS), metavar="INTENT",
                        help="first mark comments with these intents unclassified (e.g. criticism other)")
    args = parser.parse_args()
    db.init_db()
    if args.reclassify:
        print(f"Marked {reset_classification(args.reclassify)} comment(s) for reclassification.")
    print(f"Classified {classify_pending(args.limit)} comment(s).")
