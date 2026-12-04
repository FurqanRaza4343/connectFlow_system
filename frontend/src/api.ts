/** Where the API lives. Empty (default) = same origin as this page (Caddy serves app + /api, and Vite proxies /api in dev).
 *  Set VITE_API_BASE=https://api.example.com when the app is hosted separately (e.g. on Netlify) and the API on its own subdomain. */
export const API_BASE: string = ((import.meta.env.VITE_API_BASE as string | undefined) ?? '').replace(/\/+$/, '');
/** Absolute URL for a server path such as `/api/assets/..`; anything that is not a root-relative path (data:, https:, blob:) is returned unchanged. */
export const apiUrl = (p: string): string => (API_BASE && p.startsWith('/') && !p.startsWith('//') ? API_BASE + p : p);
/** fetch credentials: cookies must be sent to the API origin when it differs from the page's. */
export const CREDENTIALS: RequestCredentials = API_BASE ? 'include' : 'same-origin';

/** The workspace (brand) this browser tab works in. Sent as X-Workspace on every call, so a tab stays on ITS workspace even when another tab switched. */
let activeWorkspace = '';
export const setWorkspace = (id: string): void => { activeWorkspace = id; };
export const workspaceHeaders = (): Record<string, string> => (activeWorkspace ? { 'X-Workspace': activeWorkspace } : {});

export type Workspace = { id: string; name: string; role: string; color: string | null; active: boolean; suspended: boolean; agentsEnabled?: boolean };
export type WorkspaceRow = Workspace & { plan: { id: string; name: string }; numbers: { total: number; ready: number }; unread: number };
export type Brand = { color: string | null; sidebar: string | null; page: string | null; logo: string | null; useName: boolean };
export type Me = {
  workspaces?: Workspace[]; canCreateWorkspace?: boolean;
  user: { id: string; email: string; name: string; isPlatformAdmin: boolean; avatar: string; emailVerified: boolean; mfaEnabled?: boolean };
  tenant: {
    id: string; name: string; status: string; brand: Brand; website: string;
    plan: { id: string; name: string; maxInstances: number; maxMsgsDay: number; maxMembers: number };
  } | null;
  role: string;
  trial?: { endsAt: string; daysLeft: number; expired: boolean } | null;
  onboarding?: { needed: boolean };
};
export type Instance = { id: string; label: string; phone: string; status: string; engine: string; outreachEnabled?: boolean; overLimit?: boolean; createdAt: string };
export type Via = { id: string; label: string; phone: string; status: string } | null;
export const viaText = (v: Via | undefined) => (v ? (v.phone ? `+${v.phone.replace(/\D/g, '')}` : v.label) : '');

/** The plain-language text of an API error body ({detail: string | [{msg}]}); falls back to the HTTP status. */
export function errMessage(j: unknown, status: number): string {
  const d = (j as any)?.detail;
  return typeof d === 'string' ? d : Array.isArray(d) ? d.map((x: any) => x.msg).join(', ') : `Error ${status}`;
}

/** POST a form with a file (multipart). No Content-Type header on purpose: the browser adds it together with the multipart boundary. */
export async function apiForm<T = any>(path: string, form: FormData): Promise<T> {
  const res = await fetch(apiUrl(path), { method: 'POST', credentials: CREDENTIALS, headers: { 'X-Requested-With': 'ConnectFlow', ...workspaceHeaders() }, body: form });
  const j = await res.json().catch(() => ({}));
  if (!res.ok) throw Object.assign(new Error(res.status === 413 && !(j as any).detail ? 'The file is too large.' : errMessage(j, res.status)), { status: res.status });
  return j as T;
}

export async function api<T = any>(path: string, method = 'GET', body?: unknown): Promise<T> {
  const res = await fetch(apiUrl(path), {
    method,
    credentials: CREDENTIALS,
    headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'ConnectFlow', ...workspaceHeaders() },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (res.status === 204) return undefined as T;
  const j = await res.json().catch(() => ({}));
  if (!res.ok) {
    const d = (j as any).detail;
    throw Object.assign(new Error(typeof d === 'string' ? d : Array.isArray(d) ? d.map((x: any) => x.msg).join(', ') : `Error ${res.status}`), { status: res.status });
  }
  return j as T;
}
