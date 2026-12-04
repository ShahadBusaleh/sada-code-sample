"""Pydantic models for the JSON shapes documented in AGENT_SPEC.md.

Field names here are load-bearing: the "Shared rules" section of AGENT_SPEC.md
requires every agent to use the exact field names it documents so the four
tasks stay independent of each other's in-progress code. Do not rename.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Field


# ---------------------------------------------------------------------------
# Task 1 — Behavior Analysis Agent
# ---------------------------------------------------------------------------


class AccountExample(BaseModel):
    """A pattern in one account's own raw numbers (views on YouTube, impressions on X, likes+comments on Instagram)."""

    name_ar: str
    platform: str
    posts: int  # this account's posts in the slice
    usual: int  # the account's typical post
    typical: int  # the typical post of the slice in this account
    ratio: float  # typical / usual


class Pattern(BaseModel):
    pattern_id: str
    pattern: str
    supporting_metric: str
    confidence: float
    affected_content_types: list[str]
    # Additive metadata (not in AGENT_SPEC.md's minimal shape) so Tasks 2/3 can
    # match a pattern programmatically instead of parsing the Arabic text.
    # "platform_reach_real" / "awj_sada_real" are descriptive season-level patterns
    # from two datasets of the full project that aren't in this sample.
    # "content_type_real" / "timing_real" / "topic_real" / "channel_topic_real" /
    # "platform_content_real" come from collected YouTube, Instagram and X posts
    # (backend.repository.analysis_records(), see analyze_real_data) scored on
    # performance_index - the per-post-record counterpart to the dimensions
    # above, usable by the optimizer the same way the synthetic ones are.
    dimension: Literal[
        "content_type", "timing", "topic_platform", "platform_reach_real", "awj_sada_real",
        "content_type_real", "timing_real", "topic_real", "channel_topic_real", "platform_content_real",
    ]
    slice_key: str
    lift_pct: float
    source: str = "synthetic_seed_engagement_records"
    # Real-data patterns only (analyze_real_data): posts in the slice, FDR-adjusted p-value,
    # and the slice's typical post / the rest's typical post.
    sample_size: int | None = None
    q_value: float | None = None
    typical_ratio: float | None = None
    # Display fields for the dashboard, so it never has to parse the Arabic sentence:
    # a short heading ("قناة صدى الأولى · وثائقي وثقافة"), the platform it is about, what was
    # measured ("مرات الظهور"), how many posts it was compared against, and - platform
    # share patterns only - the platform's share of the season total in percent.
    title: str | None = None
    platform: str | None = None
    metric_ar: str | None = None
    n_rest: int | None = None
    share_pct: float | None = None
    computed_at: str | None = None  # ISO-8601 UTC time of the run that produced this pattern
    # Per-post patterns: the finding in each account's own numbers, and how many of the accounts
    # with enough posts in the slice point the same way (a pattern, not one account's quirk).
    account_examples: list[AccountExample] | None = None
    accounts_agree: int | None = None
    accounts_total: int | None = None


# ---------------------------------------------------------------------------
# Task 2 — Content & Publishing Optimizer Agent
# ---------------------------------------------------------------------------


class DraftContent(BaseModel):
    # Bounded: the optimizer scores every variant x platform x account x slot.
    content_type: str = Field(max_length=40)
    topic: str = Field(max_length=40)
    variants: list[Annotated[str, Field(max_length=1000)]] | None = Field(default=None, max_length=8)
    platform_options: list[Annotated[str, Field(max_length=20)]] = Field(default_factory=list, max_length=6)
    # Seed text for LLM variant generation when `variants` is omitted; read by
    # content_optimizer_agent._generate_variants_via_llm via draft.get("original_text").
    original_text: str | None = Field(default=None, max_length=2000)
    # Optional writing tone (e.g. "تفاعلي" / "رسمي" / "إخباري") passed to the
    # LLM variant-generation prompt; ignored when `variants` is supplied.
    tone: str | None = Field(default=None, max_length=40)
    # team.md Task 1 "on real data": optional account entity_keys (see
    # backend/channel_registry.py, GET /api/channels) to recommend a specific
    # account from, additive only - when omitted, behavior is unchanged.
    channel_options: list[Annotated[str, Field(max_length=40)]] = Field(default_factory=list, max_length=30)


