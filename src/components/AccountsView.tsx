import { useCallback, useEffect, useState } from 'react';
import { AlertCircle, CheckCircle2, Clock, Loader2, Plus, Trash2 } from 'lucide-react';
import { ApiError, apiFetch, describeError } from '../lib/api';
import type { AccountList, Platform, TrackedAccount } from '../types';

interface AccountsViewProps {
  onNotify?: (title: string, desc?: string, type?: 'success' | 'info' | 'warning') => void;
}

const PLATFORMS: { id: Platform; label: string; placeholder: string; tone: string }[] = [
  { id: 'youtube', label: 'يوتيوب', placeholder: '@channel أو رابط القناة', tone: 'bg-red-50 text-red-700 border-red-200' },
  { id: 'instagram', label: 'إنستغرام', placeholder: 'username أو رابط الحساب', tone: 'bg-pink-50 text-pink-700 border-pink-200' },
  { id: 'x', label: 'إكس', placeholder: '@username أو رابط الحساب', tone: 'bg-slate-100 text-slate-800 border-slate-300' },
];
const PLATFORM_BY_ID = Object.fromEntries(PLATFORMS.map((p) => [p.id, p]));

// /api/accounts error codes (backend/accounts.py AccountError).
const ADD_ERRORS: Record<string, string> = {
  invalid: 'اسم المستخدم غير صالح لهذه المنصة',
  duplicate: 'هذا الحساب مضاف مسبقاً',
  not_found: 'لم نجد الحساب: تأكد من الاسم وأن الحساب عام',
  unavailable: 'هذه المنصة غير مفعّلة على الخادم حالياً',
  managed: 'حسابات مساحة العرض يديرها الفريق التقني',
};

// While an account waits for its first collection, check back this often.
const PENDING_REFRESH_MS = 30_000;

function accountError(error: string): string {
  if (error.includes('not found') || error.includes('private')) return 'لم يُعثر على الحساب أو أنه خاص';
  return error;
}

function StatusChip({ account }: { account: TrackedAccount }) {
  if (account.status === 'error' && account.error) {
    return (
      <span className="inline-flex items-center gap-1 text-[11px] font-bold text-red-700 bg-red-50 border border-red-200 px-2 py-0.5 rounded-full">
        <AlertCircle className="w-3 h-3" /> {accountError(account.error)}
      </span>
    );
  }
  if (account.status === 'pending') {
    return (
      <span className="inline-flex items-center gap-1 text-[11px] font-bold text-amber-700 bg-amber-50 border border-amber-200 px-2 py-0.5 rounded-full">
        <Clock className="w-3 h-3" /> جارٍ الجمع الأول
      </span>
    );
  }
  return (
    <span className="inline-flex items-center gap-1 text-[11px] font-bold text-emerald-700 bg-emerald-50 border border-emerald-200 px-2 py-0.5 rounded-full">
      <CheckCircle2 className="w-3 h-3" /> {account.posts.toLocaleString('en')} منشور
    </span>
  );
}

function AddAccountForm({ onAdded, disabled }: { onAdded: (a: TrackedAccount) => void; disabled: string | null }) {
  const [platform, setPlatform] = useState<Platform>('instagram');
  const [username, setUsername] = useState('');
  const [name, setName] = useState('');
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!username.trim() || saving) return;
    setSaving(true);
    setError(null);
    try {
      const added = await apiFetch<TrackedAccount>('/api/accounts', {
        method: 'POST',
        body: JSON.stringify({ platform, username: username.trim(), name_ar: name.trim() || null }),
      });
      setUsername('');
      setName('');
      onAdded(added);
    } catch (err) {
      const code = err instanceof ApiError ? err.code : undefined;
      setError((code && ADD_ERRORS[code]) || describeError(err).title);
    } finally {
      setSaving(false);
    }
  };

  return (
    <form onSubmit={submit} className="bg-white border border-slate-200/90 rounded-2xl p-5 shadow-xs space-y-4">
      <h3 className="text-sm font-bold text-slate-900">إضافة حساب</h3>
      <div className="flex flex-wrap gap-2">
        {PLATFORMS.map((p) => (
          <button
            key={p.id}
            type="button"
            onClick={() => setPlatform(p.id)}
            className={`px-3.5 py-2 rounded-xl text-xs font-bold border transition-colors cursor-pointer ${
              platform === p.id ? 'bg-emerald-700 text-white border-emerald-700' : 'bg-white text-slate-700 border-slate-200 hover:bg-slate-50'
            }`}
          >
            {p.label}
          </button>
        ))}
      </div>
      <div className="grid gap-3 sm:grid-cols-2">
        <label className="block">
          <span className="text-[11px] font-bold text-slate-500">اسم المستخدم</span>
          <input
            value={username}
            onChange={(e) => setUsername(e.target.value)}
            placeholder={PLATFORM_BY_ID[platform].placeholder}
            dir="ltr"
            className="mt-1 w-full rounded-xl border border-slate-200 px-3 py-2 text-sm text-left focus:outline-none focus:ring-2 focus:ring-emerald-600/30"
          />
        </label>
        <label className="block">
          <span className="text-[11px] font-bold text-slate-500">الاسم الظاهر في اللوحة (اختياري)</span>
          <input
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="مثال: متجر صدى"
            className="mt-1 w-full rounded-xl border border-slate-200 px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-emerald-600/30"
          />
        </label>
      </div>
      {error && <p className="text-xs font-bold text-red-600">{error}</p>}
      {disabled && <p className="text-xs font-bold text-amber-700">{disabled}</p>}
      <div className="flex items-center justify-between gap-3">
        <p className="text-[11px] text-slate-400">نقرأ البيانات العامة فقط، ولا نطلب كلمة مرور حسابك. الحسابات الخاصة لا يمكن قراءتها.</p>
        <button
          type="submit"
          disabled={saving || !username.trim() || !!disabled}
          className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl bg-emerald-700 text-white text-xs font-bold disabled:opacity-50 cursor-pointer"
        >
          {saving ? <Loader2 className="w-4 h-4 animate-spin" /> : <Plus className="w-4 h-4" />}
          {saving ? 'جارٍ التحقق...' : 'إضافة'}
        </button>
      </div>
    </form>
  );
}

