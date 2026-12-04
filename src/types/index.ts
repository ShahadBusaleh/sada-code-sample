export type ActiveView = 'dashboard' | 'optimizer' | 'broadcast' | 'live' | 'audience' | 'accounts';

export interface NotificationItem {
  id: string;
  title: string;
  desc: string;
  time: string;
  unread: boolean;
  type: 'viral' | 'optimize' | 'report';
}

// --- Task 2: Trends & Viral Prediction (mirrors backend/schemas.py) ---

export interface VideoOut {
  video_id: string;
  platform: 'youtube' | 'instagram' | 'x';
  channel_id: string;
  entity_key: string;
  channel_name_ar: string;
  title: string;
  url: string;
  published_at: string;
  duration_seconds: number | null;
  content_type: 'short' | 'video' | 'live' | 'image' | 'carousel' | 'text';
  topic: string;
  topic_source: 'rule' | 'llm';
  view_count: number | null;
  like_count: number | null;
  comment_count: number | null;
  stats_updated_at: string | null;
}

export interface TrendingItem {
  video: VideoOut;
  views_per_hour: number;
  velocity_index: number;
  viral_score: number; // 0-1
  predicted_views_7d: number | null;
  reason: string;
}

export interface ModelAccuracy {
  method: string;
  status: 'ok' | 'insufficient_history';
  train_window: string | null;
  test_window: string | null;
  n_test: number;
  n_eligible: number;
  mape: number | null; // percent
  baseline_mape: number | null; // percent
  top10_hit_rate: number | null; // 0-1
  beats_baseline: boolean | null;
  computed_at: string;
}

// --- Task 3: Live dashboard & analytics (mirrors backend/schemas.py) ---

export type Platform = 'youtube' | 'instagram' | 'x';

export interface AnalyticsSummary {
  generated_at: string;
  data_as_of: string | null;
  days: number;
  platform: Platform | null;
  min_post_age_days: number;
  totals: { posts: number; views: number; likes: number; comments: number; engagement_rate: number | null };
  by_platform: { platform: Platform; accounts: number; posts: number; followers: number; likes: number; comments: number }[];
  by_channel: {
    platform: Platform;
    entity_key: string;
    name_ar: string;
    subscriber_count: number | null;
    posts: number;
    views: number | null;
    median_performance_index: number;
    engagement_rate: number | null;
    median_per_1k_followers: number | null;
  }[];
  by_content_type: { platform: Platform; content_type: string; posts: number; median_performance_index: number }[];
  by_topic: { topic: string; label_ar: string; posts: number; median_performance_index: number }[];
  best_times: { platform: Platform; day_of_week: string; hour: number; median_performance_index: number; n: number }[];
  best_times_coverage?: { platform: Platform; days: number; posts: number }[];
  periods?: { days: number; posts: number }[]; // posts each period filter covers
  posts_all?: number;
}

export interface CollectorRun {
  id: number;
  status: string;
  started_at: string;
  finished_at: string | null;
  error: string | null;
}

export interface CollectorStatus {
  enabled: boolean;
  youtube_enabled: boolean;
  instagram_enabled: boolean;
  schedule_enabled: boolean;
  interval_minutes: number;
  total_videos: number;
  runs: CollectorRun[];
}

// --- Task 4: Spikes, drops & diagnosis ---

export interface Alert {
  alert_id: string;
  kind: 'spike' | 'drop';
  video: VideoOut;
  metric: 'views' | 'interactions';
  observed: number;
  expected: number;
  ratio: number;
  severity: 'high' | 'medium';
  detected_at: string;
  detection: 'level' | 'velocity';
  basis: 'same_age' | 'plateau' | 'snapshots';
  peers: number;
  explanation: string;
}

export interface ContributingFactor {
  reason: string;
  supporting_metric: string;
  evidence_source_title: string;
  evidence_url_or_ref: string;
  confidence: number;
}

export interface DiagnosisResult {
  diagnosis: string;
  contributing_factors: ContributingFactor[];
  recommendations: string[];
  low_confidence: boolean;
  from_cache?: boolean;
}

// --- Live Clip Detection (mirrors backend/schemas.py) ---

export interface BroadcastSignalPoint {
  timestamp_seconds: number;
  engagement_level: number;
}

export interface BroadcastSegment {
  start_seconds: number;
  end_seconds: number;
  label: string;
}

export interface BroadcastSnapshot {
  signal: BroadcastSignalPoint[];
  segments: BroadcastSegment[];
}

export interface ClipOpportunityDetail {
  start_time: number;
  end_time: number;
  segment_label: string;
  spike_magnitude: number;
  confidence: number;
}

export interface ClipOpportunity {
  clip_opportunity: ClipOpportunityDetail;
}

