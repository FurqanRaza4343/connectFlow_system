// AI auto-reply: who it answers, the groups where it stays silent, the confirmation step and its activity list.
import { useCallback, useEffect, useState } from 'react';
import { api } from '../../api';
import { ago, usePoll } from '../util';
import { Avatar } from '../chatparts';
import type { AiGroupsInfo, AiLogRow, AiMode, AiState, Group } from './types';

const GROUP_ROWS = 400;     // rows drawn at once (a number can be in hundreds of groups: search narrows it)

export function AiGroups({ instId, info, canEdit, avatars, onSaved }: { instId: string; info?: AiGroupsInfo; canEdit: boolean; avatars: boolean; onSaved: (a: AiState, note: string) => void }) {
  const [open, setOpen] = useState(false);
  const [groups, setGroups] = useState<Group[] | null>(null);
  const [off, setOff] = useState<Set<string>>(new Set());          // the draft: groups where the AI is silent
  const [q, setQ] = useState('');
  const [show, setShow] = useState<'all' | 'off' | 'on'>('all');
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState('');
  useEffect(() => { setOpen(false); setGroups(null); }, [instId]);

  const edit = async () => {
    setErr(''); setQ(''); setShow('all'); setOpen(true); setGroups(null);
    try { const r = await api<{ items: Group[] }>(`/api/groups?instance_id=${instId}`); setGroups(r.items); setOff(new Set(r.items.filter((g) => g.aiMuted).map((g) => g.chatId))); } catch (e: any) { setErr(e.message); }
  };
  const was = new Set((groups || []).filter((g) => g.aiMuted).map((g) => g.chatId));
  const term = q.trim().toLowerCase();
  const shown = (groups || []).filter((g) => (!term || g.name.toLowerCase().includes(term)) && (show === 'all' || (show === 'off') === off.has(g.chatId)));
  const flip = (id: string) => setOff((cur) => { const n = new Set(cur); if (n.has(id)) n.delete(id); else n.add(id); return n; });
  const setMany = (ids: string[], silent: boolean) => setOff((cur) => { const n = new Set(cur); ids.forEach((id) => (silent ? n.add(id) : n.delete(id))); return n; });
  const silence = [...off].filter((id) => !was.has(id));
  const allow = [...was].filter((id) => !off.has(id));
  const save = async () => {
    setErr(''); setBusy(true);
    try {
      const a = await api<AiState>('/api/chats/ai-groups', 'POST', { instanceId: instId, silence, allow });
      setOpen(false);
      onSaved(a, a.groups && a.groups.silent ? `Saved. The AI stays silent in ${a.groups.silent} group${a.groups.silent === 1 ? '' : 's'} and can answer in all the others.` : 'Saved. The AI can answer in every group again.');
    } catch (e: any) { setErr(e.message); }
    setBusy(false);
  };

  return (
    <div style={{ marginTop: 12, paddingTop: 10, borderTop: '1px dashed var(--line)' }}>
      <div className="row between" style={{ gap: 10, flexWrap: 'wrap' }}>
        <div>
          <b>Groups where the AI stays silent</b>{' '}
          <span className={`badge ${info && info.silent ? 'warn' : 'ok'}`}>{info ? (info.silent ? `${info.silent} of ${info.total} silent` : `none silent: all ${info.total} groups`) : '…'}</span>
          <div className="muted" style={{ fontSize: 12.5 }}>
            {info && info.silent > 0 ? <>The AI can answer in the other {info.total - info.silent} group{info.total - info.silent === 1 ? '' : 's'}. It stays silent in:</> : 'The AI can answer in every group. Search your groups and switch it off in the ones you want left alone.'}
          </div>
          {info && info.silent > 0 && (
            <div style={{ display: 'flex', flexDirection: 'row', flexWrap: 'wrap', gap: 6, marginTop: 6 }}>
              {info.silentNames.map((n, i) => <span key={i} style={{ border: '1px solid var(--line)', borderRadius: 99, padding: '2px 10px', fontSize: 12.5, background: 'var(--bg)' }}>{n}</span>)}
              {info.silent > info.silentNames.length && <span className="muted" style={{ fontSize: 12.5, alignSelf: 'center' }}>and {info.silent - info.silentNames.length} more</span>}
            </div>
          )}
        </div>
        {canEdit && !open && <button onClick={edit}>{info && info.silent ? 'Edit' : 'Choose groups'}</button>}
      </div>
      {open && (
        <div style={{ marginTop: 10, border: '1px solid var(--line)', borderRadius: 10, padding: 10 }}>
          {err && <div className="err">{err}</div>}
          {!groups && !err && <div className="skeleton" style={{ height: 80 }} />}
          {groups && !groups.length && <p className="muted" style={{ margin: 0 }}>No groups loaded yet. Open the Groups tab and press "Refresh groups", then come back here.</p>}
          {groups && groups.length > 0 && (
            <>
              <div className="row" style={{ gap: 8, flexWrap: 'wrap', marginBottom: 8 }}>
                <input value={q} onChange={(e) => setQ(e.target.value)} placeholder={`Search ${groups.length} groups`} aria-label="Search groups" style={{ flex: '1 1 200px' }} />
                <select value={show} onChange={(e) => setShow(e.target.value as 'all' | 'off' | 'on')} aria-label="Show">
                  <option value="all">Show all</option><option value="off">AI silent only</option><option value="on">AI answers only</option>
                </select>
              </div>
              <div className="row" style={{ gap: 8, flexWrap: 'wrap', marginBottom: 8 }}>
                <button className="ghost" disabled={!shown.length} onClick={() => setMany(shown.map((g) => g.chatId), true)}>Silence the AI in all {shown.length} shown</button>
                <button className="ghost" disabled={!shown.length} onClick={() => setMany(shown.map((g) => g.chatId), false)}>Let the AI answer in all {shown.length} shown</button>
              </div>
              <div style={{ maxHeight: 360, overflowY: 'auto', display: 'grid', gap: 6, paddingRight: 4 }}>
                {shown.slice(0, GROUP_ROWS).map((g) => {
                  const silent = off.has(g.chatId);
                  return (
                    // a plain row (not a <label>: the app's labels stack their content top to bottom)
                    <div key={g.chatId} onClick={() => flip(g.chatId)} style={{ display: 'flex', flexDirection: 'row', alignItems: 'center', gap: 12, padding: '7px 10px', borderRadius: 10, cursor: 'pointer', background: silent ? 'var(--bg)' : 'transparent', border: '1px solid var(--line)' }}>
                      <input type="checkbox" checked={!silent} onChange={() => flip(g.chatId)} onClick={(e) => e.stopPropagation()} aria-label={`AI answers in ${g.name}`} style={{ width: 18, height: 18, padding: 0, flex: 'none', cursor: 'pointer' }} />
                      <Avatar inst={instId} chatId={g.chatId} name={g.name} size={36} show={avatars} />
                      <div style={{ flex: 1, minWidth: 0 }}>
                        <b style={{ display: 'block', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{g.name}</b>
                        <span className="muted" style={{ fontSize: 12 }}>{g.members === null ? 'Group' : `${g.members} members`}</span>
                      </div>
                      <span className={`badge ${silent ? 'warn' : 'ok'}`} style={{ flex: 'none' }}>{silent ? 'AI silent' : 'AI answers'}</span>
                    </div>
                  );
                })}
                {!shown.length && <p className="muted" style={{ margin: 6 }}>No group matches.</p>}
                {shown.length > GROUP_ROWS && <p className="muted" style={{ margin: 6 }}>Showing the first {GROUP_ROWS} of {shown.length}: search to narrow the list.</p>}
              </div>
              <div className="muted" style={{ fontSize: 12.5, margin: '8px 0' }}>Tick = the AI may answer there, untick = it stays silent. {off.size} of {groups.length} groups silent after saving{silence.length + allow.length ? ` (${silence.length + allow.length} change${silence.length + allow.length === 1 ? '' : 's'} not saved yet)` : ''}.</div>
              <div className="row" style={{ gap: 8 }}><button className="primary" disabled={busy || !(silence.length + allow.length)} onClick={save}>{busy ? 'Saving...' : 'Save'}</button><button className="ghost" onClick={() => setOpen(false)}>Cancel</button></div>
            </>
          )}
          {(!groups || !groups.length) && <div className="row" style={{ marginTop: 8 }}><button className="ghost" onClick={() => setOpen(false)}>Close</button></div>}
        </div>
      )}
    </div>
  );
}

// ---------------------------------------------------------------- AI auto-reply: the confirmation step and the activity list
export function AiPanel({ instId, ai, canEdit, avatars, onClose, onSaved, onGroups }: { instId: string; ai: AiState; canEdit: boolean; avatars: boolean; onClose: () => void; onSaved: (a: AiState) => void; onGroups: (a: AiState, note: string) => void }) {
  const [mode, setMode] = useState<Exclude<AiMode, 'off'>>(ai.mode === 'off' ? 'personal' : ai.mode);
  const [groupsAll, setGroupsAll] = useState(ai.groupsAll);
  const [instructions, setInstructions] = useState(ai.instructions);
  const [ok, setOk] = useState(false);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState('');
  const withGroups = mode !== 'personal';
  const save = async () => {
    setErr(''); setBusy(true);
    try { onSaved(await api<AiState>('/api/chats/ai', 'POST', { instanceId: instId, mode, groupsAll: withGroups && groupsAll, instructions, confirm: ok })); } catch (e: any) { setErr(e.message); }
    setBusy(false);
  };
  const radio = (v: Exclude<AiMode, 'off'>, label: string, hint: string) => (
    <label className="row" style={{ gap: 8, alignItems: 'flex-start', cursor: 'pointer', margin: '6px 0' }}><input type="radio" name="aimode" checked={mode === v} onChange={() => setMode(v)} style={{ marginTop: 3 }} /><span><b>{label}</b><span className="muted" style={{ display: 'block', fontSize: 12.5 }}>{hint}</span></span></label>
  );
  return (
    <div className="card" style={{ marginTop: 12, borderColor: 'var(--brand)' }}>
      <b>Before the AI starts answering</b>
      <p className="muted" style={{ margin: '4px 0 8px' }}>Once it is on, the AI sends WhatsApp messages from this number by itself. Choose carefully what it may answer.</p>
      {err && <div className="err">{err}</div>}
      {!ai.syncChats && <div className="err">Turn on "Keep all chats" for this number first: the AI reads the conversation from it.</div>}
      <div style={{ fontWeight: 600, marginTop: 6 }}>Who should the AI answer?</div>
      {radio('personal', 'Personal chats only', 'One-to-one chats with people. Groups are left alone.')}
      {radio('groups', 'Groups only', 'Only groups. Personal chats are left alone.')}
      {radio('all', 'Everything (personal chats and groups)', 'The AI may answer anybody who writes to this number.')}
      {withGroups && (
        <div style={{ margin: '8px 0 4px 4px' }}>
          <div style={{ fontWeight: 600 }}>In groups</div>
          <label className="row" style={{ gap: 8, alignItems: 'flex-start', cursor: 'pointer', margin: '6px 0' }}><input type="radio" name="gmode" checked={!groupsAll} onChange={() => setGroupsAll(false)} style={{ marginTop: 3 }} /><span><b>Only when someone mentions this number or replies to one of its messages</b> (recommended)</span></label>
          <label className="row" style={{ gap: 8, alignItems: 'flex-start', cursor: 'pointer', margin: '6px 0' }}><input type="radio" name="gmode" checked={groupsAll} onChange={() => setGroupsAll(true)} style={{ marginTop: 3 }} /><span><b>Every message in every group</b><span className="muted" style={{ display: 'block', fontSize: 12.5 }}>Not recommended: an assistant that answers all group chatter annoys the members, gets you removed from groups, and can get the number banned.</span></span></label>
        </div>
      )}
      {withGroups && <AiGroups instId={instId} info={ai.groups} canEdit={canEdit} avatars={avatars} onSaved={onGroups} />}
      <div style={{ fontWeight: 600, marginTop: 10 }}>What should the AI know, and how should it talk?</div>
      <textarea rows={5} value={instructions} onChange={(e) => setInstructions(e.target.value)} maxLength={1500} style={{ width: '100%' }} aria-label="Instructions for the AI"
        placeholder="Example: I am Furqan, I run a web agency. Answer in short Roman Urdu or English. Our office hours are 10am-6pm. Do not quote prices: say I will call back. If someone asks for me personally, say I will reply soon." />
      <div className="muted" style={{ fontSize: 12 }}>{instructions.length}/1500. The AI uses only this and the knowledge in Outreach settings; for anything else it stays silent and tells you. It can also send your <b>templates and files</b> (Assets &rarr; Templates, for example your address and location with a map picture or a PDF) when someone asks for them, as long as "AI replies may use templates and attach files" is on in Outreach &rarr; Setup &rarr; Media.</div>
      <div className="muted" style={{ fontSize: 12.5, marginTop: 10 }}>The AI writes as <b>{ai.persona || 'your sender name'}</b>, the sender name of Outreach &rarr; Setup (change it there any time). It never adds an "automated reply" line and does not say it is an AI on its own. In a one-to-one chat it <b>always answers</b>: when it cannot (an unknown price, money, something sensitive, a strange message) it sends a short reply ("let me check and get back to you", or a question) and you get a notification to follow up. If someone sincerely asks whether they are talking to an AI, it answers honestly and briefly, offers a person, and tells you. In groups it stays quiet when it needs you.</div>
      <div className="muted" style={{ fontSize: 12.5, margin: '10px 0' }}>Always on: only new messages (never old ones), text only; it waits a few seconds before answering; it stays out of a chat for {ai.limits.humanQuietMin} minutes after you write there yourself; at most {ai.limits.perChatHour} replies an hour per chat and {ai.limits.dailyMax} a day; never in chats of your Outreach leads; never in a group or chat that gets a daily campaign post (Daily campaigns tab): replies to your post are left to you; anything sensitive or unknown is left for you (you get a notification). You can pause the AI in any single chat, or turn it off here at any time.</div>
      {ai.dryRun && <div className="err" style={{ background: 'transparent', color: 'var(--text)' }}>Dry-run is ON (Outreach settings), so the AI will only WRITE what it would send; you can read it under "AI activity". Turn dry-run off there when you want it to really send.</div>}
      {mode === 'all' && <div className="err">"Everything" includes your family, friends and every group this number is in.</div>}
      <label className="row" style={{ gap: 8, margin: '10px 0', alignItems: 'flex-start', cursor: 'pointer' }}><input type="checkbox" checked={ok} onChange={(e) => setOk(e.target.checked)} style={{ marginTop: 3 }} /><span><b>I understand and allow it:</b> the AI may send messages from this number by itself, for the chats I chose above.</span></label>
      <div className="row" style={{ gap: 8 }}><button className="primary" disabled={!ok || busy || !ai.syncChats} onClick={save}>{busy ? 'Saving...' : ai.mode === 'off' ? 'Turn on the AI' : 'Save'}</button><button className="ghost" onClick={onClose}>Cancel</button></div>
    </div>
  );
}

export function AiActivity({ instId }: { instId: string }) {
  const [rows, setRows] = useState<AiLogRow[] | null>(null);
  const [err, setErr] = useState('');
  const load = useCallback(() => { api<{ items: AiLogRow[] }>(`/api/chats/ai-log?instance_id=${instId}`).then((r) => { setRows(r.items); setErr(''); }).catch((e) => setErr(e.message)); }, [instId]);
  usePoll(load, 8000, [instId]);
  const badge = (s: AiLogRow['status']) => (s === 'sent' ? 'ok' : s === 'dry' ? 'warn' : s === 'failed' ? 'bad' : '');
  return (
    <div style={{ marginTop: 12 }}>
      {err && <div className="err">{err}</div>}
      {!rows && !err && <div className="skeleton" style={{ height: 80 }} />}
      {rows && !rows.length && <p className="muted">Nothing yet. When the AI is on and someone writes, what it does appears here: what it sent, what it only wrote (dry-run), and what it skipped and why.</p>}
      {rows && rows.length > 0 && (
        <div style={{ display: 'grid', gap: 8, maxHeight: 360, overflowY: 'auto', paddingRight: 6 }}>
          {rows.map((r) => (
            <div key={r.id} style={{ border: '1px solid var(--line)', borderRadius: 10, padding: '8px 10px' }}>
              <div className="row between" style={{ gap: 8 }}><b style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{r.chatName}{r.kind === 'group' ? ' (group)' : ''}</b><span><span className={`badge ${badge(r.status)}`}>{r.status === 'dry' ? 'written, not sent' : r.status}</span> <small className="muted">{ago(r.at)}</small></span></div>
              {r.incoming && <div className="muted" style={{ fontSize: 12.5 }}>They: {r.incoming}</div>}
              {r.reply && <div style={{ fontSize: 13.5, whiteSpace: 'pre-wrap' }}>AI: {r.reply}</div>}
              {r.reason && <div className="muted" style={{ fontSize: 12.5 }}>{r.reason}</div>}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