export default function AccountsView({ onNotify }: AccountsViewProps) {
  const [list, setList] = useState<AccountList | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      setList(await apiFetch<AccountList>('/api/accounts'));
      setError(null);
    } catch (err) {
      setError(describeError(err).title);
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  const pending = list?.accounts.some((a) => a.status === 'pending');
  useEffect(() => {
    if (!pending) return;
    const id = window.setInterval(load, PENDING_REFRESH_MS);
    return () => window.clearInterval(id);
  }, [pending, load]);

  const remove = async (account: TrackedAccount) => {
    if (account.id === null || !window.confirm(`إزالة ${account.handle}؟ ستختفي منشوراته من لوحتك.`)) return;
    try {
      await apiFetch(`/api/accounts/${account.id}`, { method: 'DELETE' });
      onNotify?.('تمت إزالة الحساب', account.handle, 'info');
      load();
    } catch (err) {
      onNotify?.(describeError(err).title, undefined, 'warning');
    }
  };

  if (!list) {
    return error ? (
      <p className="text-sm text-slate-500 text-center py-16">{error}</p>
    ) : (
      <div className="flex justify-center py-24"><Loader2 className="w-6 h-6 text-emerald-600 animate-spin" /></div>
    );
  }

  const full = list.max_accounts !== null && list.accounts.length >= list.max_accounts;
  const formBlocked = full ? 'وصلت للحد الأقصى من الحسابات' : null;

  return (
    <div className="max-w-4xl">
      <div className="space-y-6">
        {!list.managed && list.accounts.length === 0 && (
          <div className="bg-emerald-50 border border-emerald-200 rounded-2xl p-5">
            <h2 className="text-base font-black text-emerald-900">ابدأ بربط حساباتك</h2>
            <p className="text-sm text-emerald-800 mt-1 leading-relaxed">
              أضف اسم المستخدم لكل حساب من حساباتك على يوتيوب وإنستغرام وإكس. نجمع منشوراته وتفاعلها تلقائياً كل 30 دقيقة،
              وتظهر التحليلات والتوصيات في اللوحة بعد أول جمع.
            </p>
          </div>
        )}

        {list.managed ? (
          <div className="bg-slate-50 border border-slate-200 rounded-2xl p-4 text-sm text-slate-600">
            هذه حسابات تجريبية ببيانات مولّدة (backend/sample_data.py)، وتظهر هنا للاطلاع فقط.
          </div>
        ) : (
          <AddAccountForm
            disabled={formBlocked}
            onAdded={(a) => {
              onNotify?.('تمت إضافة الحساب', `${a.handle} · بدأ جمع بياناته الآن`, 'success');
              load();
            }}
          />
        )}

        <div className="bg-white border border-slate-200/90 rounded-2xl shadow-xs">
          <div className="px-5 py-4 border-b border-slate-100 flex items-center justify-between">
            <h3 className="text-sm font-bold text-slate-900">الحسابات المتابَعة</h3>
            <span className="text-[11px] font-bold text-slate-400">
              {list.accounts.length}{list.max_accounts !== null ? ` / ${list.max_accounts}` : ''}
            </span>
          </div>
          {list.accounts.length === 0 && <p className="text-sm text-slate-400 text-center py-10">لا توجد حسابات بعد</p>}
          <ul className="divide-y divide-slate-100">
            {list.accounts.map((a) => (
              <li key={`${a.platform}-${a.username}`} className="px-5 py-3.5 flex items-center justify-between gap-3">
                <div className="flex items-center gap-3 min-w-0">
                  <span className={`shrink-0 px-2 py-0.5 rounded-md border text-[11px] font-bold ${PLATFORM_BY_ID[a.platform].tone}`}>
                    {PLATFORM_BY_ID[a.platform].label}
                  </span>
                  <div className="min-w-0">
                    <p className="text-sm font-bold text-slate-900 truncate">{a.name_ar}</p>
                    <p className="text-[11px] text-slate-400" dir="ltr">
                      {a.handle}
                      {a.followers !== null && ` · ${a.followers.toLocaleString('en')} followers`}
                    </p>
                  </div>
                </div>
                <div className="flex items-center gap-2 shrink-0">
                  <StatusChip account={a} />
                  {a.id !== null && (
                    <button
                      onClick={() => remove(a)}
                      className="p-1.5 rounded-lg text-slate-400 hover:text-red-600 hover:bg-red-50 cursor-pointer"
                      title="إزالة الحساب"
                    >
                      <Trash2 className="w-4 h-4" />
                    </button>
                  )}
                </div>
              </li>
            ))}
          </ul>
        </div>
      </div>
    </div>
  );
}
