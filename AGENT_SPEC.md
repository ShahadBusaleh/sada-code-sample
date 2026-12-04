> **In this code sample** all data is synthetic (`backend/sample_data.py`), for fictional demo accounts. The real dataset and the subscription/payment code are not included.
>
> **Two notes for reading this spec.** (1) "Real" (as in "real patterns" or the `real_youtube` source) means *posts collected from the platforms*, stored in the collector's tables, as opposed to the small hand-built seed file the first MVP used. In this sample those tables hold the synthetic demo data. (2) Figures marked **Results from the full project** were measured on the original project's real data. They are kept to show how the agents performed and cannot be reproduced from this repo.

# Sada — Agent Specification

Each agent lives in its own file under `backend/agents/` (helpers such as `root_cause.py`, the platform clients and `llm_client.py` sit beside them) and returns structured JSON (Pydantic models in `backend/schemas.py`). Field names and JSON shapes here are the contract the backend implements.

Every agent is specified with the same Agentic AI fields: Goal, Input, Trigger, Tools, Data/Context, Reasoning task, Decision, Action/Output, Memory/state, Evidence, Failure/fallback. No agent is a single LLM prompt. Each one visibly chooses between options, uses evidence, and produces a structured decision.

---

## 1. Data Collector Agent

**Files:** `backend/agents/data_collector_agent.py` (orchestration), `youtube_client.py`, `instagram_client.py` + `instagram_collector.py`, `x_client.py` + `x_collector.py`, `audience_collector.py`; Instagram scraper import in `backend/instagram_import.py`; registry in `backend/channel_registry.py`; tables in `backend/db.py`.

- **Goal:** Keep a fresh, real per-post dataset for the tracked accounts, with a stats time series, audience comments and follower counts, so every other agent runs on real data.
- **Input:** The account registry (`backend/channel_registry.py`: `YOUTUBE_CHANNELS`, `INSTAGRAM_ACCOUNTS`, `X_ACCOUNTS`; fictional demo accounts in this sample) plus what is already stored.
- **Trigger:** In-process scheduler every 30 min (production), `POST /api/collector/run`, or the CLI `python -m backend.agents.data_collector_agent [--platform all|youtube|instagram|x] [--budget N]`. Instagram scraper exports are loaded with `python -m backend.instagram_import <file>`.
- **Available tools:**
  - YouTube Data API v3: `channels.list`, `playlistItems.list`, `videos.list`, `commentThreads.list`, 1 quota unit each.
  - Instagram Graph API Business Discovery: public profile and posts of business accounts, about 200 calls/hour.
  - X API v2 (pay-per-use, ≈$0.005 per post or reply read).
  - The LLM (Groq, Gemini or OpenAI, whichever has a key, via `llm_client.py`), for topic classification.
- **Data/context:** Tables `channels`, `videos`, `video_snapshots`, `audience_comments`, `follower_snapshots`, `collector_runs` (Postgres in production, SQLite locally).
- **Reasoning task:** Spend a fixed quota and money budget where it matters most.
- **Decision:**
  - Which channels to page, and when discovery has caught up: 50 consecutive known uploads, or the lookback cutoff.
  - Which YouTube videos are due a stats refresh, by age: under 2 days every 30 min, under 7 days every 2 h, under 30 days daily, older weekly.
  - Which posts to read comments/replies for (the most-viewed recent ones).
  - Which topics to refine with the LLM.
- **Action/output:**
  - Upserted channel and post rows (`platform` = `youtube` / `instagram` / `x`).
  - One `video_snapshots` row per refreshed post, and `follower_snapshots` rows (YouTube every 6 h, Instagram every run, X daily).
  - `audience_comments` rows: text, time and likes only.
  - A `collector_runs` row with status, counts and quota spent.
- **Memory/state:** The database. Runs are incremental, and backfill progress is derived from what's stored.
- **Evidence:** Every stored number is exactly what the API returned at `captured_at`. Hidden metrics stay `NULL`, never 0.
- **Failure/fallback:**
  - Transient errors are retried with backoff.
  - Quota exhaustion ends the run as `partial`; the next run resumes.
  - A failing platform (expired token, rate limit, exhausted X budget) fails only its own step, and the run is marked `partial`.
  - Only one run at a time. A platform without credentials is skipped.
  - No LLM key → topics stay rule-based.

