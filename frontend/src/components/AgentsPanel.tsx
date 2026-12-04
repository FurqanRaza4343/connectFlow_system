import { useCallback, useEffect, useState } from 'react';
import { api, Me } from '../api';
import { ago } from './util';

type Grant = { id: string; app: string; scopes: string[]; by: string; createdAt: string; lastUsedAt: string | null; expiresAt: string; active: boolean; canSend: boolean; kind?: string };
type State = { ready: boolean; mcpUrl: string; enabled: boolean; paused: boolean; inviteOnly: boolean; grants: Grant[] };
type Call = { at: string; tool: string; status: string; ms: number; app: string };
type Invite = { id: string; note: string; usesLeft: number; expiresAt: string };

const TOKEN_PRESETS: Record<string, { label: string; scopes: string[] }> = {
  read: { label: 'Read-only (look, never change)', scopes: ['workspace:read', 'leads:read', 'inbox:read', 'status:read'] },
  setup: { label: 'Set up and draft (nothing is sent)', scopes: ['workspace:read', 'leads:read', 'leads:write', 'outreach:draft', 'numbers:manage', 'status:read', 'status:draft'] },
  operator: { label: 'Full operator (it also sends and posts, within your limits)', scopes: ['workspace:read', 'leads:read', 'leads:write', 'outreach:draft', 'outreach:send', 'inbox:read', 'numbers:manage', 'status:read', 'status:draft', 'status:make', 'status:post', 'chats:read', 'chats:send', 'chats:ai'] },
};

const copy = (t: string) => { try { void navigator.clipboard.writeText(t); } catch { /* clipboard blocked */ } };