class RankedAlternative(BaseModel):
    variant: str
    platform: str
    time_window: str
    predicted_engagement: float
    evidence: list[str]
    # Set only when the draft supplied channel_options.
    channel: str | None = None


class OptimizerEvidence(BaseModel):
    pattern_id: str
    pattern: str
    note: str | None = None


class OptimizationResult(BaseModel):
    recommended_variant: str
    predicted_engagement: float
    recommended_platform: str
    recommended_time: str
    ranked_alternatives: list[RankedAlternative]
    evidence: list[OptimizerEvidence]
    low_confidence: bool = False
    # Set only when the draft supplied channel_options (team.md Task 1 "on real data").
    recommended_channel: str | None = None


# ---------------------------------------------------------------------------
# Task 3 — Alerts & Diagnosis Agent, diagnosis step (RAG-grounded)
# ---------------------------------------------------------------------------


class ContributingFactor(BaseModel):
    reason: str
    supporting_metric: str
    evidence_source_title: str
    evidence_url_or_ref: str
    confidence: float


class DiagnosisResult(BaseModel):
    diagnosis: str
    contributing_factors: list[ContributingFactor]
    recommendations: list[str]
    low_confidence: bool = False
    # True when the wording was reused from an earlier diagnosis of the same evidence (no LLM call).
    from_cache: bool = False


# ---------------------------------------------------------------------------
# Task 4 — Live Clip Detection Agent
# ---------------------------------------------------------------------------


class BroadcastSignalPoint(BaseModel):
    timestamp_seconds: int
    engagement_level: float


class BroadcastSegment(BaseModel):
    start_seconds: int
    end_seconds: int
    label: str


class ClipOpportunityDetail(BaseModel):
    start_time: int
    end_time: int
    segment_label: str
    spike_magnitude: float
    confidence: float


class ClipOpportunity(BaseModel):
    clip_opportunity: ClipOpportunityDetail


class BroadcastSnapshot(BaseModel):
    signal: list[BroadcastSignalPoint]
    segments: list[BroadcastSegment]


# ---------------------------------------------------------------------------
# Task 5 — Data Collector Agent (collected YouTube data, see backend/db.py)
# ---------------------------------------------------------------------------


class ChannelOut(BaseModel):
    channel_id: str
    platform: Literal["youtube", "instagram", "x"]
    entity_key: str
    handle: str
    name_ar: str
    title: str | None = None
    subscriber_count: int | None = None
    video_count: int | None = None
    view_count: int | None = None
    updated_at: datetime | None = None
    tracked_videos: int = 0


class VideoOut(BaseModel):
    """A YouTube video or an Instagram post (see `platform`). `title` is the caption on Instagram."""

    video_id: str
    platform: Literal["youtube", "instagram", "x"]
    channel_id: str
    entity_key: str
    channel_name_ar: str
    title: str
    url: str
    published_at: datetime
    duration_seconds: int | None = None
    content_type: Literal["short", "video", "live", "image", "carousel", "text"]
    topic: str
    topic_source: Literal["rule", "llm"]
    view_count: int | None = None
    like_count: int | None = None
    comment_count: int | None = None
    stats_updated_at: datetime | None = None


class VideoPage(BaseModel):
    total: int
    items: list[VideoOut]


class VideoSnapshotOut(BaseModel):
    captured_at: datetime
    view_count: int | None = None
    like_count: int | None = None
    comment_count: int | None = None


class VideoDetail(VideoOut):
    snapshots: list[VideoSnapshotOut]


class CollectorRunOut(BaseModel):
    id: int
    trigger: str
    status: str
    started_at: datetime
    finished_at: datetime | None = None
    new_videos: int | None = 0
    updated_videos: int | None = 0
    snapshots: int | None = 0
    llm_classified: int | None = 0
    quota_units: int | None = 0
    instagram_calls: int | None = 0
    error: str | None = None


