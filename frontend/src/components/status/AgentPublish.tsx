// Two cards of the Status agent for "where does it go?": the groups picker (the owner ticks groups / people of their number, with Select all) and the publish card (the exact post,
// the chats, the time; nothing leaves before the owner presses Approve). See backend/app/status_publish.py and status_agent.py.
import { useEffect, useMemo, useState } from 'react';
import { api } from '../../api';
import { errText, imageUrl } from './shared';

type Num = { id: string; label: string; phone: string; status: string };
type Chat = { chatId: string; name: string; members?: number | null; isAdmin?: boolean | null; announce?: boolean | null };
const adminOnly = (c: Chat) => !!c.announce && c.isAdmin === false;
const safeUrl = (u?: string) => (u && /^https?:\/\//i.test(u) ? u : '');

export function AudiencePicker({ numbers, message, destination, onPick }: { numbers: Num[]; message?: string; destination: string; onPick: (r: unknown) => void }) {
  const ready = numbers.filter((n) => n.status === 'ready');
  const [instanceId, setInstanceId] = useState(ready[0]?.id ?? '');
  const [tab, setTab] = useState<'groups' | 'people'>('groups');
  const [q, setQ] = useState('');
  const [groups, setGroups] = useState<Chat[]>([]);
  const [people, setPeople] = useState<Chat[]>([]);
  const [picked, setPicked] = useState<Record<string, string>>({});          // chatId -> name
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState('');
  const [max, setMax] = useState(30);

  useEffect(() => { api<{ dailyMax: number; maxGroups: number }>('/api/group-sends/limits').then((l) => setMax(Math.min(100, Math.max(l.dailyMax, l.maxGroups)))).catch(() => undefined); }, []);

  const loadGroups = (id: string) => {
    if (!id) return;
    setBusy(true); setErr('');
    api<{ items: Chat[] }>(`/api/groups?instance_id=${encodeURIComponent(id)}`).then((r) => setGroups(r.items)).catch((e) => setErr(errText(e))).finally(() => setBusy(false));
  };
  useEffect(() => { setPicked({}); setGroups([]); setPeople([]); loadGroups(instanceId); }, [instanceId]);   // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (tab !== 'people' || !instanceId) return;
    const t = setTimeout(() => {
      api<{ items: Chat[] }>(`/api/chats?instance_id=${encodeURIComponent(instanceId)}&kind=individual&limit=100&q=${encodeURIComponent(q.trim())}`).then((r) => setPeople(r.items)).catch((e) => setErr(errText(e)));
    }, 250);
    return () => clearTimeout(t);
  }, [tab, q, instanceId]);

  async function refresh() {
    setBusy(true); setErr('');
    try { await api('/api/groups/refresh', 'POST', { instanceId }); setTimeout(() => loadGroups(instanceId), 2500); } catch (e) { setErr(errText(e)); setBusy(false); }
  }

  const shown = useMemo(() => {
    const term = q.trim().toLowerCase();
    return tab === 'groups' ? groups.filter((g) => !term || g.name.toLowerCase().includes(term)) : people;
  }, [tab, q, groups, people]);
  const eligible = shown.filter((c) => !adminOnly(c));
  const ids = Object.keys(picked);
  const over = ids.length > max;
  const toggle = (c: Chat) => setPicked((p) => { const n = { ...p }; if (n[c.chatId] !== undefined) delete n[c.chatId]; else n[c.chatId] = c.name; return n; });
  const selectAll = () => setPicked((p) => { const n = { ...p }; for (const c of eligible) { if (Object.keys(n).length >= max) break; n[c.chatId] = c.name; } return n; });

  if (!ready.length) {
    return (
      <div className="ag-card">
        <b>No WhatsApp number is connected, so groups cannot be used right now.</b>
        <small className="muted">Connect a number in WhatsApp numbers, or send it to your Status only.</small>
        <div className="row"><button type="button" onClick={() => onPick({ instanceId: '', chatIds: [], skipped: true })}>OK, Status only</button></div>
      </div>
    );
  }
  return (
    <div className="ag-card ag-aud">
      <b>{message || (destination === 'groups' ? 'Which groups or people should get it?' : 'Which groups or people should get it as well?')}</b>
      {ready.length > 1 && <label>Send from<select value={instanceId} onChange={(e) => setInstanceId(e.target.value)}>{ready.map((n) => <option key={n.id} value={n.id}>{n.label}{n.phone ? ` (${n.phone})` : ''}</option>)}</select></label>}
      <div className="st-chips">
        <button type="button" className={`chipb${tab === 'groups' ? ' on' : ''}`} onClick={() => setTab('groups')}>Groups ({groups.length})</button>
        <button type="button" className={`chipb${tab === 'people' ? ' on' : ''}`} onClick={() => setTab('people')}>People I chat with</button>
      </div>
      <div className="row">
        <input value={q} onChange={(e) => setQ(e.target.value)} placeholder={tab === 'groups' ? 'Search groups' : 'Search people'} aria-label="Search" style={{ flex: '1 1 180px' }} />
        <button type="button" onClick={selectAll} disabled={!eligible.length}>Select all{q.trim() ? ' shown' : ''}</button>
        <button type="button" className="ghost" onClick={() => setPicked({})} disabled={!ids.length}>Clear</button>
        {tab === 'groups' && <button type="button" className="ghost" onClick={refresh} disabled={busy} title="Read the group list again from WhatsApp">↻ Refresh groups</button>}
      </div>
      {err && <div className="err">{err}</div>}
      <div className="ag-aud-list" role="group" aria-label="Chats">
        {busy && !shown.length && <small className="muted">Loading…</small>}
        {!busy && !shown.length && <small className="muted">{tab === 'groups' ? (groups.length ? 'No group matches your search.' : 'No groups found yet for this number. Press “Refresh groups” (it reads them from WhatsApp).') : 'No chats found.'}</small>}
        {shown.map((c) => {
          const blocked = adminOnly(c);
          return (
            <label key={c.chatId} className={`ag-aud-row${picked[c.chatId] !== undefined ? ' on' : ''}${blocked ? ' off' : ''}`}>
              <input type="checkbox" disabled={blocked} checked={picked[c.chatId] !== undefined} onChange={() => toggle(c)} />
              <span><b>{c.name}</b>{typeof c.members === 'number' && c.members > 0 && <small className="muted"> · {c.members} members</small>}{blocked && <small className="muted"> · only admins can post here</small>}</span>
            </label>
          );
        })}
      </div>
      <small className="muted">One number may send {max} messages to groups a day, a little apart from each other (WhatsApp bans numbers that blast). {tab === 'people' && 'Only message people who expect to hear from you.'}</small>
      {over && <div className="err">You chose {ids.length}: at most {max} at once. Untick some.</div>}
      <div className="stu-foot">
        <b>{ids.length} chosen</b>
        <div className="row">
          <button type="button" className="ghost" onClick={() => onPick({ instanceId: '', chatIds: [], skipped: true })}>Not now</button>
          <button type="button" className="primary" disabled={!ids.length || over} onClick={() => onPick({ instanceId, chatIds: ids, names: picked })}>Use these {ids.length ? `(${ids.length})` : ''}</button>
        </div>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------- the card the owner approves
type Target = { chatId: string; name: string; kind: string; skip: boolean };

export function PublishCard({ args, dryRun, onResult }: { args: any; dryRun: boolean; onResult: (r: unknown) => void }) {
  const dest: string = args.destination ?? 'status';
  const targets: Target[] = args.audience?.targets ?? [];
  const warnings: string[] = args.audience?.warnings ?? [];
  const perDay: number = args.audience?.perDay ?? 30;
  const [timing, setTiming] = useState<'now' | 'later'>(args.payload?.when && args.payload.when !== 'now' ? 'later' : 'now');
  const [when, setWhen] = useState('');
  const [on, setOn] = useState<Record<string, boolean>>(() => Object.fromEntries(targets.map((t) => [t.chatId, !t.skip])));
  const [feedback, setFeedback] = useState('');
  const [asking, setAsking] = useState(false);
  const chosen = targets.filter((t) => on[t.chatId]);
  const withGroups = dest === 'both' || dest === 'groups';
  const withStatus = dest === 'status' || dest === 'both';
  const post = args.post ?? {};
  const bad = (timing === 'later' && !when) || (withGroups && (!chosen.length || chosen.length > perDay));
  const label = dest === 'both' ? 'Status + groups' : dest === 'groups' ? 'Groups' : 'Status';

  const approve = () => onResult({ approved: true, payload: { ...args.payload, when: timing === 'now' ? 'now' : new Date(when).toISOString(), ...(withGroups ? { chatIds: chosen.map((t) => t.chatId) } : {}) } });

  return (
    <div className="ag-card ag-plan">
      <div className="row between"><b>{args.title || 'Send this post'}</b><span className="badge">{label}</span></div>
      {args.summary && <p className="muted" style={{ margin: 0 }}>{args.summary}</p>}
      <div className="ag-pub-post">
        <div className="ag-thumb">{post.hasImage ? (post.kind === 'video' ? <video src={imageUrl(post.id, `${post.state}${post.headline}`)} muted playsInline preload="metadata" /> : <img src={imageUrl(post.id, `${post.state}${post.headline}`)} alt="" />) : <span className="muted">text</span>}</div>
        <div className="stack">
          <b>{post.headline || 'Status post'}</b>
          {post.caption && <small className="muted">{String(post.caption).slice(0, 160)}</small>}
        </div>
      </div>
      {withStatus && <div className="ag-note"><b>Your WhatsApp Status</b><span className="muted">shown to your contacts for 24 hours</span></div>}
      {withGroups && (
        <div className="stack">
          <b>Groups and people ({chosen.length}) <small className="muted">from {args.audience?.number}</small></b>
          <div className="ag-aud-list ag-aud-short">
            {targets.map((t) => (
              <label key={t.chatId} className={`ag-aud-row${on[t.chatId] ? ' on' : ''}${t.skip ? ' off' : ''}`}>
                <input type="checkbox" disabled={t.skip} checked={!!on[t.chatId]} onChange={() => setOn((o) => ({ ...o, [t.chatId]: !o[t.chatId] }))} />
                <span><b>{t.name}</b><small className="muted"> · {t.kind === 'group' ? 'group' : 'person'}{t.skip ? ' · only admins can post, skipped' : ''}</small></span>
              </label>
            ))}
          </div>
          <small className="muted">They are sent one by one, about a minute apart: {chosen.length > 1 ? `about ${Math.max(1, Math.round((chosen.length - 1) * 82 / 60))} min for all.` : 'it is quick.'}</small>
        </div>
      )}
      <div className="stack">
        <div className="st-chips">
          <button type="button" className={`chipb${timing === 'now' ? ' on' : ''}`} onClick={() => setTiming('now')}>Right now</button>
          <button type="button" className={`chipb${timing === 'later' ? ' on' : ''}`} onClick={() => setTiming('later')}>At a chosen time</button>
        </div>
        {timing === 'later' && <label>When?<input type="datetime-local" value={when} onChange={(e) => setWhen(e.target.value)} /></label>}
      </div>
      {dryRun && <div className="st-note amber">Dry run is ON (Outreach settings): nothing will really be sent until you turn it off.</div>}
      {warnings.map((w, i) => <div key={i} className="st-note amber">{w}</div>)}
      {withGroups && chosen.length > perDay && <div className="err">At most {perDay} chats at once. Untick some.</div>}

      {asking ? (
        <form className="row" onSubmit={(e) => { e.preventDefault(); if (feedback.trim()) onResult({ approved: false, feedback: feedback.trim() }); }}>
          <input autoFocus value={feedback} onChange={(e) => setFeedback(e.target.value)} maxLength={400} placeholder="What should change?" style={{ flex: '1 1 240px' }} aria-label="What should change" />
          <button type="submit" disabled={!feedback.trim()}>Send</button><button type="button" className="ghost" onClick={() => setAsking(false)}>Back</button>
        </form>
      ) : (
        <div className="stu-foot">
          <small className="muted">Nothing is sent until you press Approve.</small>
          <div className="row">
            <button type="button" className="ghost" onClick={() => setAsking(true)}>Change something…</button>
            <button type="button" className="primary" disabled={bad} onClick={approve}>{timing === 'now' ? 'Approve: send now' : 'Approve: schedule it'}</button>
          </div>
        </div>
      )}
    </div>
  );
}

/** What happened after Approve, in plain words (the server's result of publish_post). */
export function PublishResult({ r }: { r: any }) {
  const st = r.status, gr = r.groups;
  const at = r.when && r.when !== 'now' ? new Date(r.when).toLocaleString() : '';
  return (
    <div className={`ag-note ${r.ok ? 'ok' : 'bad'}`} style={{ display: 'grid' }}>
      <b>{r.ok ? (at ? 'Scheduled' : 'Sent') : 'Not everything went out'}</b>
      {st && <span className={st.ok ? 'muted' : ''}>{st.state === 'posted' ? 'Posted to your WhatsApp Status.' : st.state === 'scheduled' ? `Status scheduled for ${at}.` : st.state === 'dry-run' ? 'Status: not posted (dry run is ON).' : `Status: ${st.note || 'not posted'}`}</span>}
      {gr && <span className={gr.ok ? 'muted' : ''}>{gr.ok ? `${gr.state === 'scheduled' ? `Groups scheduled for ${at}` : 'Groups: starting within a minute'}: ${gr.count} chat${gr.count === 1 ? '' : 's'}${gr.skipped ? ` (${gr.skipped} skipped)` : ''}${gr.minutes ? `, about ${gr.minutes} min to send all` : ''}.${gr.note ? ` ${gr.note}` : ''}` : `Groups: ${gr.note || 'not sent'}`}</span>}
    </div>
  );
}

export { safeUrl };