**Content type:** `short` (≤60s, or ≤180s tagged #shorts; the API has no Shorts flag), `video`, `live`, `image`, `carousel`, `text` (X).
**Topics:** `news`, `sports`, `religious`, `national_event`, `economy`, `talk_show`, `documentary`, `entertainment`, `other` (`backend/topics.py`).

**Per platform:**
- **YouTube:** views, likes, comments; refreshed on the age schedule above.
- **Instagram:** likes (`NULL` when hidden) and comments, but **no views, reach or shares** for accounts we don't own. Reels map to `short`. Once an account is backfilled, runs re-read only the last 7 days. Until the Meta token is set up, the data comes from Apify scraper exports (`backend/data/dataset_instagram-scraper_*.json`: 5 accounts, 100 posts each, with their latest comments). The import writes the same rows as the collector, uses the scrape time as the snapshot time, and never overwrites newer stats.
- **X:** each post is read **once**. New posts (`since_id`) are read for every account first; the remaining budget then backfills toward the cutoff one page at a time, always for the account with the shortest history, so a small budget evens the accounts out. The user timeline only reaches an account's ~3,200 latest tweets (under two weeks for a busy news account), so the backfill continues through full-archive search (`/2/tweets/search/all`) from the oldest stored post. Impressions are stored as `view_count`, replies as `comment_count`. Reposts and replies are excluded. `X_TOTAL_POST_BUDGET` and `X_REPLY_BUDGET` are hard stops across all runs.
- **Audience:** YouTube top comments for the most-viewed videos published 1–7 days ago, X replies to the most-seen posts from the last ~7 days, and Instagram comments from the scraper exports. **No author name, handle or id is stored.**

**Analysis input for other agents:** `backend/repository.analysis_records()`. One record per post, with Riyadh-time `publish_hour` / `day_of_week`, `engagement_rate`, and **`performance_index`**: the post's main metric (views on YouTube, impressions on X, likes + comments on Instagram) ÷ its own account + content type's median. Posts too young to compare are excluded. X posts use their age when measured, since they are never re-read.

**Acceptance criteria:** quota exhaustion, concurrent runs, expired tokens, rate limits and the X budget are all tested against simulated APIs (`backend/tests/`).

**Results from the full project** (real YouTube data, 9 channels; not reproducible here): the first run backfilled 60 days (2,901 videos, 131 quota units) and the next run was incremental (19 units). Widening the window to 180 days backfilled 7,777 videos in one run (324 units).

---

## 2. Behavior Analysis Agent

**File:** `backend/agents/behavior_analysis_agent.py`

- **Goal:** Detect engagement patterns across content types, topics, timing, accounts and platforms, and maintain the shared pattern store the other agents read.
- **Input:** `repository.analysis_records()`.
- **Trigger:** Startup, `POST /api/patterns/refresh`, or the CLI.
- **Available tools:** Aggregation over the records; Welch's t-test; Benjamini-Hochberg false discovery rate (FDR) correction.
- **Data/context:** Collected posts only (in this sample: the synthetic demo dataset).
- **Reasoning task:** Find which attributes correlate with a higher or lower `performance_index`, and separate real effects from noise.
- **Decision:** Each slice (and its complement) needs `n ≥ MIN_SAMPLES` (10). Its posts are compared with the rest by Welch's t-test on `log(performance_index)`. Because one refresh tests dozens of slices, the p-values are adjusted with Benjamini-Hochberg, and a slice is surfaced only with `q ≤ FDR_Q` (0.05) and a typical-post lift of at least `MIN_LIFT` (20%, the ratio of medians). (`MIN_T_STAT` = 2.5 applies only to `analyze()`, the original MVP's path over the seed file, which the tests still cover.) Dimensions: content type, publish-hour bucket and day of week, topic, `channel|topic`, and a cross-platform comparison.
- **Action/output:** `Pattern[]`: `{pattern, supporting_metric, confidence, affected_content_types}` plus `pattern_id`, `dimension`, `slice_key`, `lift_pct` and `source` (`real_youtube`, `real_instagram`, `real_x`, `real_all`). Each pattern also shows itself in up to 5 accounts' own raw numbers (`account_examples`: the account's usual post vs. its typical post in the slice, e.g. 4,200 → 3,100 impressions, from accounts with ≥5 posts in the slice) and says how many of them agree with the overall finding (`accounts_agree` / `accounts_total`).
- **Memory/state:** `backend/store/pattern_store.json`. Each run **replaces** the store atomically, so a pattern that stops being significant disappears and readers never see a half-written file. `pattern_id` includes the source, so the same slice on two platforms is two patterns.
- **Evidence:** Each pattern cites its sample size (`sample_size`, `n_rest`), lift, FDR-adjusted `q_value` and Welch t statistic. `confidence` = 1 − q.
- **Failure/fallback:** Too little data for a slice → no pattern for it. No database → no real patterns, never fabricated ones.

