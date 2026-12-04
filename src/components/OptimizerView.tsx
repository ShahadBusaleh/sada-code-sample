import { useState, useEffect, useRef } from 'react';
import {
  Wand2, Clock, Trophy, CheckCircle2,
  Loader2, Sparkles, ChevronDown, Copy, Check, AlertTriangle, Radio
} from 'lucide-react';
import { ApiError, apiFetch, describeError } from '../lib/api';
import type { OptimizerDraft } from '../types';

// Mirrors backend/schemas.py::DraftSuggestion.
interface DraftSuggestion {
  text: string;
  source: 'ai' | 'recent_post' | 'generic';
  based_on: { title: string; url: string; channel_name_ar: string; platform: string; performance_index: number }[];
}

interface OptimizerViewProps {
  onNotify?: (title: string, desc?: string, type?: 'success' | 'info') => void;
  initialDraft?: OptimizerDraft | null; // opened from an insight, e.g. an audience request
}

// Mirrors backend/schemas.py::OptimizationResult.
interface RankedAlternative {
  variant: string;
  platform: string;
  channel: string | null;
  time_window: string;
  predicted_engagement: number;
  evidence: string[];
}

interface OptimizerEvidence {
  pattern_id: string;
  pattern: string;
  note: string | null;
}

interface OptimizationResult {
  recommended_variant: string;
  predicted_engagement: number;
  recommended_platform: string;
  recommended_channel: string | null;
  recommended_time: string;
  ranked_alternatives: RankedAlternative[];
  evidence: OptimizerEvidence[];
  low_confidence: boolean;
}

// Mirrors backend/schemas.py::ChannelOut.
interface ChannelOut {
  channel_id: string;
  platform: 'youtube' | 'instagram' | 'x';
  entity_key: string;
  handle: string;
  name_ar: string;
  tracked_videos: number;
}

// Scores are relative to the optimizer's BASELINE_SCORE (content_optimizer_agent.py).
const BASELINE_SCORE = 100;

const TEMPLATES = [
  {
    title: 'تغطية بث مباشر',
    text: 'بث مباشر للحدث اليوم. تابعونا للوقوف على أبرز المستجدات والتفاصيل على الهواء.',
  },
  {
    title: 'لقطة حوارية',
    text: 'الضيف يتحدث في اللقاء عن مستقبل المشاريع الوطنية والتمكين الشامل لكافة فئات المجتمع.',
  },
  {
    title: 'إعلان موجز',
    text: 'ترقبوا بعد قليل التغطية الشاملة والمباشرة عبر كافة المنصات الرقمية.',
  },
];

// Display labels for the platform a channel belongs to. accounts are
// collected on youtube/instagram/x (backend/channel_registry.py).
const PLATFORM_LABELS: Record<string, string> = {
  youtube: 'يوتيوب',
  instagram: 'إنستغرام',
  x: 'إكس',
  snapchat: 'سناب شات',
};

const CONTENT_TYPES = [
  { id: 'video', label: 'فيديو' },
  { id: 'short', label: 'قصير (Shorts/Reels)' },
  { id: 'image', label: 'صورة' },
  { id: 'carousel', label: 'منشور متعدد' },
  { id: 'live', label: 'بث مباشر' },
  { id: 'text', label: 'منشور نصي' },
];

// Matches backend/topics.py::TOPICS exactly - the real topic taxonomy the
// Data Collector agent classifies every post into.
const TOPICS = [
  { id: 'news', label: 'أخبار محلية' },
  { id: 'politics', label: 'سياسة وشؤون دولية' },
  { id: 'sports', label: 'رياضة' },
  { id: 'quran_prayer', label: 'قرآن وصلوات' },
  { id: 'religious', label: 'برامج دينية وفتاوى' },
  { id: 'hajj_umrah', label: 'حج وعمرة' },
  { id: 'national_event', label: 'مناسبات وطنية' },
  { id: 'economy', label: 'اقتصاد وأعمال' },
  { id: 'tech', label: 'تقنية وعلوم' },
  { id: 'health', label: 'صحة وأسلوب حياة' },
  { id: 'tourism', label: 'سياحة ومناطق' },
  { id: 'culture', label: 'ثقافة وتراث وفنون' },
  { id: 'documentary', label: 'وثائقي وتاريخ' },
  { id: 'talk_show', label: 'برامج حوارية' },
  { id: 'drama', label: 'مسلسلات ودراما' },
  { id: 'entertainment', label: 'ترفيه ومسابقات' },
  { id: 'other', label: 'أخرى' },
];

