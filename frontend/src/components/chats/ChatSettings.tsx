// Settings of the Chats screens for one number: keeping a copy of the chats, profile pictures, and the AI auto-reply.
import { useState } from 'react';
import { api } from '../../api';
import { ago } from '../util';
import { AiActivity, AiGroups, AiPanel } from './AiSettings';
import type { AiState, NumStatus } from './types';

type Props = {
  cur: NumStatus; ai: AiState | null; setAi: (a: AiState | null) => void; canEdit: boolean; isAdmin: boolean;
  reload: () => void; say: (kind: 'ok' | 'err', text: string) => void;
};

export function ChatSettings({ cur, ai, setAi, canEdit, isAdmin, reload, say }: Props) {
  const [aiOpen, setAiOpen] = useState(false);
  const [logOpen, setLogOpen] = useState(false);
  const [syncing, setSyncing] = useState(false);
  const fail = (e: any) => say('err', e.message);

  const toggle = async (enabled: boolean) => {
    try { await api('/api/chats/sync-toggle', 'POST', { instanceId: cur.id, enabled }); say('ok', enabled ? 'Done. New messages are kept from now on. Press "Load recent chats" to pull what WhatsApp already has.' : 'Switched off. Existing copies stay until they expire; nothing new is stored.'); reload(); } catch (e) { fail(e); }
  };
  const toggleAvatars = async (enabled: boolean) => { try { await api('/api/chats/avatars-toggle', 'POST', { instanceId: cur.id, enabled }); reload(); } catch (e) { fail(e); } };
  const syncNow = async () => {
    setSyncing(true);
    try {
      const r = await api<{ chats: number; groups: number; messages: number; warnings: string[]; total: number }>('/api/chats/sync', 'POST', { instanceId: cur.id });
      say('ok', `Loaded ${r.chats} chats, ${r.groups} groups and ${r.messages} recent messages.${r.warnings.length ? ' Note: ' + r.warnings.join('; ') : ''}`); reload();
    } catch (e) { fail(e); }
    setSyncing(false);
  };
  const aiOff = async () => {
    try { setAi(await api<AiState>('/api/chats/ai', 'POST', { instanceId: cur.id, mode: 'off', groupsAll: false, instructions: ai?.instructions ?? '' })); say('ok', 'The AI is switched off. It will not answer anything from now on.'); } catch (e) { fail(e); }
  };
  const aiLabel = !ai || ai.mode === 'off' ? 'off' : ai.mode === 'personal' ? 'on: personal chats' : ai.mode === 'groups' ? `on: groups (${ai.groupsAll ? 'every message' : 'when addressed'})` : `on: personal + groups${ai.groupsAll ? ' (every group message)' : ''}`;

  return (
    <div className="gc-stack">
      <section className="card gc-sec">
        <div className="gc-sec-h"><h3>Keep a copy of the chats</h3>{cur.syncChats && <span className="badge ok">on</span>}</div>
        {!cur.syncChats ? (
          <>
            <p className="muted">Right now only your outreach leads show up in the Outreach inbox. Switch this on to also see your other chats and groups on the Chats tab. A copy of the messages (including other people's) is stored on this server and deleted automatically after {cur.retentionDays} days; pictures, voice notes and files that people send are kept by our WhatsApp gateway for up to 30 days so you can open them here. WhatsApp only gives us what it sends while the number is linked, so very old history cannot be loaded.</p>
            {isAdmin ? <button className="primary" onClick={() => toggle(true)}>Turn on for {cur.label}</button> : <span className="muted">Ask an owner or admin to turn this on.</span>}
          </>
        ) : (
          <>
            <div className="muted">{cur.chats} chats · {cur.groups} groups · {cur.messages} messages stored · last load {ago(cur.syncedAt)} · kept {cur.retentionDays} days</div>
            <div className="row" style={{ marginTop: 10 }}>
              {canEdit && <button onClick={syncNow} disabled={syncing || cur.status !== 'ready'}>{syncing ? 'Loading…' : 'Load recent chats'}</button>}
              {isAdmin && <button className="ghost" onClick={() => toggle(false)}>Turn off</button>}
            </div>
            <label className="gc-check" style={{ marginTop: 14 }}>
              <input type="checkbox" checked={cur.showAvatars} disabled={!isAdmin} onChange={(e) => toggleAvatars(e.target.checked)} />
              <span><b>Show profile pictures</b><small className="muted">Off by default. Every picture is an extra lookup that WhatsApp sees, and many lookups in a row can make WhatsApp log a number out. If you turn it on, pictures load slowly (a few a minute) and are remembered for a day.</small></span>
            </label>
          </>
        )}
      </section>

      {cur.syncChats && (
        <section className="card gc-sec">
          <div className="gc-sec-h"><h3>AI auto-reply</h3><span className={`badge ${ai && ai.mode !== 'off' ? 'ok' : ''}`}>{aiLabel}</span></div>
          <p className="muted" style={{ marginTop: 0 }}>{ai && ai.mode !== 'off' ? `Today: ${ai.today.sent ?? 0} sent${ai.dryRun ? `, ${ai.today.dry ?? 0} written but NOT sent (dry-run is on)` : ''}, ${ai.today.skipped ?? 0} skipped.` : 'Let an AI answer your chats by itself while you are away. You choose who it answers, and you confirm first.'}</p>
          <div className="row">
            {isAdmin && (!ai || ai.mode === 'off') && <button className="primary" onClick={() => setAiOpen(true)}>Turn on…</button>}
            {isAdmin && ai && ai.mode !== 'off' && <button onClick={() => setAiOpen(true)}>Settings</button>}
            {isAdmin && ai && ai.mode !== 'off' && <button className="ghost" onClick={aiOff}>Turn off</button>}
            <button className="ghost" onClick={() => setLogOpen((v) => !v)}>{logOpen ? 'Hide activity' : 'AI activity'}</button>
          </div>
          {ai && (ai.mode === 'groups' || ai.mode === 'all') && <AiGroups instId={cur.id} info={ai.groups} canEdit={canEdit} avatars={cur.showAvatars} onSaved={(a, note) => { setAi(a); say('ok', note); }} />}
          {aiOpen && ai && <AiPanel instId={cur.id} ai={ai} canEdit={canEdit} avatars={cur.showAvatars} onGroups={(a, note) => { setAi(a); say('ok', note); }} onClose={() => setAiOpen(false)} onSaved={(a) => { setAi(a); setAiOpen(false); say('ok', a.mode === 'off' ? 'The AI is switched off.' : 'The AI is on. It answers only new messages from now on.'); }} />}
          {logOpen && <AiActivity instId={cur.id} />}
        </section>
      )}
    </div>
  );
}
