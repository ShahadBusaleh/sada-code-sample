"""Registry of the accounts the Data Collector agent tracks for the demo tenant.

Every account here is fictional: this code sample runs on synthetic data (backend/sample_data.py).
To collect real data, put real handles here and set the platform keys in backend/.env.
`default_topic` is the fallback topic when no keyword rule matches a title (see backend/topics.py).
An entity_key groups one brand's accounts across platforms.
"""

from __future__ import annotations

# The tenant (db.tenants) every account in this registry is collected for.
DEMO_TENANT_ID = "demo"

YOUTUBE_CHANNELS: list[dict[str, str]] = [
    {"entity_key": "demo", "handle": "@SadaDemo", "name_ar": "شبكة صدى الإعلامية", "default_topic": "other"},
    {"entity_key": "demo_one", "handle": "@DemoChannelOne", "name_ar": "قناة صدى الأولى", "default_topic": "other"},
    {"entity_key": "demo_news", "handle": "@DemoNewsTV", "name_ar": "صدى الإخبارية", "default_topic": "news"},
    {"entity_key": "demo_variety", "handle": "@DemoVarietyTV", "name_ar": "صدى المنوعات", "default_topic": "entertainment"},
    {"entity_key": "demo_sports", "handle": "@DemoSportsTV", "name_ar": "صدى الرياضية", "default_topic": "sports"},
    {"entity_key": "demo_quran", "handle": "@DemoQuranTV", "name_ar": "صدى القرآن", "default_topic": "religious"},
    {"entity_key": "demo_sunnah", "handle": "@DemoSunnahTV", "name_ar": "صدى السنة", "default_topic": "religious"},
    {"entity_key": "demo_classics", "handle": "@DemoClassicsTV", "name_ar": "صدى الذكريات", "default_topic": "entertainment"},
    {"entity_key": "demo_radio", "handle": "@DemoRadio", "name_ar": "إذاعة صدى", "default_topic": "religious"},
]

BY_ENTITY = {c["entity_key"]: c for c in YOUTUBE_CHANNELS}

# Instagram accounts, read through Scrape Creators or the Graph API's Business Discovery
# (backend/agents/instagram_collector.py). An unknown handle is skipped and reported in the
# collector run's error field - it never breaks the run.
INSTAGRAM_ACCOUNTS: list[dict[str, str]] = [
    {"entity_key": "demo_one", "username": "demo.one"},
    {"entity_key": "demo_news", "username": "demo.news"},
    {"entity_key": "demo_sports", "username": "demosports"},
    {"entity_key": "demo_variety", "username": "demo.variety"},
    {"entity_key": "demo", "username": "sada.demo"},
]

# X accounts, read with an app-only bearer token (backend/agents/x_collector.py).
# Every account costs up to X_MAX_POSTS_PER_ACCOUNT post reads on its first run, and its
# entity_key must exist in YOUTUBE_CHANNELS.
X_ACCOUNTS: list[dict[str, str]] = [
    {"entity_key": "demo", "username": "SadaDemo"},
    {"entity_key": "demo_one", "username": "DemoChannelOne"},
    {"entity_key": "demo_news", "username": "DemoNews"},
    {"entity_key": "demo_sports", "username": "demosports"},
    {"entity_key": "demo_variety", "username": "DemoVariety"},
]