---

## 3. Content & Publishing Optimizer Agent

**Files:** `backend/agents/content_optimizer_agent.py`; `backend/draft_suggest.py` (first draft), `backend/playbook.py` (publishing playbook), `backend/saudi_context.py` (Saudi voice and calendar).

- **Goal:** Help write a post and evaluate it before publishing: suggest a first draft, recommend the best variant, account, content type and publish slot, and give one complete publishing decision per topic.
- **Input:** `DraftContent`: caption/headline options, content type, topic, optional `channel_options` (entity keys), tone (`تفاعلي` / `رسمي` / `إخباري`).
- **Trigger:** `POST /api/optimize` and `POST /api/draft/suggest` from the Optimizer view; `GET /api/playbook` from the Dashboard.
- **Available tools:** The pattern store; a scoring function; the LLM to generate 2–4 variants when none are supplied. Every prompt carries a Saudi media voice (light Saudi white dialect for `تفاعلي`, Saudi broadcast MSA for `رسمي` / `إخباري`, never Egyptian or Levantine expressions) and the Riyadh date (Gregorian and approximate Hijri), weekend and Friday prayer, the current season (Ramadan, Eid, Hajj) and any national or Hijri occasion within 21 days, each with how to mark it.
- **Reasoning task:** Score each variant × account × slot against the real patterns, comparing candidates with each other rather than in isolation. A pattern measured on one platform (`real_youtube`, `real_x`, `real_instagram`) only scores candidates for that platform.
- **Decision:** The winning variant, account and time window. Time windows come from the real best hours.
- **Action/output:** `{recommended_variant, predicted_engagement, recommended_platform, recommended_time, ranked_alternatives[], evidence[]}`. `predicted_engagement` is a ranking index (100 = baseline), not a forecast.
- **Memory/state:** Stateless per call.
- **Evidence:** Every recommendation points to the pattern(s) it relied on.
- **Failure/fallback:** No relevant pattern → say so, and fall back to the highest-confidence general pattern (preferring one from the recommended platform), flagged as lower confidence. No LLM available → the original text is scored on its own and the evidence says so; with no original text either, the API answers 503/502/504.
- **Limits:** at most 8 variants, 6 platforms and 30 accounts per request.

**Draft suggestion** (`POST /api/draft/suggest`): picks the best-performing posts on the topic from the last 7 days (30 when the topic is quiet), on the chosen accounts when they have any, ranked by `performance_index` so big accounts don't win by size. The LLM writes a short new post in that vein, told not to copy them or invent facts. Output `DraftSuggestion` = `{text, source: ai|recent_post|generic, based_on[]}`, so the user sees what it is based on. Without an LLM, the strongest recent post's title is the starting point.

**Publishing playbook** (`GET /api/playbook?days=60`): for each topic, every account with ≥5 posts on it is an option. Expected reach = the account's typical post × how the topic performs on that account; content type = the type that does best on that account for the topic (account-wide when the sample is too small); time = the day + time band whose posts beat the account's usual most. Every effect is shrunk toward 1.0 by its sample size, so a few lucky posts can't outrank a well-measured one. Options are ranked by reach relative to the typical account on the same platform, so views and impressions stay comparable. Output `Playbook`: per topic, the best option plus the best option per platform. Pure statistics, no LLM.

---

## 4. Trend & Viral Prediction Agent

**File:** `backend/agents/trend_prediction_agent.py`

- **Goal:** Say what is trending across the tracked accounts right now, how likely each video is to go viral and how many views it will have at day 7, and measure how accurate that prediction is.
- **Input:** YouTube posts and their `video_snapshots`. YouTube only, because prediction needs view counts.
- **Trigger:** `GET /api/trending`, `GET /api/model/accuracy`, or the CLI.
- **Available tools:** Plain statistics (medians, interpolation). No LLM, so every number is reproducible.
- **Reasoning task:**
  - Velocity = views/hour between the last two snapshots. `velocity_index` = velocity ÷ the channel's median velocity at the same age.
  - Viral score (0–1) = 0.60 momentum + 0.25 reach so far + 0.15 content-type track record.
  - Day-7 prediction = current views ÷ the typical share of day-7 views at this age, from finished videos' growth curves.
