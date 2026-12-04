// All chats of a number: read, and write like in WhatsApp (text, files, voice notes, replies).
import { useCallback, useEffect, useRef, useState } from 'react';
import { api } from '../../api';
import { ago, usePoll } from '../util';
import { Avatar, Bubble, Composer, Msg } from '../chatparts';
import type { Chat, NumStatus } from './types';

export function ChatsView({ inst, go, canEdit, open, aiOn }: { inst: NumStatus; go: (hash: string) => void; canEdit: boolean; open: Chat | null; aiOn: boolean }) {
  const [kind, setKind] = useState<'all' | 'individual' | 'group'>('all');
  const [q, setQ] = useState('');
  const [list, setList] = useState<Chat[] | null>(null);
  const [sel, setSel] = useState<Chat | null>(open && open.instanceId === inst.id ? open : null);
  const [msgs, setMsgs] = useState<Msg[] | null>(null);
  const [older, setOlder] = useState<Msg[]>([]);
  const [noMore, setNoMore] = useState(false);
  const [replyTo, setReplyTo] = useState<Msg | null>(null);
  const [err, setErr] = useState('');
  const body = useRef<HTMLDivElement>(null);
  const stick = useRef(true);   // keep the view at the newest message unless the person scrolled up to read

  useEffect(() => { setSel(open && open.instanceId === inst.id ? open : null); }, [open, inst.id]);   // "Open chat" from the Groups tab, or another number picked
  const loadList = useCallback(() => { api<{ items: Chat[] }>(`/api/chats?instance_id=${inst.id}&kind=${kind}&q=${encodeURIComponent(q)}`).then((r) => { setList(r.items); setErr(''); }).catch((e) => setErr(e.message)); }, [inst.id, kind, q]);
  usePoll(loadList, 12000, [inst.id, kind, q]);
  const loadMsgs = useCallback(() => { if (sel) api<{ items: Msg[] }>(`/api/chats/messages?instance_id=${inst.id}&chat_id=${encodeURIComponent(sel.chatId)}`).then((r) => setMsgs(r.items)).catch((e) => setErr(e.message)); }, [inst.id, sel]);
  useEffect(() => { setMsgs(null); setOlder([]); setNoMore(false); setReplyTo(null); stick.current = true; if (sel) api('/api/chats/read', 'POST', { instanceId: inst.id, chatId: sel.chatId }).catch(() => { /* not important */ }); }, [sel, inst.id]);
  usePoll(loadMsgs, 8000, [sel?.chatId, inst.id]);
  const all = msgs ? [...older.filter((o) => !msgs.some((m) => m.id === o.id)), ...msgs] : null;
  // scroll ONLY the message area (scrollIntoView would also scroll the whole page and push the header out of view)
  useEffect(() => { const el = body.current; if (el && stick.current) el.scrollTop = el.scrollHeight; }, [all?.length, sel?.chatId]);

  const loadOlder = async () => {
    if (!sel || !all?.length) return;
    try { const r = await api<{ items: Msg[] }>(`/api/chats/messages?instance_id=${inst.id}&chat_id=${encodeURIComponent(sel.chatId)}&before=${encodeURIComponent(all[0].at)}`); stick.current = false; setOlder((o) => [...r.items, ...o]); if (r.items.length < 80) setNoMore(true); }
    catch (e: any) { setErr(e.message); }
  };
  const toggleMute = async () => {
    if (!sel) return;
    try { await api('/api/chats/ai-mute', 'POST', { instanceId: inst.id, chatId: sel.chatId, muted: !sel.aiMuted }); setSel({ ...sel, aiMuted: !sel.aiMuted }); loadList(); } catch (e: any) { setErr(e.message); }
  };
  const sent = (m: Msg) => { stick.current = true; setMsgs((cur) => (cur && !cur.some((x) => x.id === m.id) ? [...cur, m] : cur)); loadList(); };
  const blocked = inst.status !== 'ready' ? `This number is not connected (${inst.status}). Link it from WhatsApp numbers to send.` : !canEdit ? 'Your role can read chats but not send messages.' : '';

  return (
    <div className={`inbox chats-inbox${sel ? ' has-thread' : ''}`}>
      <aside className="inbox-list card">
        <div className="chips" style={{ margin: '0 0 10px' }}>{([['all', 'All'], ['individual', 'People'], ['group', 'Groups']] as const).map(([k, l]) => <button key={k} className={`chipb${kind === k ? ' on' : ''}`} onClick={() => setKind(k)}>{l}</button>)}</div>
        <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search name, number or text" aria-label="Search chats" style={{ width: '100%', marginBottom: 10 }} />
        {err && <div className="err">{err}</div>}
        {!list && !err && [0, 1, 2].map((i) => <div key={i} className="skeleton" style={{ height: 58, marginBottom: 8 }} />)}
        {list?.map((c) => (
          <button key={c.chatId} className={`conv${sel?.chatId === c.chatId ? ' on' : ''}`} onClick={() => setSel(c)}>
            <div className="conv-row">
              <Avatar inst={inst.id} chatId={c.chatId} name={c.name} show={inst.showAvatars} />
              <div className="conv-text">
                <div className="row between"><b className="conv-name">{c.name}</b><small className="muted">{ago(c.lastAt)}</small></div>
                <div className="conv-last muted">{c.lastDirection === 'out' ? 'You: ' : ''}{c.lastBody.slice(0, 70)}</div>
                <div className="row" style={{ gap: 6, flexWrap: 'wrap' }}>{c.kind === 'group' && <span className="tag">group</span>}{c.leadId && <span className="tag via">lead</span>}{c.unread > 0 && <span className="badge warn">{c.unread} new</span>}</div>
              </div>
            </div>
          </button>
        ))}
        {list && !list.length && <p className="muted" style={{ textAlign: 'center', padding: '24px 8px' }}>No chats yet. Press "Load recent chats" above, or wait for the next message: new messages appear here by themselves.</p>}
      </aside>
      <section className="inbox-thread card">
        {!sel && <div className="muted thread-empty">Choose a chat to read it and reply: you can type, attach a picture, video or file, or record a voice note.</div>}
        {sel && (
          <>
            <div className="row between thread-head">
              <div className="row" style={{ gap: 10 }}>
                <button className="ghost back-btn" onClick={() => setSel(null)} aria-label="Back to chats">←</button>
                <Avatar inst={inst.id} chatId={sel.chatId} name={sel.name} size={38} show={inst.showAvatars} />
                <div><b>{sel.name}</b><div className="muted" style={{ fontSize: 12.5 }}>{sel.kind === 'group' ? 'Group' : `+${sel.chatId.split('@')[0]}`}</div></div>
              </div>
              <div className="row" style={{ gap: 10 }}>
                {aiOn && canEdit && <button className="ghost" onClick={toggleMute} title={sel.aiMuted ? 'The AI is paused in this chat. Click to let it answer here again.' : 'Stop the AI from answering in this chat'}>{sel.aiMuted ? 'AI paused here · resume' : 'Pause AI here'}</button>}
                {sel.leadId && <button className="link" onClick={() => go('outreach/inbox')}>Open in Outreach →</button>}
              </div>
            </div>
            <div className="thread-body" ref={body} onScroll={(e) => { const t = e.currentTarget; stick.current = t.scrollHeight - t.scrollTop - t.clientHeight < 120; }}>
              {!all && <div className="skeleton" style={{ height: 120 }} />}
              {all && all.length >= 80 && !noMore && <button className="ghost" style={{ justifySelf: 'center' }} onClick={loadOlder}>Load earlier messages</button>}
              {all?.map((m) => <Bubble key={m.id} m={m} inst={inst.id} group={sel.kind === 'group'} onReply={blocked ? undefined : setReplyTo} />)}
              {all && !all.length && <p className="muted" style={{ textAlign: 'center' }}>No stored messages for this chat yet. Write the first one below.</p>}
            </div>
            <Composer inst={inst.id} chatId={sel.chatId} disabledReason={blocked} replyTo={replyTo} onCancelReply={() => setReplyTo(null)} onSent={sent} />
          </>
        )}
      </section>
    </div>
  );
}
