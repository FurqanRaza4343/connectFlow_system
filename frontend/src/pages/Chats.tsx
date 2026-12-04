import { useCallback, useEffect, useState } from 'react';
import { api, Me } from '../api';
import { usePoll } from '../components/util';
import { ChatsView } from '../components/chats/ChatsView';
import { GroupsView } from '../components/chats/GroupsView';
import { SendsView } from '../components/chats/SendsView';
import { Campaigns } from '../components/chats/Campaigns';
import { ChatSettings } from '../components/chats/ChatSettings';
import type { AiState, CTarget, Chat, NumStatus } from '../components/chats/types';
import '../chats.css';

const TABS = [['chats', 'Chats'], ['groups', 'Groups'], ['campaigns', 'Daily campaigns'], ['history', 'History'], ['settings', 'Settings']] as const;
type Sub = typeof TABS[number][0];
const SUB_KEY = 'cf.chats.sub';

export function Chats({ me, go }: { me: Me; go: (hash: string) => void }) {
  const [sub, setSub] = useState<Sub>(() => { const v = sessionStorage.getItem(SUB_KEY); return (TABS.some(([k]) => k === v) ? v : 'chats') as Sub; });
  const [nums, setNums] = useState<NumStatus[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [inst, setInst] = useState('');
  const [openChat, setOpenChat] = useState<Chat | null>(null);          // set by "Open chat" in the Groups tab
  const [seed, setSeed] = useState<CTarget[] | null>(null);              // groups ticked in the Groups tab -> a new campaign
  const [ai, setAi] = useState<AiState | null>(null);
  const [note, setNote] = useState<{ kind: 'ok' | 'err'; text: string } | null>(null);
  const canEdit = ['owner', 'admin', 'operator'].includes(me.role);
  const isAdmin = ['owner', 'admin'].includes(me.role);

  const pick = (s: Sub) => { setSub(s); setNote(null); sessionStorage.setItem(SUB_KEY, s); };
  const say = useCallback((kind: 'ok' | 'err', text: string) => setNote({ kind, text }), []);
  const loadNums = useCallback(() => { api<NumStatus[]>('/api/chats/status').then((r) => { setNums(r); setLoaded(true); setInst((c) => c || r.find((n) => n.status === 'ready')?.id || r[0]?.id || ''); }).catch((e) => { setLoaded(true); say('err', e.message); }); }, [say]);
  usePoll(loadNums, 20000);
  const cur = nums.find((n) => n.id === inst);
  const loadAi = useCallback(() => { if (inst) api<AiState>(`/api/chats/ai?instance_id=${inst}`).then(setAi).catch(() => setAi(null)); }, [inst]);
  usePoll(loadAi, 20000, [inst]);
  useEffect(() => { setNote(null); }, [inst]);

  const aiOn = !!ai && ai.mode !== 'off';

  return (
    <div className="chp">
      <header className="chp-head">
        <div>
          <h2>Chats &amp; groups</h2>
          <p className="muted">Read and answer your WhatsApp chats, send one message to several groups, or schedule a daily post.</p>
        </div>
        {nums.length > 1 && (
          <label className="chp-num">WhatsApp number
            <select value={inst} onChange={(e) => setInst(e.target.value)} aria-label="WhatsApp number">{nums.map((n) => <option key={n.id} value={n.id}>{n.label}{n.phone ? ` · +${n.phone}` : ''}{n.status !== 'ready' ? ` (${n.status})` : ''}</option>)}</select>
          </label>
        )}
      </header>

      <nav className="subtabs" aria-label="Chats sections">
        {TABS.map(([k, l]) => <button key={k} className={sub === k ? 'on' : ''} aria-current={sub === k ? 'page' : undefined} onClick={() => pick(k)}>{l}</button>)}
      </nav>

      {note && <div className={note.kind === 'ok' ? 'okbox' : 'err'} role={note.kind === 'ok' ? 'status' : 'alert'}>{note.text}</div>}
      {loaded && !nums.length && <div className="card muted">Link a WhatsApp number first (WhatsApp numbers).</div>}
      {!loaded && <div className="skeleton" style={{ height: 120 }} />}
      {cur && cur.status !== 'ready' && <div className="err">This number is not connected right now (status: {cur.status}). Open "WhatsApp numbers" and scan the QR code again. You can still read stored chats, but nothing can be sent until it is linked.</div>}

      {cur && sub === 'chats' && (cur.syncChats ? (
        <>
          <div className="chp-strip">
            <span>AI auto-reply: <b>{aiOn ? 'on' : 'off'}</b></span>
            <button className="link" onClick={() => pick('settings')}>{aiOn ? 'Change' : 'Set up'}</button>
          </div>
          <ChatsView inst={cur} go={go} canEdit={canEdit} open={openChat} aiOn={aiOn} />
        </>
      ) : (
        <div className="card gc-empty">
          <h3>See all your chats here</h3>
          <p className="muted">Your chats and groups are not stored yet. Turn on "Keep a copy of the chats" in Settings and you can read and answer them from this page. Groups and daily campaigns work without it.</p>
          <button className="primary" onClick={() => pick('settings')}>Open Settings</button>
        </div>
      ))}
      {cur && sub === 'groups' && (
        <GroupsView inst={cur} canEdit={canEdit} onStarted={() => pick('history')}
          onOpenChat={(g) => { setOpenChat({ instanceId: cur.id, chatId: g.chatId, kind: 'group', name: g.name, lastBody: '', lastDirection: '', lastAt: g.lastAt, unread: 0, leadId: null }); pick('chats'); }}
          onCampaign={(gs) => { setSeed(gs.map((g) => ({ chatId: g.chatId, name: g.name, kind: 'group' as const }))); pick('campaigns'); }} />
      )}
      {cur && sub === 'campaigns' && <Campaigns nums={nums} inst={cur} canEdit={canEdit} seed={seed} onSeedUsed={() => setSeed(null)} onHistory={() => pick('history')} />}
      {cur && sub === 'history' && <SendsView inst={cur} canEdit={canEdit} onOpenCampaigns={() => pick('campaigns')} />}
      {cur && sub === 'settings' && <ChatSettings cur={cur} ai={ai} setAi={setAi} canEdit={canEdit} isAdmin={isAdmin} reload={loadNums} say={say} />}
    </div>
  );
}
