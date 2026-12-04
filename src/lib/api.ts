// Shared HTTP client for the Sada backend.
// Base URL comes from VITE_API_BASE at build time (set it in Cloudflare Pages' env vars).

export const API_BASE = (import.meta.env.VITE_API_BASE ?? 'http://localhost:8000').replace(/\/$/, '');

const TOKEN_KEY = 'sada.token';
export const UNAUTHORIZED_EVENT = 'sada:unauthorized';

export class ApiError extends Error {
  // `code`: set when the backend answers {"detail": {"code", "message"}} (e.g. /api/accounts).
  constructor(public status: number, message: string, public code?: string) {
    super(message);
  }
}

export function getToken(): string | null {
  try {
    return localStorage.getItem(TOKEN_KEY);
  } catch {
    return null;
  }
}

export function setToken(token: string | null): void {
  try {
    if (token) localStorage.setItem(TOKEN_KEY, token);
    else localStorage.removeItem(TOKEN_KEY);
  } catch {
    // Storage unavailable (private mode) - session just won't persist across reloads.
  }
}

// The tenant the session acts for, from GET /api/me (loadMe) - or, for one of our own tokens, its "tid" claim. Used to keep per-browser state apart per tenant and to
// hide what only the demo tenant has - the API enforces the data separation itself.
export const DEMO_TENANT = 'demo';
let sessionTenant: string | null = null;
export function currentTenant(): string {
  if (sessionTenant) return sessionTenant;
  const token = getToken();
  if (!token) return DEMO_TENANT;
  try {
    const payload = JSON.parse(atob(token.split('.')[0].replace(/-/g, '+').replace(/_/g, '/')));
    return typeof payload.tid === 'string' ? payload.tid : DEMO_TENANT;
  } catch {
    return DEMO_TENANT;
  }
}
export const isDemoTenant = () => currentTenant() === DEMO_TENANT;

// The admin workspace holds the demo tenant's data for development and testing (backend/tenancy.py ADMIN_TENANT_ID).
let sessionAdmin = false;
let sessionName = '';
export const isAdmin = () => sessionAdmin;
export const accountName = () => sessionName;

export async function loadMe(): Promise<void> {
  const me = await apiFetch<{ tenant_id: string; name_ar: string; is_admin: boolean }>('/api/me');
  sessionTenant = me.tenant_id;
  sessionAdmin = me.is_admin;
  sessionName = me.name_ar;
}

export function endSession(): void {
  sessionTenant = null;
  sessionAdmin = false;
  sessionName = '';
  setToken(null);
}

export async function apiFetch<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers);
  if (init.body && !headers.has('Content-Type')) headers.set('Content-Type', 'application/json');
  const token = getToken();
  if (token) headers.set('Authorization', `Bearer ${token}`);

  let res: Response;
  try {
    res = await fetch(`${API_BASE}${path}`, { ...init, headers });
  } catch {
    throw new ApiError(0, 'network');
  }

  if (res.status === 401 && !path.startsWith('/api/auth/')) {
    endSession();
    window.dispatchEvent(new Event(UNAUTHORIZED_EVENT));
  }
  if (!res.ok) {
    let detail = res.statusText;
    let code: string | undefined;
    try {
      const body = (await res.json()).detail;
      if (body && typeof body === 'object') {
        detail = body.message ?? detail;
        code = body.code;
      } else {
        detail = body ?? detail;
      }
    } catch {
      // non-JSON error body
    }
    throw new ApiError(res.status, detail, code);
  }
  return res.json() as Promise<T>;
}

// User-facing Arabic message for a failed request.
export function describeError(err: unknown): { title: string; desc: string } {
  const status = err instanceof ApiError ? err.status : 0;
  switch (status) {
    case 0:
      return { title: 'تعذر الاتصال بالخادم', desc: 'تحقق من اتصالك بالإنترنت ثم أعد المحاولة' };
    case 401:
      return { title: 'انتهت الجلسة', desc: 'يرجى تسجيل الدخول مجددًا' };
    case 429:
      return { title: 'طلبات كثيرة', desc: 'تم تجاوز الحد المسموح، انتظر دقيقة ثم أعد المحاولة' };
    case 503:
      return { title: 'خدمة الذكاء الاصطناعي غير مهيأة', desc: 'لا يوجد مفتاح Groq أو Gemini أو OpenAI مضبوط على الخادم' };
    case 502:
      return { title: 'تعذر الحصول على رد من نموذج الذكاء الاصطناعي', desc: 'أعد المحاولة بعد قليل' };
    default:
      return { title: 'حدث خطأ غير متوقع', desc: `رمز الخطأ: ${status}` };
  }
}

// "كل الفترة": a window wider than anything collected, so every stored post/comment is included.
export const ALL_DAYS = 3650;
export const daysLabel = (d: number) => (d >= ALL_DAYS ? 'كل الفترة' : `${d} يوماً`);