// --- Audience analysis (mirrors backend/schemas.py::AudienceSummary) ---

export interface SentimentStats {
  comments: number;
  classified: number; // the rest are unclassified - never counted as neutral
  directed: number; // about the channel/content itself, not reactions to the news
  positive: number;
  negative: number;
  neutral: number;
  positive_share: number | null; // null when fewer than 10 classified
  negative_share: number | null;
  net_sentiment: number | null; // (positive - negative) / classified
}

export interface AudienceSummary {
  generated_at: string;
  days: number;
  platform: Platform | null;
  totals: SentimentStats;
  by_channel: (SentimentStats & { platform: Platform; entity_key: string; name_ar: string })[];
  intents: {
    intent: 'praise' | 'criticism' | 'request' | 'question' | 'abuse' | 'reaction' | 'spam' | 'other';
    label_ar: string;
    count: number;
    share: number | null;
    sensitive?: boolean; // bullying/abuse: text hidden until the user asks to see it
    examples: {
      text: string;
      url: string;
      platform: Platform;
      channel_name_ar: string;
      like_count: number | null;
      sentiment: 'positive' | 'negative' | 'neutral' | null;
    }[];
  }[];
  discussed_posts: (SentimentStats & { video: VideoOut })[];
  follower_growth: {
    platform: Platform;
    entity_key: string;
    name_ar: string;
    first_at: string;
    last_at: string;
    first: number;
    last: number;
    change: number | null; // null until two measurements half a day apart
    change_pct: number | null;
    points: { at: string; followers: number }[];
  }[];
}

export interface AudienceTheme {
  title: string;
  kind: 'request' | 'criticism';
  recommendation: string;
  topic: string;
  count: number;
  likes: number;
  accounts: { platform: Platform; entity_key: string; name_ar: string; count: number }[];
  main_platform: Platform;
  main_entity_key: string;
  examples: { text: string; url: string; channel_name_ar: string; platform: Platform; like_count: number | null }[];
}

export interface AudienceThemes {
  generated_at: string;
  days: number;
  platform: Platform | null;
  n_comments: number;
  status: 'ok' | 'not_enough_comments' | 'no_llm' | 'llm_failed';
  themes: AudienceTheme[];
  from_cache?: boolean;
  new_comments?: number; // requests/criticisms that arrived after this (reused) analysis
}

export interface LabelScores {
  accuracy: number;
  macro_f1: number | null;
  kappa: number;
  per_class: { label: string; precision: number; recall: number; f1: number; support: number }[];
}

export interface AudienceAccuracy {
  n: number;
  pending: number;
  min_for_accuracy: number;
  preliminary: boolean;
  model: string;
  sentiment: LabelScores | null;
  intent: LabelScores | null;
}

export interface ReviewItem {
  comment_id: string;
  text: string;
  platform: Platform;
  channel_name_ar: string;
  url: string;
  title: string;
}

// Hand-off from an insight (e.g. an audience request) to the content optimizer.
export interface OptimizerDraft {
  text: string;
  topic?: string;
  entityKey?: string;
  contentType?: string;
  source: string; // shown to the user: where this draft came from
}

// --- Publishing playbook (mirrors backend/schemas.py::Playbook) ---

export interface PlaybookOption {
  platform: Platform;
  entity_key: string;
  name_ar: string;
  topic_posts: number;
  topic_multiplier: number;
  typical_reach: number;
  expected_reach: number;
  relative_reach: number | null; // x the typical account on the same platform
  reach_unit_ar: string;
  content_type: { content_type: string; label_ar: string; multiplier: number; n: number; scope: 'topic' | 'account' } | null;
  best_time: { day_of_week: string | null; band: string; label_ar: string; multiplier: number; n: number } | null;
  confidence: 'high' | 'medium' | 'low';
  reasons: string[];
}

export interface PlaybookTopic {
  topic: string;
  label_ar: string;
  posts: number;
  best: PlaybookOption | null;
  by_platform: PlaybookOption[];
  options: PlaybookOption[];
}

export interface Playbook {
  generated_at: string;
  days: number;
  min_topic_posts: number;
  topics: PlaybookTopic[];
}

// --- Tenant accounts and billing (mirrors backend/schemas.py) ---

export interface TrackedAccount {
  id: number | null; // null: the demo tenant's accounts, managed by the team
  platform: Platform;
  username: string;
  handle: string;
  name_ar: string;
  title: string | null;
  followers: number | null;
  posts: number;
  last_collected_at: string | null;
  status: 'pending' | 'active' | 'error';
  error: string | null;
}

export interface AccountList {
  managed: boolean;
  max_accounts: number | null;
  accounts: TrackedAccount[];
}