- **Decision:** Which videos rank as trending, their score, and whether there is enough history to predict at all.
- **Action/output:** `TrendingItem[]` = `{video, views_per_hour, velocity_index, viral_score, predicted_views_7d, reason}`; `ModelAccuracy` = `{method, train_window, test_window, n_test, mape, baseline_mape, top10_hit_rate, computed_at}`.
- **Memory/state:** In-process caches: trending for 60 s, the growth model and the backtest for an hour.
- **Evidence:** Each `reason` quotes the measured velocity and the baseline it is compared with. Accuracy is a temporal backtest on the newest ~20% of videos against a naive "channel median" baseline.
- **Failure/fallback:** Too little history → `predicted_views_7d` is `null` and accuracy reports `insufficient_history`. Never guessed.

---

## 5. Alerts & Diagnosis Agent

**Files:** `backend/agents/alerts_diagnosis_agent.py`, `backend/agents/root_cause.py`

- **Goal:** Find the posts that perform far above or below what is normal for them, then explain why in terms of a decision the team controls, grounded in the account's own history and in comparable real posts, and recommend what to do.
- **Input:** Posts and snapshots for the last `days` (default 7) for detection; a `video_id` (`POST /api/diagnose/video`) for the diagnosis.
- **Trigger:** `GET /api/alerts` (cached 60 s) when the Alerts view loads; clicking an alert or a post runs the diagnosis.
- **Available tools:** Peer comparison and snapshot interpolation; root-cause analysis on the account's last 60 days; retrieval of comparable posts from the database (same platform + account + topic + content type, ±14 days; widened to account + content type when the topic has too few); the pattern store; the LLM for the narrative.
- **Reasoning task:** Two steps, at two costs: detection is pure statistics on every load, the diagnosis runs on click and only it may call the LLM.
  - **Step 1 – Detect.**
    - **Level:** the post's main metric vs. peers (same platform + account + content type) **at the same age**. Posts ≥7 days old are compared on current values ("plateau").
    - **Velocity:** metric per hour between the latest two snapshots vs. the interval before them, to catch a post that suddenly takes off or stalls.
  - **Step 2 – Diagnose.**
    - **Root causes** (`root_cause.py`): check the levers a social team controls. **Burst**: published within 10 min of another post from the same account. **Crowding**: unusually many same-account posts within 3 h. **Timing**: a day/time band where the account usually under-performs. **Format**: a content type that does worse than the account's best type. Each lever's effect is the median account index of posts with the attribute vs. without it, from ≥8 posts per group. A lever counts as a cause only if it costs ≥20% (or pays ≥25%). X posts are only compared once measured ≥3 days after publishing.
    - **Comparables:** compare the post with similar posts on publish hour, duration, title features (question mark, numbers, emoji, length) and engagement rate, instead of restating the metrics as prose.
- **Decision:**
  - Which posts are abnormal: `ratio ≥ 3` → spike, `ratio ≤ 0.33` → drop. `≥ 6` or `≤ 0.15` is high severity.
  - Which factors best explain the outcome. Root causes come first, ranked by how much they cost or pay, so the first one is "the most likely reason"; each carries a concrete decision and the post that proves it.
- **Action/output:**
  - `Alert[]` = `{alert_id, kind, video, metric, observed, expected, ratio, severity, detected_at}`.
  - `DiagnosisResult` = `{diagnosis, contributing_factors[{reason, supporting_metric, evidence_source_title, evidence_url_or_ref, confidence, recommendation, driver}], recommendations[], low_confidence}`. `driver` is the root-cause kind (`burst`, `crowding`, `timing`, `format`) when the factor is one.
