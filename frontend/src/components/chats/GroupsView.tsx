// The number's groups, and the one-off message to several of them.
import { useCallback, useEffect, useState } from 'react';
import { api } from '../../api';
import { ago, usePoll } from '../util';
import { Asset, assetFile, Thumb } from '../media';
import { Avatar } from '../chatparts';
import type { Group, Limits, NumStatus, Preview } from './types';

export function GroupsView({ inst, canEdit, onStarted, onOpenChat, onCampaign }: { inst: NumStatus; canEdit: boolean; onStarted: () => void; onOpenChat: (g: Group) => void; onCampaign: (g: Group[]) => void }) {
  const [groups, setGroups] = useState<Group[] | null>(null);
  const [q, setQ] = useState('');
  const [picked, setPicked] = useState<string[]>([]);
  const [limits, setLimits] = useState<Limits | null>(null);
  const [err, setErr] = useState('');
  const [msg, setMsg] = useState('');
  const [busy, setBusy] = useState(false);
  const [panel, setPanel] = useState(false);

  const load = useCallback(() => { api<{ items: Group[] }>(`/api/groups?instance_id=${inst.id}&q=${encodeURIComponent(q)}`).then((r) => { setGroups(r.items); setErr(''); }).catch((e) => setErr(e.message)); }, [inst.id, q]);
  usePoll(load, 20000, [inst.id, q]);
  useEffect(() => { api<Limits>('/api/group-sends/limits').then(setLimits).catch(() => { /* shown later */ }); }, []);
  useEffect(() => { setPicked([]); setPanel(false); }, [inst.id]);

  const refresh = async () => {
    setErr(''); setMsg(''); setBusy(true);
    try { const r = await api<{ groups: number; detailsComing: number }>('/api/groups/refresh', 'POST', { instanceId: inst.id }); setMsg(`${r.groups} groups found. Members and admin-only settings are filled in over the next minute.`); load(); setTimeout(load, 15000); setTimeout(load, 45000); setTimeout(load, 90000); }
    catch (e: any) { setErr(e.message); }
    setBusy(false);
  };
  const muteGroup = async (g: Group) => {
    setErr(''); setMsg('');
    try { await api('/api/chats/ai-groups', 'POST', g.aiMuted ? { instanceId: inst.id, allow: [g.chatId] } : { instanceId: inst.id, silence: [g.chatId] }); setGroups((cur) => (cur ? cur.map((x) => (x.chatId === g.chatId ? { ...x, aiMuted: !g.aiMuted } : x)) : cur)); } catch (e: any) { setErr(e.message); }
  };
  const max = limits?.maxGroups ?? 10;
  const toggleOne = (id: string) => setPicked((p) => (p.includes(id) ? p.filter((x) => x !== id) : p.length >= max ? p : [...p, id]));
  const chosen = (groups || []).filter((g) => picked.includes(g.chatId));

  return (
    <div>
      {err && <div className="err">{err}</div>}{msg && <div className="okbox">{msg}</div>}
      <div className="card">
        <div className="row between" style={{ gap: 10, flexWrap: 'wrap', marginBottom: 10 }}>
          <div><b>Your groups</b> <span className="muted">{groups ? `${groups.length} found` : ''}</span><div className="muted" style={{ fontSize: 12.5 }}>Tick up to {max} groups, then write one message now or make a daily campaign for them.</div></div>
          <div className="row" style={{ gap: 8 }}><input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search groups" aria-label="Search groups" />{canEdit && <button onClick={refresh} disabled={busy || inst.status !== 'ready'}>{busy ? 'Reading…' : 'Refresh groups'}</button>}</div>
        </div>
        {!groups && !err && <div className="skeleton" style={{ height: 120 }} />}
        {groups && !groups.length && <p className="muted" style={{ textAlign: 'center', padding: 20 }}>No groups loaded yet. Press "Refresh groups" to read them from WhatsApp.</p>}
        {groups && groups.length > 0 && (
          <div style={{ overflowX: 'auto' }}>
            <table style={{ width: '100%' }}>
              <thead><tr><th style={{ width: 36 }} /><th style={{ textAlign: 'left' }}>Group</th><th>Members</th><th>You are</th><th>Who can post</th><th>Last activity</th><th title="Whether the chat AI may answer in this group">AI replies</th><th /></tr></thead>
              <tbody>
                {groups.map((g) => {
                  const blocked = g.announce === true && g.isAdmin === false;
                  return (
                    <tr key={g.chatId} className={picked.includes(g.chatId) ? 'on' : ''}>
                      <td><input type="checkbox" checked={picked.includes(g.chatId)} onChange={() => toggleOne(g.chatId)} disabled={!canEdit || (!picked.includes(g.chatId) && picked.length >= max)} aria-label={`Select ${g.name}`} /></td>
                      <td style={{ textAlign: 'left' }}><span className="row" style={{ gap: 10 }}><Avatar inst={inst.id} chatId={g.chatId} name={g.name} size={34} show={inst.showAvatars} /><b>{g.name}</b></span></td>
                      <td style={{ textAlign: 'center' }}>{g.members ?? '…'}</td>
                      <td style={{ textAlign: 'center' }}>{g.isAdmin === null ? '…' : g.isAdmin ? <span className="badge ok">admin</span> : 'member'}</td>
                      <td style={{ textAlign: 'center' }}>{g.announce === null ? '…' : g.announce ? <span className={`badge ${blocked ? 'bad' : 'warn'}`}>admins only</span> : 'everyone'}</td>
                      <td style={{ textAlign: 'center' }} className="muted">{g.lastAt ? ago(g.lastAt) : '-'}</td>
                      <td style={{ textAlign: 'center' }}>{canEdit ? <button className="ghost" onClick={() => muteGroup(g)} title={g.aiMuted ? 'The AI stays silent in this group. Click to let it answer here.' : 'The AI may answer in this group. Click to silence it here.'}>{g.aiMuted ? <span className="badge warn">silent</span> : <span className="badge ok">on</span>}</button> : g.aiMuted ? <span className="badge warn">silent</span> : <span className="badge ok">on</span>}</td>
                      <td style={{ textAlign: 'right' }}><button className="ghost" onClick={() => onOpenChat(g)} disabled={!inst.syncChats} title={inst.syncChats ? 'Read and write in this group' : 'Turn on "Keep all chats" (Chats tab) to chat here'}>Open chat</button></td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
        {canEdit && groups && groups.length > 0 && (
          <div className="row between" style={{ marginTop: 12, gap: 10, flexWrap: 'wrap' }}>
            <span className="muted">{picked.length ? `${picked.length} selected` : 'Nothing selected'}{picked.length >= max ? ` (limit ${max})` : ''}</span>
            <div className="row" style={{ gap: 8 }}>
              <button disabled={!picked.length} onClick={() => onCampaign(chosen)} title="Send a post to these groups every day at a time you choose">Make a daily campaign</button>
              <button className="primary" disabled={!picked.length} onClick={() => setPanel(true)}>Write a message for {picked.length || 'the'} selected group{picked.length === 1 ? '' : 's'}</button>
            </div>
          </div>
        )}
      </div>
      {panel && <SendPanel inst={inst} chosen={chosen} limits={limits} onClose={() => setPanel(false)} onStarted={() => { setPanel(false); setPicked([]); onStarted(); }} />}
    </div>
  );
}

export function SendPanel({ inst, chosen, limits, onClose, onStarted }: { inst: NumStatus; chosen: Group[]; limits: Limits | null; onClose: () => void; onStarted: () => void }) {
  const [text, setText] = useState('');
  const [asset, setAsset] = useState<string | null>(null);
  const [images, setImages] = useState<Asset[]>([]);
  const [gapMin, setGapMin] = useState(45);
  const [gapMax, setGapMax] = useState(120);
  const [alsoStatus, setAlsoStatus] = useState(false);
  const [pv, setPv] = useState<Preview | null>(null);
  const [err, setErr] = useState('');
  const [busy, setBusy] = useState(false);
  useEffect(() => { api<{ items: Asset[] }>('/api/assets').then((r) => setImages(r.items.filter((a) => a.kind === 'image'))).catch(() => { /* optional */ }); }, []);
  useEffect(() => { setPv(null); }, [text, asset, gapMin, gapMax, chosen.length, alsoStatus]);
  const body = () => ({ instanceId: inst.id, chatIds: chosen.map((g) => g.chatId), text, assetId: asset, gapMin, gapMax, alsoStatus });
  const statusMax = limits?.statusTextMax ?? 900;

  const review = async () => { setErr(''); setBusy(true); try { setPv(await api<Preview>('/api/group-sends/preview', 'POST', body())); } catch (e: any) { setErr(e.message); } setBusy(false); };
  const start = async () => { setErr(''); setBusy(true); try { await api('/api/group-sends', 'POST', body()); onStarted(); } catch (e: any) { setErr(e.message); } setBusy(false); };

  return (
    <div className="card" style={{ marginTop: 12 }}>
      <div className="row between"><b>Message to {chosen.length} group{chosen.length === 1 ? '' : 's'}</b><button className="ghost" onClick={onClose}>Close</button></div>
      <div className="muted" style={{ fontSize: 12.5, margin: '4px 0 8px' }}>{chosen.map((g) => g.name).join(' · ')}</div>
      {err && <div className="err">{err}</div>}
      <textarea rows={5} value={text} onChange={(e) => setText(e.target.value)} placeholder="Write the message…" maxLength={asset ? 1024 : 4096} aria-label="Message" style={{ width: '100%' }} />
      <div className="muted" style={{ fontSize: 12 }}>{text.length}/{asset ? 1024 : 4096}{asset ? ' (the text becomes the picture caption)' : ''}</div>
      {images.length > 0 && (
        <div style={{ marginTop: 10 }}>
          <div className="muted" style={{ fontSize: 12.5, marginBottom: 6 }}>Optional picture (from your media library)</div>
          <div className="row" style={{ gap: 8, flexWrap: 'wrap' }}>
            <button className={`chipb${asset === null ? ' on' : ''}`} onClick={() => setAsset(null)}>No picture</button>
            {images.slice(0, 12).map((a) => <button key={a.id} className={`chipb${asset === a.id ? ' on' : ''}`} onClick={() => setAsset(a.id)} title={a.label} style={{ padding: 4 }}><div style={{ width: 44, height: 44 }}><Thumb kind="image" label={a.label} src={a.thumbUrl || assetFile(a.id)} /></div></button>)}
          </div>
        </div>
      )}
      <label className="row" style={{ gap: 8, marginTop: 12, alignItems: 'flex-start', cursor: 'pointer' }}>
        <input type="checkbox" checked={alsoStatus} onChange={(e) => setAlsoStatus(e.target.checked)} style={{ marginTop: 3 }} />
        <span><b>Also post this to my WhatsApp Status</b><span className="muted" style={{ display: 'block', fontSize: 12.5 }}>One composer for both. The Status goes to your contacts (WhatsApp has no Status for groups), straight away; the groups follow one by one. Text up to {statusMax} characters{asset ? '; the picture is posted as a picture status' : ''}.</span></span>
      </label>
      {alsoStatus && text.length > statusMax && <div className="err" style={{ marginTop: 8 }}>The text is {text.length} characters: a Status can have at most {statusMax}. Shorten it or untick the Status option.</div>}
      <div className="row" style={{ gap: 12, marginTop: 12, flexWrap: 'wrap', alignItems: 'center' }}>
        <label className="muted">Wait between groups (seconds)</label>
        <input type="number" min={limits?.gapFloor ?? 20} max={900} value={gapMin} onChange={(e) => setGapMin(Number(e.target.value))} style={{ width: 80 }} aria-label="Minimum gap" /> to
        <input type="number" min={gapMin} max={900} value={gapMax} onChange={(e) => setGapMax(Number(e.target.value))} style={{ width: 80 }} aria-label="Maximum gap" />
        <span className="muted" style={{ fontSize: 12 }}>(random inside this range: it looks natural and keeps the number safer)</span>
      </div>
      {!pv && <div style={{ marginTop: 12 }}><button className="primary" disabled={busy || (!text.trim() && !asset)} onClick={review}>{busy ? 'Checking…' : 'Review before sending'}</button></div>}
      {pv && (
        <div style={{ marginTop: 12 }}>
          <div className="okbox" style={{ marginBottom: 8 }}><b>{pv.count} group{pv.count === 1 ? '' : 's'}</b>, about {pv.estimatedMinutes} min in total ({pv.gapMin}-{pv.gapMax} s between groups). {pv.remainingToday} message(s) left today.</div>
          {pv.warnings.map((w, i) => <div key={i} className="err" style={{ background: 'transparent', borderColor: 'var(--warn)', color: 'var(--text)' }}>⚠ {w}</div>)}
          <ul style={{ margin: '8px 0', paddingLeft: 18 }}>{pv.groups.map((g) => <li key={g.chatId}>{g.name}{g.skip ? <span className="badge bad" style={{ marginLeft: 6 }}>will be skipped</span> : null}</li>)}</ul>
          <div className="row" style={{ gap: 8 }}><button className="primary" disabled={busy} onClick={start}>{busy ? 'Starting…' : pv.dryRun ? 'Start (dry-run: nothing will be sent)' : alsoStatus ? 'Post Status and start the groups' : 'Start sending'}</button><button className="ghost" onClick={() => setPv(null)}>Edit</button></div>
        </div>
      )}
    </div>
  );
}
