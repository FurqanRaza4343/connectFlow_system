/** The three pages an AI app sends people to. They live in the URL hash so no server round trip is needed:
 *    #oauth?req=<id>   connect an AI app (consent)      needs a login
 *    #approve?c=<tok>  approve one risky step           needs a login
 *    #qr?t=<tok>       link a WhatsApp number (QR)      no login: the link itself is the secret
 *  Signing in with Google or Clerk, or switching Login <-> Sign up, drops the hash, so the first two are also kept in sessionStorage for this tab. */
export type AgentRoute = { kind: 'oauth' | 'approve' | 'qr'; value: string };

const KEY = 'cf_agent_route';
const RE = /^#(oauth\?req|approve\?c|qr\?t)=([\w-]{8,200})$/;
const KINDS: Record<string, AgentRoute['kind']> = { 'oauth?req': 'oauth', 'approve?c': 'approve', 'qr?t': 'qr' };
const PLAIN = new Set(['', '#', '#login', '#signup']);        // hashes the login pages leave behind

const store = {
  get(): AgentRoute | null {
    try {
      const v = JSON.parse(sessionStorage.getItem(KEY) || 'null');
      return v && ['oauth', 'approve'].includes(v.kind) && typeof v.value === 'string' && /^[\w-]{8,200}$/.test(v.value) ? { kind: v.kind, value: v.value } : null;
    } catch { return null; }
  },
  set(r: AgentRoute) { try { sessionStorage.setItem(KEY, JSON.stringify(r)); } catch { /* storage blocked: the hash alone still works */ } },
  clear() { try { sessionStorage.removeItem(KEY); } catch { /* ignore */ } },
};

export function agentHash(r: AgentRoute): string { return r.kind === 'oauth' ? `#oauth?req=${r.value}` : r.kind === 'approve' ? `#approve?c=${r.value}` : `#qr?t=${r.value}`; }

/** The agent page this tab is on (or is in the middle of reaching), else null. Reading it also remembers it / forgets it. */
export function currentAgentRoute(): AgentRoute | null {
  const m = RE.exec(location.hash);
  if (m) {
    const r: AgentRoute = { kind: KINDS[m[1]], value: m[2] };
    if (r.kind !== 'qr') store.set(r);
    return r;
  }
  const kept = store.get();
  if (kept && PLAIN.has(location.hash)) return kept;        // came back from a sign-in that lost the hash
  if (kept) store.clear();                                   // the person went somewhere else in the app
  return null;
}

/** The step is finished (or refused): leave the page and forget it. */
export function leaveAgentRoute(): void {
  store.clear();
  history.replaceState(null, '', location.pathname + location.search);
}
