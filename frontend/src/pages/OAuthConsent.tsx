import { useEffect, useMemo, useState } from 'react';
import { api, Me } from '../api';
import { Logo } from '../components/Logo';
import { leaveAgentRoute } from '../agentRoute';

type Scope = { id: string; label: string; risk: 'low' | 'medium' | 'high'; role: string };
type Preset = { id: string; label: string; hint: string; scopes: string[] };
type Info = { client: { name: string; host: string; verified: boolean; local: boolean }; requested: string[]; scopes: Scope[]; presets: Preset[]; inviteOnly: boolean; unverifiedAllowed?: string[] };

const RANK: Record<string, number> = { viewer: 0, operator: 1, admin: 2, owner: 3 };
const UNVERIFIED_FALLBACK = ['workspace:read', 'leads:read', 'outreach:draft', 'status:read'];     // the server sends the real list (unverifiedAllowed)
const RISK: Record<string, string> = { low: 'ok', medium: 'warn', high: 'bad' };

/** The page an AI app (ChatGPT, Claude, Hermes ...) sends the user to: who is asking, which workspace, and exactly what it may do. Logging in has already happened (App.tsx shows the login first). */
export function OAuthConsent({ me, req }: { me: Me; req: string }) {
  const [info, setInfo] = useState<Info | null>(null);
  const [loadErr, setLoadErr] = useState('');
  const spaces = me.workspaces || [];
  const [tenantId, setTenantId] = useState(me.tenant?.id || spaces[0]?.id || '');
  const [preset, setPreset] = useState('setup');
  const [picked, setPicked] = useState<Set<string>>(new Set());
  const [days, setDays] = useState(90);
  const [invite, setInvite] = useState('');
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState('');

  useEffect(() => { api<Info>(`/api/oauth/request/${encodeURIComponent(req)}`).then(setInfo).catch((e: any) => setLoadErr(e.message)); }, [req]);

  const space = spaces.find((w) => w.id === tenantId);
  const trusted = !!info && (info.client.verified || info.client.local);
  const unverifiedOk = useMemo(() => new Set(info?.unverifiedAllowed || UNVERIFIED_FALLBACK), [info]);
  const allowed = useMemo(() => {
    const r = RANK[space?.role || 'viewer'] ?? 0;
    return new Set((info?.scopes || []).filter((s) => RANK[s.role] <= r && (trusted || unverifiedOk.has(s.id)) && info?.requested.includes(s.id)).map((s) => s.id));
  }, [info, space, trusted, unverifiedOk]);

  // choosing a preset ticks its permissions (only the ones this person may give this app)
  useEffect(() => {
    if (!info) return;
    const p = info.presets.find((x) => x.id === preset);
    if (p) setPicked(new Set(p.scopes.filter((s) => allowed.has(s))));
  }, [preset, info, allowed]);

  if (loadErr) return <Shell><h1>This request has expired</h1><p className="muted">{loadErr}</p><button className="ghost" onClick={() => { leaveAgentRoute(); location.reload(); }}>Open my dashboard</button></Shell>;
  if (!info) return <Shell><div className="skeleton" style={{ height: 160 }} /></Shell>;

  const toggle = (id: string) => { setPreset(''); setPicked((s) => { const n = new Set(s); if (n.has(id)) n.delete(id); else n.add(id); return n; }); };
  const send = async (approve: boolean) => {
    setErr(''); setBusy(true);
    try {
      const r = await api<{ redirect: string }>('/api/oauth/consent', 'POST', { req, approve, tenantId, scopes: [...picked], days, inviteCode: invite.trim() });
      location.href = r.redirect;
    } catch (e: any) { setErr(e.message); setBusy(false); }
  };
  const verifiedMail = !!me.user.emailVerified;
  const needsInvite = info.inviteOnly && !!space && !space.agentsEnabled;

  return (
    <Shell>
      <h1>Connect an AI app</h1>
      <div className="cx-app">
        <b>{info.client.name}</b>
        <span className={`badge ${info.client.verified ? 'ok' : info.client.local ? 'ok' : 'warn'}`}>{info.client.verified ? 'Verified app' : info.client.local ? 'App on your own computer' : 'Unverified app'}</span>
        <small className="muted">{info.client.host ? `It will send you back to ${info.client.host}` : ''}</small>
      </div>
      {!trusted && <div className="err" style={{ marginTop: 10 }}>We cannot verify who runs this app, so it can only get the safe permissions (reading, adding leads, drafting). Only continue if you started this connection yourself.</div>}
      <p className="muted">Signed in as <b>{me.user.email}</b>. The app never sees your password.</p>
      {!verifiedMail && <div className="err">Confirm your email address first (we sent you a link), then come back and connect.</div>}

      <label>Which workspace may it work in?
        <select value={tenantId} onChange={(e) => setTenantId(e.target.value)}>{spaces.map((w) => <option key={w.id} value={w.id}>{w.name} ({w.role})</option>)}</select>
      </label>

      <fieldset className="fs" style={{ border: 0, padding: 0, margin: '12px 0 0' }}>
        <legend style={{ fontWeight: 600 }}>What may it do?</legend>
        <div className="cx-presets">
          {info.presets.map((p) => (
            <button key={p.id} type="button" className={`cx-preset${preset === p.id ? ' on' : ''}`} onClick={() => setPreset(p.id)}><b>{p.label}</b><small className="muted">{p.hint}</small></button>
          ))}
        </div>
        <div className="cx-scopes">
          {info.scopes.filter((s) => info.requested.includes(s.id)).map((s) => {
            const ok = allowed.has(s.id);
            return (
              <label key={s.id} className={`cx-scope${ok ? '' : ' off'}`}>
                <input type="checkbox" checked={picked.has(s.id)} disabled={!ok || s.id === 'workspace:read'} onChange={() => toggle(s.id)} />
                <span>{s.label}<small className="muted">{ok ? '' : !trusted && !unverifiedOk.has(s.id) ? ' · not available to an unverified app' : ` · needs the ${s.role} role`}</small></span>
                <span className={`badge ${RISK[s.risk]}`}>{s.risk === 'high' ? 'sensitive' : s.risk === 'medium' ? 'changes things' : 'read'}</span>
              </label>
            );
          })}
        </div>
      </fieldset>
      {picked.has('outreach:send') && <div className="err">With this permission the app can send WhatsApp messages to your leads by itself, within your daily limits. You can pause it or revoke it at any time in Settings &rarr; AI agents.</div>}
      {picked.has('inbox:read') && <p className="muted st-small">Reading replies means your customers' messages are shown to the AI app's provider (ChatGPT, Claude ...).</p>}

      <label>For how long?
        <select value={days} onChange={(e) => setDays(Number(e.target.value))}><option value={30}>30 days</option><option value={90}>90 days</option><option value={365}>1 year</option></select>
      </label>
      {needsInvite && <label>Invite code <small className="muted">(AI agents are invite-only for now; ask the platform owner)</small><input value={invite} onChange={(e) => setInvite(e.target.value)} placeholder="XXXXX-XXXXX" autoComplete="off" /></label>}
      {err && <div className="err">{err}</div>}
      <div className="row" style={{ gap: 10, marginTop: 14 }}>
        <button className="primary" disabled={busy || !verifiedMail || !picked.size || (needsInvite && !invite.trim())} onClick={() => send(true)}>{busy ? 'Connecting…' : 'Allow'}</button>
        <button className="ghost" disabled={busy} onClick={() => send(false)}>Deny</button>
      </div>
      <p className="muted st-small">You can see what the app did, pause it or disconnect it any time under Settings &rarr; AI agents. Some steps (going live, paying, deleting a number) always need your own click.</p>
    </Shell>
  );
}

function Shell({ children }: { children: React.ReactNode }) {
  return <div className="center cx-center"><div className="card cx-card stack"><Logo size={30} />{children}</div></div>;
}