const TONES = ['تفاعلي', 'رسمي', 'إخباري'] as const;
const OTHER_TONE = 'أخرى';
const PLATFORMS = ['youtube', 'instagram', 'x'] as const;

const LOADING_STEPS = [
  { step: 1, text: 'استخراج الأنماط المفتاحية' },
  { step: 2, text: 'توليد المتغيرات عبر نموذج الذكاء الاصطناعي' },
  { step: 3, text: 'حساب التفاعل المتوقع وتحديد التوقيت الأمثل' },
];

// Plain wording of the predicted result vs a typical post on the same accounts.
function liftSentence(score: number): string {
  const lift = Math.round(score - BASELINE_SCORE);
  if (Math.abs(lift) < 5) return 'أداء متوقع مثل المعتاد';
  return lift > 0 ? `أداء متوقع أعلى من المعتاد بـ ${lift}%` : `أداء متوقع أقل من المعتاد بـ ${Math.abs(lift)}%`;
}

export default function OptimizerView({ onNotify, initialDraft }: OptimizerViewProps) {
  const [channels, setChannels] = useState<ChannelOut[]>([]);
  const [channelsLoading, setChannelsLoading] = useState(true);
  const [selectedChannels, setSelectedChannels] = useState<string[]>([]);
  // A draft from the playbook has no text yet: it is written from recent top posts once accounts load.
  const autoSuggest = !!initialDraft && !initialDraft.text;
  const [content, setContent] = useState(autoSuggest ? '' : initialDraft?.text || TEMPLATES[0].text);
  const [suggesting, setSuggesting] = useState(false);
  const [suggestion, setSuggestion] = useState<DraftSuggestion | null>(null);
  const [toneChoice, setToneChoice] = useState<string>('تفاعلي');
  const [customTone, setCustomTone] = useState('');
  // The custom tone is a single word; blank falls back to the default voice.
  const tone = toneChoice === OTHER_TONE ? customTone.trim() || undefined : toneChoice;
  const draftRef = useRef<HTMLTextAreaElement>(null);
  const [contentType, setContentType] = useState(initialDraft?.contentType ?? 'video');
  const [topic, setTopic] = useState(initialDraft?.topic ?? 'national_event');
  const [isLoading, setIsLoading] = useState(false);
  const [loadingStep, setLoadingStep] = useState(0);
  const [result, setResult] = useState<OptimizationResult | null>(null);
  const [submittedText, setSubmittedText] = useState('');
  const [copiedVariant, setCopiedVariant] = useState<string | null>(null);
  const stepTimer = useRef<ReturnType<typeof setInterval> | null>(null);

  useEffect(() => () => {
    if (stepTimer.current) clearInterval(stepTimer.current);
  }, []);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const list = await apiFetch<ChannelOut[]>('/api/channels');
        if (cancelled) return;
        setChannels(list);
        // A draft from an insight targets its account; otherwise nothing is pre-selected and the
        // user picks the accounts. Selection is per platform account (channel_id): the same entity
        // has one per platform.
        const target = initialDraft?.entityKey;
        setSelectedChannels(list.filter((c) => c.entity_key === target).map((c) => c.channel_id));
      } catch (err) {
        if (!cancelled) {
          const { title, desc } = describeError(err);
          onNotify?.(title, desc, 'info');
        }
      } finally {
        if (!cancelled) setChannelsLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const selectedChannelSet = channels.filter((c) => selectedChannels.includes(c.channel_id));
  const selectedEntityKeys = Array.from(new Set(selectedChannelSet.map((c) => c.entity_key)));

  const suggestDraft = async (channelOptions: string[] = selectedEntityKeys) => {
    setSuggesting(true);
    try {
      const res = await apiFetch<DraftSuggestion>('/api/draft/suggest', {
        method: 'POST',
        body: JSON.stringify({ topic, content_type: contentType, channel_options: channelOptions, tone }),
      });
      setContent(res.text);
      setSuggestion(res);
    } catch (err) {
      const { title, desc } = describeError(err);
      onNotify?.(title, desc, 'info');
      if (!content) setContent(TEMPLATES[0].text);
    } finally {
      setSuggesting(false);
    }
  };

  const autoSuggested = useRef(false);
  useEffect(() => {
    if (autoSuggest && !channelsLoading && !autoSuggested.current) {
      autoSuggested.current = true;
      suggestDraft();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [channelsLoading]);

  const channelsByPlatform = Object.fromEntries(
    PLATFORMS.map((p) => [p, channels.filter((c) => c.platform === p)])
  ) as Record<(typeof PLATFORMS)[number], ChannelOut[]>;

  const toggleChannel = (channelId: string) => {
    setSelectedChannels((prev) =>
      prev.includes(channelId) ? prev.filter((x) => x !== channelId) : [...prev, channelId]
    );
  };

  const applyTemplate = (tmpl: (typeof TEMPLATES)[number]) => {
    setContent(tmpl.text);
    setSuggestion(null);
    onNotify?.('تم إدراج القالب في خانة الوصف', `«${tmpl.title}» - عدّله كما تريد ثم اضغط «تحسين واختبار المتغيرات».`, 'info');
    draftRef.current?.focus();
    draftRef.current?.scrollIntoView({ behavior: 'smooth', block: 'center' });
  };

  const handleOptimize = async () => {
    if (isLoading || !content.trim() || selectedChannels.length === 0) return;
    setIsLoading(true);
    setLoadingStep(1);
    // Steps advance while the request is in flight; the last one completes when the response lands.
    stepTimer.current = setInterval(() => setLoadingStep((s) => Math.min(s + 1, LOADING_STEPS.length)), 1500);

    const platformOptions = Array.from(new Set(selectedChannelSet.map((c) => c.platform)));

    try {
      const res = await apiFetch<OptimizationResult>('/api/optimize', {
        method: 'POST',
        body: JSON.stringify({
          content_type: contentType,
          topic,
          platform_options: platformOptions,
          channel_options: selectedEntityKeys,
          original_text: content.trim(),
          tone,
        }),
      });
      setResult(res);
      setSubmittedText(content.trim());
      const winnerLabel =
        channels.find((c) => c.entity_key === res.recommended_channel)?.name_ar ??
        PLATFORM_LABELS[res.recommended_platform] ??
        res.recommended_platform;
      onNotify?.(
        'اكتمل توليد المتغيرات',
        `أفضل صياغة على ${winnerLabel}: ${liftSentence(res.predicted_engagement)}`,
        'success'
      );
    } catch (err) {
      if (!(err instanceof ApiError && err.status === 401)) {
        const { title, desc } = describeError(err);
        onNotify?.(title, desc, 'info');
      }
    } finally {
      if (stepTimer.current) clearInterval(stepTimer.current);
      setIsLoading(false);
      setLoadingStep(0);
    }
  };

  const handleCopy = (key: string, text: string) => {
    navigator.clipboard?.writeText(text);
    setCopiedVariant(key);
    onNotify?.('تم نسخ النص إلى الحافظة', '', 'info');
    setTimeout(() => setCopiedVariant(null), 2000);
  };

  const channelName = (entityKey: string | null) =>
    entityKey ? channels.find((c) => c.entity_key === entityKey)?.name_ar ?? entityKey : null;

  // ranked_alternatives covers every variant × platform × time combo - show each
  // distinct variant other than the winner once, at its best-scoring combo.
  const alternatives = result
    ? result.ranked_alternatives.filter(
        (alt, i, all) =>
          alt.variant !== result.recommended_variant &&
          all.findIndex((a) => a.variant === alt.variant) === i
      )
    : [];

  return (
    <div className="animate-fade-in">
      <div className="grid grid-cols-1 lg:grid-cols-5 gap-6">
        {/* ── Input Panel (Right, 2 cols) ── */}
        <div className="lg:col-span-2 space-y-4">
          {initialDraft && (
            <div className="flex items-start gap-2 p-3 rounded-2xl bg-sky-50 border border-sky-200 text-sky-900">
              <Sparkles className="w-4 h-4 mt-0.5 shrink-0" />
              <p className="text-xs font-arabic leading-relaxed">
                <strong>مسودة من {initialDraft.source}.</strong> عدّل النص إن أردت، ثم اضغط «تحسين واختبار المتغيرات» ليقترح الوكيل أفضل صياغة وحساب ووقت نشر.
              </p>
            </div>
          )}
          {/* Quick Presets */}
          <div className="bg-white border border-slate-200/90 rounded-2xl p-5 shadow-xs">
            <label className="block text-xs font-bold text-slate-500 font-arabic mb-1">
              قوالب صياغة جاهزة
            </label>
            <p className="text-[11px] text-slate-400 font-arabic mb-2.5">
              اختر قالباً لتعبئة «الوصف الأولي للمحتوى» بنص جاهز تبدأ منه بدل الكتابة من الصفر.
            </p>
            <div className="flex flex-wrap gap-2">
              {TEMPLATES.map((tmpl) => (
                <button
                  key={tmpl.title}
                  onClick={() => applyTemplate(tmpl)}
                  title={tmpl.text}
                  className="px-3 py-1.5 bg-slate-50 hover:bg-emerald-50 text-slate-700 hover:text-emerald-800 border border-slate-200 hover:border-emerald-300 rounded-xl text-xs font-bold font-arabic transition-all cursor-pointer"
                >
                  {tmpl.title}
                </button>
              ))}
            </div>
          </div>

          {/* Account Selector (GET /api/channels, grouped by platform) */}
          <div className="bg-white border border-slate-200/90 rounded-2xl p-5 shadow-xs">
            <label className="block text-xs font-bold text-slate-500 font-arabic mb-2.5">
              الحسابات المستهدفة
            </label>
            {channelsLoading ? (
              <div className="flex items-center gap-2 text-xs text-slate-400 font-arabic py-2">
                <Loader2 className="w-3.5 h-3.5 animate-spin" />
                <span>جارٍ تحميل الحسابات...</span>
              </div>
            ) : channels.length === 0 ? (
              <p className="text-xs text-slate-400 font-arabic">لا توجد حسابات متاحة حالياً.</p>
            ) : (
              <div className="space-y-3">
                {PLATFORMS.map((platform) =>
                  channelsByPlatform[platform].length === 0 ? null : (
                    <div key={platform}>
                      <p className="text-[11px] font-bold text-slate-400 font-arabic mb-1.5">
                        {PLATFORM_LABELS[platform]}
                      </p>
                      <div className="flex flex-wrap gap-1.5">
                        {channelsByPlatform[platform].map((c) => {
                          const isSelected = selectedChannels.includes(c.channel_id);
                          return (
                            <button
                              key={c.channel_id}
                              onClick={() => toggleChannel(c.channel_id)}
                              className={`py-1.5 px-2.5 rounded-xl text-xs font-bold border transition-all cursor-pointer font-arabic flex items-center gap-1 ${
                                isSelected
                                  ? 'bg-emerald-700 text-white border-emerald-700 shadow-xs'
                                  : 'bg-slate-50 text-slate-600 border-slate-200 hover:bg-white'
                              }`}
                            >
                              {isSelected && <Check className="w-3 h-3" />}
                              <span>{c.name_ar}</span>
                            </button>
                          );
                        })}
                      </div>
                    </div>
                  )
                )}
              </div>
            )}
          </div>

          {/* Tone & Classification */}
          <div className="bg-white border border-slate-200/90 rounded-2xl p-5 shadow-xs space-y-4">
            <div>
              <label className="block text-xs font-bold text-slate-500 font-arabic mb-2">
                نبرة الصياغة
              </label>
              <div className="grid grid-cols-4 gap-2">
                {[...TONES, OTHER_TONE].map((t) => (
                  <button
                    key={t}
                    onClick={() => setToneChoice(t)}
                    className={`py-1.5 px-3 rounded-xl text-xs font-bold border transition-all cursor-pointer font-arabic ${
                      toneChoice === t
                        ? 'bg-slate-900 text-white border-slate-900'
                        : 'bg-slate-50 text-slate-600 border-slate-200 hover:bg-slate-100'
                    }`}
                  >
                    {t}
                  </button>
                ))}
              </div>
              {toneChoice === OTHER_TONE && (
                <input
                  type="text"
                  value={customTone}
                  // One word only: spaces are dropped as the user types.
                  onChange={(e) => setCustomTone(e.target.value.replace(/\s+/g, ''))}
                  maxLength={20}
                  autoFocus
                  placeholder="اكتب النبرة بكلمة واحدة، مثل: حماسي"
                  className="mt-2 w-full text-right text-xs text-slate-800 placeholder:text-slate-300 bg-slate-50 border border-slate-200 rounded-xl px-3 py-2 font-arabic outline-none focus:border-emerald-500"
                />
              )}
            </div>

            <div className="grid grid-cols-2 gap-3">
              <div>
                <label htmlFor="content-type" className="block text-xs font-bold text-slate-500 font-arabic mb-2">
                  نوع المحتوى
                </label>
                <div className="relative">
                  <select
                    id="content-type"
                    value={contentType}
                    onChange={(e) => setContentType(e.target.value)}
                    className="w-full text-right text-xs font-bold text-slate-700 bg-slate-50 border border-slate-200 rounded-xl px-4 py-2.5 font-arabic appearance-none outline-none focus:border-emerald-500 cursor-pointer"
                  >
                    {CONTENT_TYPES.map((c) => (
                      <option key={c.id} value={c.id}>{c.label}</option>
                    ))}
                  </select>
                  <ChevronDown className="absolute left-3 top-3 w-4 h-4 text-slate-400 pointer-events-none" />
                </div>
              </div>

              <div>
                <label htmlFor="topic" className="block text-xs font-bold text-slate-500 font-arabic mb-2">
                  الموضوع
                </label>
                <div className="relative">
                  <select
                    id="topic"
                    value={topic}
                    onChange={(e) => setTopic(e.target.value)}
                    className="w-full text-right text-xs font-bold text-slate-700 bg-slate-50 border border-slate-200 rounded-xl px-4 py-2.5 font-arabic appearance-none outline-none focus:border-emerald-500 cursor-pointer"
                  >
                    {TOPICS.map((t) => (
                      <option key={t.id} value={t.id}>{t.label}</option>
                    ))}
                  </select>
                  <ChevronDown className="absolute left-3 top-3 w-4 h-4 text-slate-400 pointer-events-none" />
                </div>
              </div>
            </div>
          </div>

          {/* Raw Content Text Area */}
          <div className="bg-white border border-slate-200/90 rounded-2xl p-5 shadow-xs">
            <div className="flex items-center justify-between mb-2">
              <label htmlFor="draft" className="text-xs font-bold text-slate-500 font-arabic">
                الوصف الأولي للمحتوى
              </label>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={() => suggestDraft()}
                  disabled={suggesting || channelsLoading}
                  title="يكتب وصفاً جديداً من أحدث منشوراتك الأعلى أداءً في الموضوع والحسابات المختارة"
                  className="flex items-center gap-1 text-[11px] font-bold text-emerald-700 bg-emerald-50 hover:bg-emerald-100 border border-emerald-200 px-2 py-0.5 rounded-lg font-arabic cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed"
                >
                  {suggesting ? <Loader2 className="w-3 h-3 animate-spin" /> : <Sparkles className="w-3 h-3" />}
                  اقترح وصفاً
                </button>
                <span className={`text-[11px] ${content.length > 280 ? 'text-amber-600 font-bold' : 'text-slate-400'}`}>
                  {content.length} / 280
                </span>
              </div>
            </div>
            <textarea
              ref={draftRef}
              id="draft"
              value={content}
              onChange={(e) => setContent(e.target.value)}
              placeholder={suggesting ? 'يكتب الذكاء الاصطناعي وصفاً من أحدث المنشورات الأعلى أداءً...' : 'اكتب فكرة المنشور الأولية...'}
              rows={4}
              maxLength={2000}
              className="w-full text-right text-sm text-slate-800 placeholder:text-slate-300 bg-slate-50 border border-slate-200 rounded-xl p-3 font-arabic outline-none resize-none focus:border-emerald-500 transition-all leading-relaxed"
            />
            {suggestion && suggestion.based_on.length > 0 && (
              <div className="mt-2">
                <p className="text-[10px] text-slate-400 font-arabic mb-1">
                  {suggestion.source === 'ai' ? 'مستوحى من أحدث منشوراتك الأعلى أداءً في هذا الموضوع:' : 'مبني على أقوى منشور حديث في هذا الموضوع:'}
                </p>
                <ul className="space-y-0.5">
                  {suggestion.based_on.slice(0, 2).map((b) => (
                    <li key={b.url}>
                      <a href={b.url} target="_blank" rel="noreferrer" className="text-[10px] text-slate-500 hover:text-emerald-700 font-arabic line-clamp-1">
                        «{b.title}» · {b.channel_name_ar} · {b.performance_index.toFixed(1)}× المعتاد
                      </a>
                    </li>
                  ))}
                </ul>
              </div>
            )}
            {suggestion?.source === 'generic' && (
              <p className="text-[10px] text-amber-700 font-arabic mt-2">لا توجد منشورات حديثة في هذا الموضوع لاستلهام الوصف منها - اكتب فكرتك.</p>
            )}
          </div>

          {/* CTA Button */}
          <button
            onClick={handleOptimize}
            disabled={isLoading || !content.trim() || selectedChannels.length === 0}
            className="w-full flex items-center justify-center gap-2 bg-emerald-700 hover:bg-emerald-800 disabled:bg-slate-300 text-white font-bold text-base py-3.5 rounded-2xl shadow-sm transition-all active:scale-[0.99] cursor-pointer disabled:cursor-not-allowed font-arabic"
          >
            {isLoading ? (
              <>
                <Loader2 className="w-5 h-5 animate-spin" />
                <span>جارٍ المعالجة...</span>
              </>
            ) : (
              <>
                <Wand2 className="w-5 h-5" />
                <span>تحسين واختبار المتغيرات</span>
              </>
            )}
          </button>
          {selectedChannels.length === 0 && (
            <p className="text-[11px] text-amber-600 font-arabic text-center">اختر حساباً واحداً على الأقل</p>
          )}
        </div>

        {/* ── Results Panel (Left, 3 cols) ── */}
        <div className="lg:col-span-3 space-y-4">
          {isLoading && (
            <div className="min-h-[440px] flex flex-col items-center justify-center bg-white border border-slate-200/90 rounded-2xl p-8 shadow-xs text-center animate-fade-in">
              <div className="relative mb-6">
                <div className="w-16 h-16 rounded-full border-4 border-slate-100" />
                <div className="absolute inset-0 w-16 h-16 rounded-full border-4 border-emerald-600 border-t-transparent animate-spin" />
                <div className="absolute inset-0 flex items-center justify-center">
                  <Sparkles className="w-6 h-6 text-emerald-600" />
                </div>
              </div>

              <h3 className="text-base font-bold text-slate-900 font-arabic mb-1">
                جارٍ تحليل وتوليد المتغيرات
              </h3>
              <p className="text-xs text-slate-400 font-arabic mb-6">
                مطابقة الصياغة مع أنماط التفاعل الرقمي
              </p>

              <div className="w-full max-w-sm space-y-2 text-right">
                {LOADING_STEPS.map((item) => (
                  <div
                    key={item.step}
                    className={`flex items-center justify-between p-2.5 rounded-xl border text-xs font-arabic ${
                      loadingStep >= item.step
                        ? 'bg-emerald-50 border-emerald-200 text-emerald-900 font-bold'
                        : 'bg-slate-50 border-slate-200 text-slate-400'
                    }`}
                  >
                    <span>{item.text}</span>
                    {loadingStep > item.step ? (
                      <CheckCircle2 className="w-4 h-4 text-emerald-600" />
                    ) : loadingStep === item.step ? (
                      <Loader2 className="w-4 h-4 text-emerald-600 animate-spin" />
                    ) : (
                      <span className="w-3.5 h-3.5 rounded-full border border-slate-300" />
                    )}
                  </div>
                ))}
              </div>
            </div>
          )}

          {!isLoading && !result && (
            <div className="min-h-[440px] flex flex-col items-center justify-center bg-white border border-dashed border-slate-200 rounded-2xl p-8 text-center">
              <Wand2 className="w-8 h-8 text-slate-300 mb-3" />
              <h3 className="text-sm font-bold text-slate-700 font-arabic mb-1">لا توجد نتائج بعد</h3>
              <p className="text-xs text-slate-400 font-arabic max-w-xs">
                اكتب وصف المنشور واختر المنصات، ثم اضغط «تحسين واختبار المتغيرات» لتوليد النسخ ومقارنتها.
              </p>
            </div>
          )}

          {!isLoading && result && (
            <div className="space-y-4 animate-slide-up">
              {/* Timing Capsule Widget */}
              <div className="bg-blue-50/60 border border-blue-200/70 rounded-2xl p-4 shadow-xs flex items-center justify-between">
                <div className="flex items-center gap-3">
                  <div className="p-2.5 bg-blue-100 text-blue-700 rounded-xl">
                    <Clock className="w-5 h-5" />
                  </div>
                  <div>
                    <p className="text-xs text-slate-500 font-arabic">
                      التوقيت والمنصة المقترحان للنشر
                    </p>
                    <p className="text-sm font-black text-slate-900 font-arabic mt-0.5">
                      <span className="text-emerald-700">{result.recommended_time}</span>
                    </p>
                  </div>
                </div>

                <span className="flex items-center gap-1 text-xs font-semibold text-blue-700 bg-blue-100 px-2.5 py-1 rounded-full font-arabic">
                  <Radio className="w-3 h-3" />
                  {channelName(result.recommended_channel) ?? PLATFORM_LABELS[result.recommended_platform] ?? result.recommended_platform}
                </span>
              </div>

              {result.low_confidence && (
                <div className="flex items-start gap-2 bg-amber-50 border border-amber-200 rounded-2xl p-3 text-xs text-amber-800 font-arabic">
                  <AlertTriangle className="w-4 h-4 flex-shrink-0 mt-0.5" />
                  <span>
                    ثقة منخفضة: لا يوجد نمط تفاعل مطابق مباشرةً لهذا النوع والموضوع، والتوصية مبنية على أقوى نمط عام متاح.
                  </span>
                </div>
              )}

              {result.predicted_engagement < BASELINE_SCORE - 5 && (
                <div className="flex items-start gap-2 p-3 rounded-2xl bg-amber-50 border border-amber-200 text-amber-900">
                  <AlertTriangle className="w-4 h-4 mt-0.5 shrink-0" />
                  <p className="text-xs font-arabic leading-relaxed">
                    هذه أفضل صياغة بين المقترحات، لكن نوع المحتوى أو الموضوع أو التوقيت المختار يرتبط عادةً بأداء أقل من المعتاد
                    لنفس الحسابات (انظر الأدلة أدناه). جرّب تغيير نوع المحتوى أو الموضوع لرفع الأداء المتوقع.
                  </p>
                </div>
              )}

              {/* 1. Winner Variant Card */}
              <div className="bg-white border-2 border-emerald-600 rounded-2xl p-5 shadow-xs relative overflow-hidden">
                <div className="flex items-center justify-between mb-3">
                  <span className="flex items-center gap-1.5 bg-emerald-600 text-white text-xs font-bold px-3 py-1 rounded-full shadow-2xs font-arabic">
                    <Trophy className="w-3.5 h-3.5" />
                    أفضل صياغة · {liftSentence(result.predicted_engagement)}
                  </span>

                  <button
                    onClick={() => handleCopy('winner', result.recommended_variant)}
                    className="flex items-center gap-1 text-xs font-bold text-emerald-700 hover:text-emerald-900 bg-emerald-50 hover:bg-emerald-100 border border-emerald-200 px-2.5 py-1 rounded-lg transition-colors cursor-pointer font-arabic"
                  >
                    {copiedVariant === 'winner' ? (
                      <>
                        <Check className="w-3.5 h-3.5" />
                        <span>تم النسخ</span>
                      </>
                    ) : (
                      <>
                        <Copy className="w-3.5 h-3.5" />
                        <span>نسخ</span>
                      </>
                    )}
                  </button>
                </div>

                <div className="bg-emerald-50/50 border border-emerald-100 rounded-xl p-4 mb-3">
                  <p className="text-sm text-slate-800 font-arabic leading-relaxed whitespace-pre-line text-right font-medium">
                    {result.recommended_variant}
                  </p>
                </div>

                {/* Rationale - evidence from the pattern store */}
                <div className="pt-2.5 border-t border-emerald-100 space-y-1.5">
                  {result.evidence.map((ev) => (
                    <div key={ev.pattern_id + ev.pattern} className="flex items-start gap-1.5 text-xs text-slate-500 font-arabic">
                      <CheckCircle2 className="w-3.5 h-3.5 text-emerald-600 flex-shrink-0 mt-0.5" />
                      <span>{ev.pattern}</span>
                    </div>
                  ))}
                </div>
              </div>

              {/* 2. Original Version Card */}
              <div className="bg-white border border-slate-200/90 rounded-2xl p-4 shadow-xs">
                <div className="flex items-center justify-between mb-2">
                  <span className="text-xs font-bold text-slate-500 bg-slate-100 px-2.5 py-0.5 rounded-full font-arabic">
                    النسخة الأصلية
                  </span>
                  <button
                    onClick={() => handleCopy('original', submittedText)}
                    className="p-1 text-slate-400 hover:text-slate-700 transition-colors"
                    title="نسخ"
                  >
                    {copiedVariant === 'original' ? <Check className="w-3.5 h-3.5 text-emerald-600" /> : <Copy className="w-3.5 h-3.5" />}
                  </button>
                </div>
                <p className="text-xs text-slate-600 font-arabic leading-relaxed bg-slate-50/70 p-3 rounded-xl border border-slate-100 text-right">
                  {submittedText}
                </p>
              </div>

              {/* 3. Alternative Versions */}
              {alternatives.map((alt, i) => (
                <div key={alt.variant} className="bg-white border border-slate-200/90 rounded-2xl p-4 shadow-xs">
                  <div className="flex items-center justify-between mb-2">
                    <div className="flex items-center gap-2 flex-wrap">
                      <span className="text-xs font-bold text-slate-700 font-arabic">
                        نسخة بديلة {i + 1}
                      </span>
                      <span className="text-[11px] font-semibold text-blue-700 bg-blue-50 px-2 py-0.5 rounded font-arabic">
                        {liftSentence(alt.predicted_engagement)}
                      </span>
                      <span className="text-[11px] text-slate-400 font-arabic">
                        {channelName(alt.channel) ?? PLATFORM_LABELS[alt.platform] ?? alt.platform} · {alt.time_window}
                      </span>
                    </div>
                    <button
                      onClick={() => handleCopy(`alt-${i}`, alt.variant)}
                      className="p-1 text-slate-400 hover:text-slate-700 transition-colors"
                      title="نسخ"
                    >
                      {copiedVariant === `alt-${i}` ? <Check className="w-3.5 h-3.5 text-emerald-600" /> : <Copy className="w-3.5 h-3.5" />}
                    </button>
                  </div>
                  <p className="text-xs text-slate-600 font-arabic leading-relaxed bg-slate-50/70 p-3 rounded-xl border border-slate-100 text-right">
                    {alt.variant}
                  </p>
                </div>
              ))}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