/** Settings > AI agents: the address to give ChatGPT / Claude / Hermes, the apps that are connected (what they may do, revoke), the pause switch and what they did. */
export function AgentsPanel({ me }: { me: Me }) {
  const [s, setS] = useState<State | null>(null);
  const [calls, setCalls] = useState<Call[]>([]);
  const [msg, setMsg] = useState('');
  const [err, setErr] = useState('');
  const [code, setCode] = useState('');
  const [invites, setInvites] = useState<Invite[]>([]);
  const [fresh, setFresh] = useState('');
  const [tokName, setTokName] = useState('');
  const [tokPreset, setTokPreset] = useState('setup');
  const [tokDays, setTokDays] = useState(90);
  const [tokFresh, setTokFresh] = useState('');
  const isAdmin = ['owner', 'admin'].includes(me.role);
  const platform = !!me.user.isPlatformAdmin;

  const load = useCallback(() => {
    api<State>('/api/agents').then(setS).catch((e: any) => setErr(e.message));
    if (isAdmin) api<{ items: Call[] }>('/api/agents/activity').then((r) => setCalls(r.items.slice(0, 15))).catch(() => undefined);
    if (platform) api<{ items: Invite[] }>('/api/admin/agent-invites').then((r) => setInvites(r.items)).catch(() => undefined);
  }, [isAdmin, platform]);
  useEffect(load, [load]);

  const run = async (fn: () => Promise<unknown>, ok: string) => { setErr(''); setMsg(''); try { await fn(); setMsg(ok); load(); } catch (e: any) { setErr(e.message); } };
  if (!s) return err ? <div className="card"><div className="err">{err}</div></div> : null;

  return (
    <div className="card stack" style={{ marginTop: 14 }}>
      <b>AI agents (ChatGPT, Claude, Hermes ...)</b>
      <p className="muted" style={{ margin: 0 }}>Let an AI app run this workspace for you: it sets up the business, connects a WhatsApp number, adds leads and writes messages. You choose what it may do, and you can pause or disconnect it at any time.</p>
      {err && <div className="err">{err}</div>}{msg && <div className="okbox">{msg}</div>}
      {!s.ready && <div className="err">AI agents are not switched on on this server yet (the operator must enable them).</div>}
      {s.ready && (
        <>
          <div className="row" style={{ gap: 8 }}>
            <label style={{ flex: 1, minWidth: 220 }}>Connector address (paste it into the AI app)<input readOnly value={s.mcpUrl} onFocus={(e) => e.target.select()} /></label>
            <button onClick={() => { copy(s.mcpUrl); setMsg('Address copied.'); }}>Copy</button>
          </div>
          <details>
            <summary>How to connect</summary>
            <ul className="muted" style={{ margin: '8px 0 0', paddingLeft: 18, fontSize: 13.5, lineHeight: 1.6 }}>
              <li><b>Claude</b>: Settings &rarr; Connectors &rarr; Add custom connector &rarr; paste the address.</li>
              <li><b>ChatGPT</b>: Settings &rarr; Apps / Connectors &rarr; (turn on Developer mode) &rarr; Create &rarr; paste the address, choose OAuth.</li>
              <li><b>Hermes</b>: add to <code>~/.hermes/config.yaml</code>: <code>mcp_servers: {'{'} connectflow: {'{'} url: "{s.mcpUrl}", auth: oauth {'}'} {'}'}</code>, then <code>hermes mcp login connectflow</code>.</li>
              <li>A page of ours opens: you sign in, pick this workspace and what the app may do. Then ask the app: "set up my ConnectFlow".</li>
            </ul>
          </details>
          {!s.enabled && (
            <div className="st-note amber stack">
              <b>AI agents need an invite code on this workspace (invite-only for now).</b>
              <div className="row" style={{ gap: 8 }}>
                <input value={code} onChange={(e) => setCode(e.target.value)} placeholder="XXXXX-XXXXX" style={{ maxWidth: 200 }} aria-label="Invite code" />
                <button disabled={!code.trim() || !isAdmin} onClick={() => run(() => api('/api/agents/redeem', 'POST', { code: code.trim() }), 'AI agents are now enabled for this workspace.')}>Enable</button>
              </div>
            </div>
          )}
          {isAdmin && (
            <label className="chk"><input type="checkbox" checked={s.paused} onChange={(e) => run(() => api('/api/agents/pause', 'POST', { paused: e.target.checked }), e.target.checked ? 'All AI agents are paused.' : 'AI agents can work again.')} />
              <span><b>Pause all AI agents</b> <small className="muted">(every call is refused until you untick this; the connections stay)</small></span></label>
          )}
          <div>
            <b>Connected apps</b>
            {!s.grants.length && <p className="muted" style={{ margin: '6px 0 0' }}>None yet.</p>}
            <div className="stack" style={{ marginTop: 8 }}>
              {s.grants.map((g) => (
                <div key={g.id} className="cx-grant">
                  <div className="row between" style={{ gap: 8 }}>
                    <span><b>{g.app}</b> {g.canSend && <span className="badge bad">can send / post</span>} {g.kind === 'pat' && <span className="badge">access token</span>} {!g.active && <span className="badge">ended</span>}</span>
                    {g.active && <button className="danger" onClick={() => { if (confirm(`Disconnect ${g.app}? It stops working at once.`)) void run(() => api(`/api/agents/grants/${g.id}`, 'DELETE'), 'Disconnected.'); }}>Disconnect</button>}
                  </div>
                  <small className="muted">By {g.by || 'you'} · connected {ago(g.createdAt)} · {g.lastUsedAt ? `last used ${ago(g.lastUsedAt)}` : 'not used yet'} · until {new Date(g.expiresAt).toLocaleDateString()}</small>
                  <small className="muted">May: {g.scopes.join(', ')}</small>
                </div>
              ))}
            </div>
          </div>
          {isAdmin && (
            <details>
              <summary>Access token (for agents that cannot sign in with a browser, e.g. Hermes on a server)</summary>
              <div className="stack" style={{ marginTop: 8 }}>
                <p className="muted" style={{ margin: 0, fontSize: 13.5 }}>A secret you paste into the agent's config instead of signing in. It works only for this workspace, never goes live or pays, and you can disconnect it above at any time.</p>
                <div className="row" style={{ gap: 8, alignItems: 'flex-end' }}>
                  <label style={{ flex: 1, minWidth: 160 }}>Name<input value={tokName} onChange={(e) => setTokName(e.target.value)} maxLength={60} placeholder="Hermes on my server" /></label>
                  <label style={{ flex: 1, minWidth: 200 }}>What it may do
                    <select value={tokPreset} onChange={(e) => setTokPreset(e.target.value)}>{Object.entries(TOKEN_PRESETS).map(([k, v]) => <option key={k} value={k}>{v.label}</option>)}</select></label>
                  <label>Valid for
                    <select value={tokDays} onChange={(e) => setTokDays(Number(e.target.value))}><option value={30}>30 days</option><option value={90}>90 days</option><option value={365}>1 year</option></select></label>
                  <button disabled={!tokName.trim()} onClick={() => run(async () => { const r = await api<{ token: string }>('/api/agents/tokens', 'POST', { name: tokName.trim(), scopes: TOKEN_PRESETS[tokPreset].scopes, days: tokDays }); setTokFresh(r.token); setTokName(''); }, 'Access token created: copy it now, it is shown only once.')}>Create token</button>
                </div>
                {tokFresh && (
                  <div className="st-note amber stack">
                    <b>Copy this now. It is not shown again.</b>
                    <div className="row" style={{ gap: 8 }}><code style={{ wordBreak: 'break-all' }}>{tokFresh}</code><button onClick={() => { copy(tokFresh); setMsg('Token copied.'); }}>Copy</button></div>
                    <small className="muted">Hermes: <code>mcp_servers: {'{'} connectflow: {'{'} url: "{s.mcpUrl}", headers: {'{'} Authorization: "Bearer {tokFresh.slice(0, 8)}..." {'}'} {'}'} {'}'}</code> (paste the whole token after Bearer). Any other agent: send the header <code>Authorization: Bearer &lt;token&gt;</code> to the address above.</small>
                    <button className="ghost" onClick={() => setTokFresh('')}>I saved it</button>
                  </div>
                )}
              </div>
            </details>
          )}
          {isAdmin && calls.length > 0 && (
            <details>
              <summary>Recent activity ({calls.length})</summary>
              <div style={{ display: 'grid', gap: 2, marginTop: 6, fontSize: 13 }}>
                {calls.map((c, i) => <div key={i} className="row between"><span><code>{c.tool}</code> <span className={`badge ${c.status === 'ok' ? 'ok' : 'bad'}`}>{c.status}</span></span><small className="muted">{ago(c.at)}</small></div>)}
              </div>
            </details>
          )}
          {platform && (
            <details>
              <summary>Invite codes (platform owner)</summary>
              <div className="stack" style={{ marginTop: 8 }}>
                <button onClick={() => run(async () => { const r = await api<{ code: string }>('/api/admin/agent-invites', 'POST', { note: 'from Settings', uses: 1, days: 30 }); setFresh(r.code); }, 'Invite code created: copy it now, it is shown once.')}>Create a one-use code (valid 30 days)</button>
                {fresh && <div className="row" style={{ gap: 8 }}><code style={{ fontSize: 18 }}>{fresh}</code><button onClick={() => copy(fresh)}>Copy</button></div>}
                {invites.map((i) => <div key={i.id} className="row between" style={{ fontSize: 13 }}><span>{i.note || 'code'} · {i.usesLeft} use(s) left · until {new Date(i.expiresAt).toLocaleDateString()}</span><button className="ghost" onClick={() => run(() => api(`/api/admin/agent-invites/${i.id}`, 'DELETE'), 'Removed.')}>Remove</button></div>)}
              </div>
            </details>
          )}
        </>
      )}
    </div>
  );
}
