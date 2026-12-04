"""Runtime configuration, read once from the environment (and backend/.env if present).

Every production-relevant knob lives here so deployment (see render.yaml) is
purely a matter of setting env vars - no code edits per environment.
"""

from __future__ import annotations

import os
from pathlib import Path

try:
    from dotenv import load_dotenv

    load_dotenv(dotenv_path=Path(__file__).parent / ".env")
except ImportError:
    pass


def _csv(value: str) -> list[str]:
    return [v.strip().rstrip("/") for v in value.split(",") if v.strip()]


ENV = os.environ.get("SADA_ENV", "development")
IS_PRODUCTION = ENV == "production"

CORS_ORIGINS = _csv(os.environ.get("CORS_ORIGINS", "http://localhost:5173"))

# Login (backend/auth.py). The full project signs customers in with Supabase Auth; this sample keeps
# only our own HMAC-signed session tokens. Auth is off unless SADA_REQUIRE_AUTH=true, so the demo
# runs with zero setup and every request acts as the default tenant.
SECRET_KEY = os.environ.get("SADA_SECRET_KEY", "")
TOKEN_TTL_HOURS = float(os.environ.get("SADA_TOKEN_TTL_HOURS", "12"))
AUTH_ENABLED = os.environ.get("SADA_REQUIRE_AUTH", "false").lower() == "true"

# Per-client request budgets (requests / minute).
LLM_RATE_LIMIT_PER_MINUTE = int(os.environ.get("SADA_LLM_RATE_LIMIT_PER_MINUTE", "20"))
# Adding a tracked account (POST /api/accounts) looks it up once on its platform, a paid or quota-counted call.
ACCOUNT_RATE_LIMIT_PER_MINUTE = int(os.environ.get("SADA_ACCOUNT_RATE_LIMIT_PER_MINUTE", "5"))
# Per tenant, per hour: pattern rebuilds and manual collector runs (each ties up the single instance).
HEAVY_RATE_LIMIT_PER_HOUR = int(os.environ.get("SADA_HEAVY_RATE_LIMIT_PER_HOUR", "6"))
# Number of reverse proxies in front of the app that append to X-Forwarded-For
# (1 on Render). 0 = ignore the header and use the socket peer address.
TRUSTED_PROXY_HOPS = int(os.environ.get("SADA_TRUSTED_PROXY_HOPS", "0"))


# --- Database ----------------------------------------------------------------
# Render's Postgres sets DATABASE_URL; locally we fall back to a SQLite file.
_DEFAULT_SQLITE = Path(__file__).parent / "store" / "sada.db"
DATABASE_URL = os.environ.get("DATABASE_URL") or f"sqlite:///{_DEFAULT_SQLITE.as_posix()}"
# Fill an empty database with synthetic demo data on startup (backend/sample_data.py).
DEMO_DATA = os.environ.get("SADA_DEMO_DATA", "true").lower() == "true"

# --- Data Collector agent (YouTube) ------------------------------------------
YOUTUBE_API_KEY = os.environ.get("YOUTUBE_API_KEY", "")
# Rolling window of uploads to track per channel (a national broadcaster's channels can hold hundreds of thousands).
# 180 days covers every weekday/hour slot many times over; the busiest channel uploads ~22 videos/day.
COLLECTOR_LOOKBACK_DAYS = int(os.environ.get("COLLECTOR_LOOKBACK_DAYS", "180"))
COLLECTOR_MAX_VIDEOS_PER_CHANNEL = int(os.environ.get("COLLECTOR_MAX_VIDEOS_PER_CHANNEL", "6000"))
# YouTube API units one run may spend (free daily quota is 10,000).
COLLECTOR_QUOTA_PER_RUN = int(os.environ.get("COLLECTOR_QUOTA_PER_RUN", "600"))
# Videos per run whose rule-based topic is refined by the LLM (0 disables).
COLLECTOR_LLM_CLASSIFY_PER_RUN = int(os.environ.get("COLLECTOR_LLM_CLASSIFY_PER_RUN", "400"))

# --- Data Collector agent (Instagram, Graph API Business Discovery) ----------
META_ACCESS_TOKEN = os.environ.get("META_ACCESS_TOKEN", "")
# The id of *our own* Instagram business account that performs the lookups.
INSTAGRAM_BUSINESS_ACCOUNT_ID = os.environ.get("INSTAGRAM_BUSINESS_ACCOUNT_ID", "")
META_GRAPH_API_VERSION = os.environ.get("META_GRAPH_API_VERSION", "v23.0")
# Once an account's window is backfilled, each run re-reads only this many recent days.
INSTAGRAM_REFRESH_DAYS = int(os.environ.get("INSTAGRAM_REFRESH_DAYS", "7"))
INSTAGRAM_MAX_PAGES_PER_ACCOUNT = int(os.environ.get("INSTAGRAM_MAX_PAGES_PER_ACCOUNT", "10"))