- **Memory/state:** Alerts are cached for 60 s. The LLM wording of a diagnosis is saved in the `diagnoses` table with a hash of its evidence, so re-opening an alert costs no model call until the evidence changes.
- **Evidence:** Each alert carries `observed`, `expected` and the ratio. Every diagnosis factor links to real comparable posts (`evidence_url_or_ref` = the post's `url`).
- **Failure/fallback:**
  - Detection: fewer than 5 peers, posts younger than 6 h, or a tiny expected value → no alert.
  - Diagnosis: no comparables → `low_confidence: true`. Never an invented reason. No LLM key, a model error or a malformed reply (all three endpoints) → evidence-only wording built from the same factors.

---

## 6. Audience Analysis Agent

**File:** `backend/agents/audience_agent.py`

- **Goal:** Turn public comments (YouTube, Instagram) and replies (X) into an aggregate picture of the audience: sentiment, what people praise, criticize, ask or request, the recurring themes behind requests and criticism, which posts drive discussion, and follower growth per account. Measure how accurate its own labels are.
- **Input:** `audience_comments` and `follower_snapshots`, joined to posts and channels; `audience_labels` (blind human labels).
- **Trigger:** The collector run (classification); `GET /api/audience/summary`, `GET /api/audience/themes`, `GET /api/audience/accuracy`; the review queue (`GET /api/audience/review/next`, `POST /api/audience/review`).
- **Available tools:** The LLM classifies comments in batches of 50, with Saudi dialect cues (praise, criticism, requests, sarcasm, club banter, patriotic prayers, regional dialect words, emoji and English slang, spam) so it doesn't misread them. The LLM also groups request and criticism comments into themes. Everything else is deterministic aggregation.
- **Reasoning task:** Label each comment's sentiment (`positive` / `negative` / `neutral`) and intent (`praise`, `criticism`, `request`, `question`, `reaction` (to the news itself, not to the broadcaster), `other`). Group requests and criticism into themes, each with a topic, the accounts it concerns and a recommendation.
- **Decision:** Which intents, themes and posts to surface, and whether a sample is large enough to report shares.
- **Action/output:**
  - `AudienceSummary`: per-channel sentiment, intents with example comments, most-discussed posts, follower growth.
  - `AudienceThemes` = `{status, n_comments, themes[{title, kind, recommendation, topic, count, likes, accounts, examples}]}`. A theme is shown only with ≥2 real comments behind it, checked against the data.
  - `AudienceAccuracy` = `{n, pending, preliminary, model, sentiment, intent}`, each with accuracy, macro-F1, Cohen's kappa and per-class scores, measured against blind human labels (the reviewer sees the text only, never the agent's label). Below 30 labels the numbers are marked preliminary.
- **Memory/state:** Labels are stored on `audience_comments` (`sentiment`, `intent`, `classified_at`), human labels in `audience_labels`, and each themes analysis in `audience_themes`, keyed by the exact comment set, so the same comments never cost a second model call.
- **Evidence:** Every share comes with its sample size. Every intent and theme lists real example comments linked to their post.
- **Failure/fallback:** Without an LLM key, or once every key is out of quota, the run stops classifying and the rest wait for the next run; the summary shows `classified < comments`. Unclassified or invalid labels are **never counted as neutral**. Fewer than 10 classified comments → shares are `null`. Themes report `not_enough_comments`, `no_llm` or `llm_failed` instead of guessing, and a failure is not saved, so the next call retries.
- **Privacy:** No author data exists in the database. Output is aggregate only (PDPL).

---

## 7. Live Clip Detection Agent

**File:** `backend/agents/live_clip_detection_agent.py`

- **Goal:** Find engagement spikes during a live broadcast and flag them as social-clip opportunities.
- **Input:** A timestamped engagement signal aligned to broadcast segments. **Currently a simulated signal** (`backend/data/broadcast_mock.json`); there is no live feed yet. The planned feed is live-chat messages per minute and concurrent viewers from the broadcaster's YouTube live streams, in the same shape, so neither the agent nor the page changes.
- **Trigger:** `POST /api/broadcast/detect-clips`, `GET /api/broadcast/signal`, both called by the «لقطات البث المباشر» view (`src/components/LiveClipsView.tsx`), which labels the signal as simulated.
- **Reasoning task:** Separate a real spike from normal fluctuation using a rolling baseline, and tie it to the segment it happened in.
- **Action/output:** `ClipOpportunity[]` = `{start_time, end_time, segment_label, spike_magnitude, confidence}`, ranked.
- **Evidence:** Deviation from the baseline plus the aligned segment.
- **Failure/fallback:** A noisy or flat signal, or a zero baseline → no clips. A posted signal is sorted by time first and capped at 20,000 points.

---

## Shared rules

- Use the exact field names and JSON shapes defined in `backend/schemas.py`. Changes are additive only.
- Every agent returns structured JSON the frontend consumes directly; no free-form prose blobs.
- Every recommendation or diagnosis traces back to a specific number, sample size or real post.
- Missing is never zero: hidden likes, Instagram views and unclassified comments stay `null`.
- Compare platforms only on `performance_index`.
- Every LLM call goes through `backend/agents/llm_client.py`: Groq first, then Gemini, then OpenAI, each only when its key is set, rotating comma-separated keys and fallback models. Each call has a per-request timeout and an overall deadline (`GEMINI_TIMEOUT_SECONDS`, `GEMINI_DEADLINE_SECONDS`; the names are historical, they apply to every provider), so no API request hangs on the model.
- Every prompt that writes for the broadcaster or reads its audience uses `backend/saudi_context.py` (Saudi voice, Riyadh and approximate Hijri calendar, Saudi dialect cues).