class CollectorStatus(BaseModel):
    enabled: bool
    youtube_enabled: bool
    instagram_enabled: bool
    x_enabled: bool = False
    instagram_calls_last_24h: int
    schedule_enabled: bool
    interval_minutes: int
    lookback_days: int
    total_channels: int
    total_videos: int
    total_snapshots: int
    quota_units_last_24h: int
    runs: list[CollectorRunOut]


# --- Task 2 (team.md): Trends & Viral Prediction ---


class TrendingItem(BaseModel):
    video: VideoOut
    views_per_hour: float
    # views_per_hour / the channel's median for videos of the same age bucket.
    velocity_index: float
    viral_score: float = Field(ge=0, le=1)
    # Null when there isn't enough snapshot history to know the channel's growth curve - never guessed.
    predicted_views_7d: int | None = None
    reason: str


class ModelAccuracy(BaseModel):
    method: str
    # Additive: "insufficient_history" until enough videos have both day-1 and day-7
    # snapshots - the score fields below are then null rather than invented.
    status: Literal["ok", "insufficient_history"] = "ok"
    train_window: str | None = None
    test_window: str | None = None
    n_test: int
    n_eligible: int = 0  # videos with both day-1 and day-7 views measured
    mape: float | None = None  # percent
    baseline_mape: float | None = None  # percent, naive "channel median" baseline
    top10_hit_rate: float | None = None  # 0-1
    beats_baseline: bool | None = None
    computed_at: datetime


# --- Task 3 (team.md): Live dashboard & analytics ---


class AnalyticsTotals(BaseModel):
    posts: int
    views: int  # YouTube views; X impressions when filtered to X. Instagram exposes no views
    likes: int
    comments: int
    engagement_rate: float | None = None  # (likes + comments) / views (YouTube; X impressions when filtered to X)


class PlatformStats(BaseModel):
    platform: Literal["youtube", "instagram", "x"]
    accounts: int
    posts: int
    followers: int
    likes: int
    comments: int


class ChannelStats(BaseModel):
    platform: Literal["youtube", "instagram", "x"]
    entity_key: str
    name_ar: str
    subscriber_count: int | None = None
    posts: int
    views: int | None = None  # YouTube views, X impressions, null on Instagram
    median_performance_index: float
    engagement_rate: float | None = None  # null on Instagram (no views); per impression on X
    # Typical post's views/impressions (interactions on Instagram) per 1,000 followers - compare within a platform.
    median_per_1k_followers: float | None = None


class ContentTypeStats(BaseModel):
    platform: Literal["youtube", "instagram", "x"]
    content_type: str
    posts: int
    # Median of account_index: the typical post of this type vs the account's typical post of any type.
    median_performance_index: float


class TopicStats(BaseModel):
    topic: str
    label_ar: str
    posts: int
    median_performance_index: float