# --- Data Collector agent (Instagram, Scrape Creators) -------------------------
# One API key instead of the Meta setup (agents/scrapecreators_client.py). Billed per request
# in credits; SCRAPECREATORS_CREDITS_PER_RUN is a hard stop for each collector run.
SCRAPECREATORS_API_KEY = os.environ.get("SCRAPECREATORS_API_KEY", "")
SCRAPECREATORS_CREDITS_PER_RUN = int(os.environ.get("SCRAPECREATORS_CREDITS_PER_RUN", "60"))
# "scrapecreators" | "graph". Default: Scrape Creators when its key is set, else the Graph API.
INSTAGRAM_PROVIDER = os.environ.get("INSTAGRAM_PROVIDER") or ("scrapecreators" if SCRAPECREATORS_API_KEY else "graph")
INSTAGRAM_ENABLED = bool(SCRAPECREATORS_API_KEY) if INSTAGRAM_PROVIDER == "scrapecreators" else bool(
    META_ACCESS_TOKEN and INSTAGRAM_BUSINESS_ACCOUNT_ID
)

# --- Data Collector agent (X API v2, app-only bearer token) -------------------
# Pay-per-use: ~$0.005 per post read. Each post is read once (see x_collector.py).
X_BEARER_TOKEN = os.environ.get("X_BEARER_TOKEN", "")
# Hard cap across ALL runs: 6,000 posts ~= $30. Counted from posts already stored.
X_TOTAL_POST_BUDGET = int(os.environ.get("X_TOTAL_POST_BUDGET", "6000"))
X_MAX_POSTS_PER_RUN = int(os.environ.get("X_MAX_POSTS_PER_RUN", "4000"))
# First-run backfill depth per account (also capped by COLLECTOR_LOOKBACK_DAYS).
X_MAX_POSTS_PER_ACCOUNT = int(os.environ.get("X_MAX_POSTS_PER_ACCOUNT", "600"))
X_ENABLED = bool(X_BEARER_TOKEN)

# --- Audience analysis (backend/agents/audience_collector.py, audience_agent.py) -
# YouTube: comment threads for this many recent videos per account per run (1 quota unit each).
AUDIENCE_YT_VIDEOS_PER_RUN = int(os.environ.get("AUDIENCE_YT_VIDEOS_PER_RUN", "3"))
AUDIENCE_YT_COMMENTS_PER_VIDEO = int(os.environ.get("AUDIENCE_YT_COMMENTS_PER_VIDEO", "100"))
# X: replies are billed like posts (~$0.005 each). 0 disables reply collection.
X_REPLY_BUDGET = int(os.environ.get("X_REPLY_BUDGET", "1000"))  # hard cap across all runs, ~$5
AUDIENCE_X_POSTS_PER_RUN = int(os.environ.get("AUDIENCE_X_POSTS_PER_RUN", "10"))  # per account
X_REPLIES_PER_POST = int(os.environ.get("X_REPLIES_PER_POST", "20"))
# Comments classified by the LLM per collector run (batches of 50; 0 disables).
AUDIENCE_LLM_CLASSIFY_PER_RUN = int(os.environ.get("AUDIENCE_LLM_CLASSIFY_PER_RUN", "200"))


# A post enters the analyses once it is this old (its engagement has mostly settled). X posts,
# billed per read and never re-read, are first read at this age, so their counts are the settled ones.
POST_SETTLE_DAYS = float(os.environ.get("POST_SETTLE_DAYS", "1"))

# --- History of the accounts other tenants add (backend/accounts.py) -----------------
# The demo tenant's accounts post many times a day, so a time window fits them (COLLECTOR_LOOKBACK_DAYS).
# A smaller account may post a few times a week: collect back until TENANT_TARGET_POSTS posts - enough for
# the pattern tests (>= 10 posts per slice) - but never past TENANT_MAX_LOOKBACK_DAYS (older posts
# had another audience size and algorithm), and on YouTube/Instagram at least TENANT_MIN_LOOKBACK_DAYS
# so every weekday is covered. On X, billed per post, the post count alone decides.
TENANT_TARGET_POSTS = int(os.environ.get("TENANT_TARGET_POSTS", "200"))
TENANT_MAX_LOOKBACK_DAYS = int(os.environ.get("TENANT_MAX_LOOKBACK_DAYS", "365"))
TENANT_MIN_LOOKBACK_DAYS = int(os.environ.get("TENANT_MIN_LOOKBACK_DAYS", "28"))
TENANT_X_MAX_POSTS_PER_ACCOUNT = int(os.environ.get("TENANT_X_MAX_POSTS_PER_ACCOUNT", "300"))  # per run, ~$1.50

# In-process scheduler. Off by default so local reloads don't burn quota.
COLLECTOR_SCHEDULE_ENABLED = os.environ.get("COLLECTOR_SCHEDULE_ENABLED", "false").lower() == "true"
COLLECTOR_INTERVAL_MINUTES = int(os.environ.get("COLLECTOR_INTERVAL_MINUTES", "30"))


def validate() -> None:
    """Fail fast at startup rather than serving an insecure production instance."""
    if not IS_PRODUCTION:
        return
    if AUTH_ENABLED and len(SECRET_KEY) < 32:
        raise RuntimeError("With SADA_REQUIRE_AUTH=true, production requires SADA_SECRET_KEY (>= 32 characters).")