class BestTimeCell(BaseModel):
    platform: Literal["youtube", "instagram", "x"]
    day_of_week: Literal["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
    hour: int  # Riyadh time, 0-23
    median_performance_index: float
    n: int


class BestTimeCoverage(BaseModel):
    """How much history the best-time cells of one platform rest on."""
    platform: Literal["youtube", "instagram", "x"]
    days: int  # from the oldest to the newest post used
    posts: int


class PeriodCount(BaseModel):
    days: int
    posts: int


class AnalyticsSummary(BaseModel):
    generated_at: datetime
    data_as_of: datetime | None = None  # finish time of the last successful collector run
    days: int
    platform: Literal["youtube", "instagram", "x"] | None = None
    # Posts younger than this are left out (not enough time to accumulate engagement).
    min_post_age_days: float
    totals: AnalyticsTotals
    by_platform: list[PlatformStats]
    by_channel: list[ChannelStats]
    by_content_type: list[ContentTypeStats]
    by_topic: list[TopicStats]
    # Computed over everything collected (COLLECTOR_LOOKBACK_DAYS), not just `days`:
    # a single day/hour cell needs many weeks of posts to be judged.
    best_times: list[BestTimeCell]
    best_times_coverage: list[BestTimeCoverage] = []
    # Posts each period filter covers (same platform and age rule), and in all collected history.
    periods: list[PeriodCount] = []
    posts_all: int = 0



# --- Task 4 (team.md): Spikes, drops & root-cause diagnosis ---


class Alert(BaseModel):
    alert_id: str
    kind: Literal["spike", "drop"]
    video: VideoOut
    metric: Literal["views", "interactions"]
    # For detection "level": cumulative metric at the post's current age vs the account's typical value
    # at the same age. For "velocity": metric per hour between the latest snapshots vs the previous ones.
    observed: int
    expected: int
    ratio: float
    severity: Literal["high", "medium"]
    detected_at: datetime
    # Additive fields:
    detection: Literal["level", "velocity"] = "level"
    # level: "same_age" (peers' snapshots at this age) | "plateau" (posts >= 7 days old vs peers' current value)
    basis: Literal["same_age", "plateau", "snapshots"] = "same_age"
    peers: int = 0  # comparable posts behind `expected`
    explanation: str = ""


class VideoDiagnosisRequest(BaseModel):
    video_id: str


# --- Audience analysis (backend/agents/audience_agent.py) ---


class SentimentStats(BaseModel):
    comments: int
    classified: int  # classified by the agent; the rest are unclassified, never counted as neutral
    directed: int = 0  # classified comments about the broadcaster/the channel itself (not reactions to the news)
    positive: int
    negative: int
    neutral: int
    # Shares over classified comments; null when fewer than 10 are classified.
    positive_share: float | None = None
    negative_share: float | None = None
    net_sentiment: float | None = None  # (positive - negative) / classified, -1..1


class AudienceChannel(SentimentStats):
    platform: Literal["youtube", "instagram", "x"]
    entity_key: str
    name_ar: str


class AudienceExample(BaseModel):
    text: str
    url: str
    platform: Literal["youtube", "instagram", "x"]
    channel_name_ar: str
    like_count: int | None = None
    sentiment: Literal["positive", "negative", "neutral"] | None = None


class AudienceIntent(BaseModel):
    intent: Literal["praise", "criticism", "request", "question", "abuse", "reaction", "spam", "other"]
    label_ar: str
    count: int
    share: float | None = None
    sensitive: bool = False  # hurtful (bullying/abuse): the page hides the text until asked
    examples: list[AudienceExample]


class DiscussedPost(SentimentStats):
    video: VideoOut


class FollowerPoint(BaseModel):
    at: datetime
    followers: int


class FollowerGrowth(BaseModel):
    platform: Literal["youtube", "instagram", "x"]
    entity_key: str
    name_ar: str
    first_at: datetime
    last_at: datetime
    first: int
    last: int
    change: int | None = None  # null until two measurements at least half a day apart
    change_pct: float | None = None
    points: list[FollowerPoint]


class AudienceSummary(BaseModel):
    generated_at: datetime
    days: int
    platform: Literal["youtube", "instagram", "x"] | None = None
    totals: SentimentStats
    by_channel: list[AudienceChannel]
    intents: list[AudienceIntent]
    discussed_posts: list[DiscussedPost]
    follower_growth: list[FollowerGrowth]


class ReviewItem(BaseModel):
    """A comment to label blind - the agent's label is deliberately not included."""
    comment_id: str
    text: str
    platform: Literal["youtube", "instagram", "x"]
    channel_name_ar: str
    url: str
    title: str


class ReviewLabel(BaseModel):
    comment_id: str = Field(max_length=64)
    sentiment: Literal["positive", "negative", "neutral"]
    intent: Literal["praise", "criticism", "request", "question", "abuse", "reaction", "spam", "other"]


class ClassScore(BaseModel):
    label: str
    precision: float
    recall: float
    f1: float
    support: int


class LabelScores(BaseModel):
    accuracy: float
    macro_f1: float | None = None
    kappa: float  # Cohen's kappa: agreement beyond chance (0 = chance, 1 = perfect)
    per_class: list[ClassScore]


class AudienceAccuracy(BaseModel):
    n: int  # comments labeled by both a human (blind) and the agent
    pending: int  # agent-classified comments still waiting for a human label
    min_for_accuracy: int
    preliminary: bool
    model: str
    sentiment: LabelScores | None = None
    intent: LabelScores | None = None


class ThemeAccount(BaseModel):
    platform: Literal["youtube", "instagram", "x"]
    entity_key: str
    name_ar: str
    count: int


class ThemeExample(BaseModel):
    text: str
    url: str
    channel_name_ar: str
    platform: Literal["youtube", "instagram", "x"]
    like_count: int | None = None


class AudienceTheme(BaseModel):
    title: str
    kind: Literal["request", "criticism"]
    recommendation: str
    topic: str
    count: int  # real comments behind the theme (validated, at least 2)
    likes: int
    accounts: list[ThemeAccount]
    main_platform: Literal["youtube", "instagram", "x"]
    main_entity_key: str
    examples: list[ThemeExample]


class AudienceThemes(BaseModel):
    generated_at: datetime
    days: int
    platform: Literal["youtube", "instagram", "x"] | None = None
    n_comments: int  # request + criticism comments considered
    status: Literal["ok", "not_enough_comments", "no_llm", "llm_failed"]
    themes: list[AudienceTheme]
    # True when a saved analysis was reused (no LLM call).
    from_cache: bool = False
    # Requests/criticisms that arrived after the reused analysis (it is redone once there are enough).
    new_comments: int = 0


# --- Publishing playbook (backend/playbook.py) ---


class PlaybookContentType(BaseModel):
    content_type: str
    label_ar: str
    multiplier: float  # typical post of this type vs the account's typical post
    n: int
    scope: Literal["topic", "account"]  # chosen within the topic, or account-wide (topic sample too small)


class PlaybookTime(BaseModel):
    day_of_week: Literal["mon", "tue", "wed", "thu", "fri", "sat", "sun"] | None = None
    band: str
    label_ar: str
    multiplier: float
    n: int


class PlaybookOption(BaseModel):
    platform: Literal["youtube", "instagram", "x"]
    entity_key: str
    name_ar: str
    topic_posts: int
    topic_multiplier: float
    typical_reach: int
    expected_reach: int
    relative_reach: float | None = None  # x the typical account on the same platform
    reach_unit_ar: str
    content_type: PlaybookContentType | None = None
    best_time: PlaybookTime | None = None
    confidence: Literal["high", "medium", "low"]
    reasons: list[str]


class PlaybookTopic(BaseModel):
    topic: str
    label_ar: str
    posts: int
    best: PlaybookOption | None = None
    by_platform: list[PlaybookOption]
    options: list[PlaybookOption]


class Playbook(BaseModel):
    generated_at: datetime
    days: int
    min_topic_posts: int
    topics: list[PlaybookTopic]


# --- Draft suggestion (backend/draft_suggest.py) ---


class DraftSuggestRequest(BaseModel):
    topic: str = Field(max_length=40)
    content_type: str = Field(default="video", max_length=20)
    channel_options: list[str] = Field(default_factory=list, max_length=30)
    tone: str | None = Field(default=None, max_length=20)  # "تفاعلي" | "رسمي" | "إخباري"


class DraftExample(BaseModel):
    title: str
    url: str
    channel_name_ar: str
    platform: Literal["youtube", "instagram", "x"]
    performance_index: float


class DraftSuggestion(BaseModel):
    text: str
    source: Literal["ai", "recent_post", "generic"]  # generic = no recent posts on this topic
    based_on: list[DraftExample]


# --- Tracked accounts (backend/accounts.py) ---


class TrackedAccount(BaseModel):
    id: int | None  # None for the demo tenant's accounts, which are managed in backend/channel_registry.py
    platform: Literal["youtube", "instagram", "x"]
    username: str
    handle: str
    name_ar: str
    title: str | None = None
    followers: int | None = None
    posts: int = 0
    last_collected_at: datetime | None = None
    status: Literal["pending", "active", "error"]  # pending = first collection not done yet
    error: str | None = None


class AccountList(BaseModel):
    managed: bool  # true: read-only here
    max_accounts: int | None
    accounts: list[TrackedAccount]


class AddAccountRequest(BaseModel):
    platform: Literal["youtube", "instagram", "x"]
    username: str = Field(min_length=1, max_length=200)  # "@name", "name" or a profile link
    name_ar: str | None = Field(default=None, max_length=200)
