// The Status AI agent as a PAGE (the "AI Agent" tab), not a popup: a chat over the AG-UI protocol on the left, what it made on the right. The agent reads the workspace's data,
// asks what it needs (how long the video, logo or not, branded or picture only), shows a plan card and makes things only after the owner approves it, and its words arrive as it writes
// them (streaming). See backend/app/status_agent.py and docs/STATUS_AGENT.md.
import { useEffect, useMemo, useRef, useState } from 'react';
import { api, workspaceHeaders } from '../../api';
import { AgCandidate, AgChat, AgMessage, AgPostCard, applyEvent, emptyChat, newId, runAgent } from './agui';
import { AudiencePicker, PublishCard, PublishResult, safeUrl } from './AgentPublish';
import { errText, imageUrl, Notify, Post, StatusData, useElapsed } from './shared';

type Props = { data: StatusData; canEdit: boolean; notify: Notify; onOpen: (p: Post) => void; presetWhen?: string };

const parse = (s: string | undefined): any => { try { return JSON.parse(s || '{}'); } catch { return {}; } };

const STARTERS: Array<[string, string]> = [
  ['🎬 Make a video', 'I want a video for my Status.'],
  ['🖼 Make pictures', 'I want AI pictures for my Status.'],
  ['🌐 Photo from the web', 'I want a Status post with a free photo from the web.'],
  ['🃏 A free card', 'Make me a free designed card for my Status.'],
  ['📤 Send to groups', 'I want to send one of my drafts to my WhatsApp groups (and maybe my Status).'],
  ['📅 Plan my week', 'Plan a Status campaign for this week.'],
  ['📋 What is planned?', 'What is planned in my Status right now?'],
];

/** The conversation survives a page reload (this tab only) and never crosses over to another workspace. */
const storeKey = () => `cf.status.agent.${workspaceHeaders()['X-Workspace'] ?? ''}`;
function restore(): AgChat {
  try {
    const j = JSON.parse(sessionStorage.getItem(storeKey()) || 'null');
    if (j && Array.isArray(j.messages)) return { ...emptyChat(), messages: j.messages, state: { ...emptyChat().state, ...j.state, candidates: [] } };
  } catch { /* a broken copy is ignored */ }
  return emptyChat();
}

export function AgentChat({ data, canEdit, notify, onOpen, presetWhen }: Props) {
  const [chat, setChat] = useState<AgChat>(restore);
  const ref = useRef<AgChat>(chat);
  const [input, setInput] = useState('');
  const [since, setSince] = useState<number | null>(null);
  const abort = useRef<AbortController | null>(null);
  const thread = useRef(newId());
  const feed = useRef<HTMLDivElement>(null);
  const sec = useElapsed(since);

  useEffect(() => () => abort.current?.abort(), []);
  useEffect(() => {
    try { sessionStorage.setItem(storeKey(), JSON.stringify({ messages: chat.messages.slice(-80), state: { ...chat.state, candidates: [] } })); } catch { /* storage full or off */ }
  }, [chat.messages, chat.state]);
  const lastLen = chat.messages.length ? (chat.messages[chat.messages.length - 1].content?.length ?? 0) : 0;
  useEffect(() => { const el = feed.current; if (el) el.scrollTop = el.scrollHeight; }, [chat.messages.length, lastLen, chat.running, chat.state.candidates.length]);

  const put = (f: (c: AgChat) => AgChat) => setChat((c) => { const n = f(c); ref.current = n; return n; });

  async function go(messages: AgMessage[]) {
    const ac = new AbortController();
    abort.current = ac;
    put((c) => ({ ...c, messages, running: true, error: '', needsSetup: false }));
    setSince(Date.now());
    try {
      await runAgent({ threadId: thread.current, messages, state: ref.current.state, signal: ac.signal, onEvent: (e) => put((c) => applyEvent(c, e)) });
    } catch (e) {
      if (!ac.signal.aborted) put((c) => ({ ...c, error: errText(e) }));
    } finally {
      put((c) => ({ ...c, running: false }));
      setSince(null);
    }
  }
  const send = (text: string) => { const t = text.trim(); if (!t || ref.current.running || !canEdit) return; setInput(''); void go([...ref.current.messages, { id: newId(), role: 'user', content: t }]); };
  const answer = (callId: string, result: unknown) => { if (ref.current.running) return; void go([...ref.current.messages, { id: newId(), role: 'tool', toolCallId: callId, content: JSON.stringify(result) }]); };
  const fresh = () => { abort.current?.abort(); thread.current = newId(); try { sessionStorage.removeItem(storeKey()); } catch { /* ignore */ } put(() => emptyChat()); setInput(''); };

  const results = useMemo(() => { const m = new Map<string, any>(); for (const x of chat.messages) if (x.role === 'tool' && x.toolCallId) m.set(x.toolCallId, parse(x.content)); return m; }, [chat.messages]);
  const lastTool = chat.messages.filter((m) => m.role === 'assistant').flatMap((m) => m.toolCalls ?? []).slice(-1)[0];
  const working = chat.running && lastTool && !results.has(lastTool.id) ? lastTool.function.name : '';
  const state = chat.state;
  const lastBot = [...chat.messages].reverse().find((m) => m.role !== 'tool');
  const streaming = chat.running && lastBot?.role === 'assistant' && !!lastBot.content && !(lastBot.toolCalls?.length);

  const open = (p: AgPostCard) => {
    onOpen({ ...(p as unknown as Post), prompt: '', imagePrompt: '', bgUpload: false, accent: '', dark: '', ink: '', btnLink: '', overlay: 48, pos: 'center', plain: false, fit: '', zoom: 100, px: 0, py: 0, campaignId: null, planTheme: '', planDay: 0, postedAt: null, expiresAt: null, error: '', tries: 0, auto: false, waId: false, createdAt: '', link: '', cta: '', badge: '', mode: 'ai' } as Post);
  };

  return (
    <div className="ag-page">
      <section className="card ag-main" aria-label="AI Agent">
        <div className="ag-head">
          <div><h2 style={{ margin: 0 }}>✦ AI Agent</h2><small className="muted">Ask for a video, pictures, a card or a plan. It asks what it needs and makes nothing until you approve.</small></div>
          <button type="button" className="ghost" onClick={fresh} disabled={chat.running || !chat.messages.length}>New chat</button>
        </div>
        <div className="ag-strip muted">
          <span>Credits left this month: <b>{state.creditsLeft ?? data.capabilities.creativity.creditsLeft}</b></span>
          <span>Logo: <b>{state.hasLogo === undefined ? '…' : state.hasLogo ? 'ready' : 'not uploaded'}</b></span>
          {presetWhen && <span>Planned day: <b>{presetWhen.slice(0, 10)}</b></span>}
        </div>

        <div className="ag-feed" role="log" aria-live="polite" ref={feed}>
          {chat.messages.length === 0 && (
            <div className="ag-hello">
              <p><b>Hi! I am your Status agent.</b> I read your business data, ask you what I need (how long the video, your logo, how the post should look), show you a plan, and only then make it. Nothing is posted without you.</p>
              {!canEdit && <p className="muted">You have read-only access: only an operator, admin or owner can use the agent.</p>}
              <div className="ag-chips">{STARTERS.map(([l, t]) => <button key={l} type="button" className="chipb" disabled={!canEdit} onClick={() => send(presetWhen && /video|pictures|card/.test(t) ? `${t} It is for ${presetWhen.slice(0, 10)}.` : t)}>{l}</button>)}</div>
            </div>
          )}

          {chat.messages.map((m, i) => {
            if (m.role === 'tool') return null;
            if (m.role === 'user') return <div key={m.id} className="ag-msg me">{m.content}</div>;
            const isLast = i === chat.messages.length - 1;
            return (
              <div key={m.id} className="ag-turn">
                {m.content && <div className="ag-msg bot">{m.content}{streaming && isLast && <span className="ag-caret" aria-hidden="true" />}</div>}
                {(m.toolCalls ?? []).map((tc) => (
                  <ToolView key={tc.id} name={tc.function.name} args={parse(tc.function.arguments)} result={results.get(tc.id)} live={!chat.running} candidates={state.candidates} hasLogo={!!state.hasLogo}
                    numbers={data.capabilities.numbers} dryRun={data.capabilities.dryRun} answer={(r) => answer(tc.id, r)} notify={notify} />
                ))}
              </div>
            );
          })}

          {chat.running && !streaming && (
            <div className="ag-msg bot ag-think" role="status">
              <span className="ag-dots" aria-hidden="true"><i /><i /><i /></span>
              {working === 'generate_video' ? `Making your video… ${sec}s (usually 1-4 minutes: you can stay on this page)` : working === 'generate_pictures' ? `Making your pictures… ${sec}s` : working ? `Working… ${sec}s` : `Thinking… ${sec}s`}
            </div>
          )}
          {chat.error && <div className="err" role="alert">{chat.error} <button className="link" onClick={() => { const last = ref.current.messages; if (last.length) void go(last); }}>Try again</button></div>}
          {chat.needsSetup && <div className="st-note amber">Your business data is missing. <button className="link" onClick={() => { location.hash = 'outreach/setup'; }}>Open Outreach &gt; Setup</button></div>}
        </div>

        <form className="ag-input" onSubmit={(e) => { e.preventDefault(); send(input); }}>
          <input value={input} onChange={(e) => setInput(e.target.value)} disabled={chat.running || !canEdit} maxLength={2000} placeholder="Write to the agent…  (for example: a video for our new offer)" aria-label="Message to the agent" />
          <button className="primary" type="submit" disabled={chat.running || !input.trim() || !canEdit}>Send</button>
        </form>
      </section>

      <aside className="card ag-side" aria-label="Made in this chat">
        <h3 style={{ margin: 0 }}>Made in this chat</h3>
        {state.posts.length === 0 && <p className="muted" style={{ margin: 0 }}>Nothing yet. Drafts the agent makes appear here; press <b>Open</b> to edit, schedule or post them.</p>}
        <div className="ag-posts">
          {state.posts.map((p) => (
            <div key={p.id} className="ag-post">
              <div className="ag-thumb">{p.hasImage ? (p.kind === 'video' ? <video src={imageUrl(p.id, p.state + p.headline)} muted playsInline preload="metadata" /> : <img src={imageUrl(p.id, p.state + p.headline)} alt="" />) : <span className="muted">text</span>}</div>
              <div className="ag-post-t"><b>{p.headline || 'Status post'}</b><small className="muted">{p.kind === 'video' ? 'Video' : 'Picture / card'} · {p.state}{p.scheduledAt ? ` · ${new Date(p.scheduledAt).toLocaleString()}` : ''}</small></div>
              <button type="button" onClick={() => open(p)}>Open</button>
            </div>
          ))}
        </div>
        {state.campaigns.length > 0 && (
          <div className="stack"><b>Campaigns planned</b>{state.campaigns.map((c) => <small key={c.id} className="muted">{c.name} · {c.state} (review it in the Planner tab)</small>)}</div>
        )}
      </aside>
    </div>
  );
}

// ---------------------------------------------------------------- one tool call of the agent
function ToolView({ name, args, result, live, candidates, hasLogo, numbers, dryRun, answer, notify }: { name: string; args: any; result: any; live: boolean; candidates: AgCandidate[]; hasLogo: boolean; numbers: Array<{ id: string; label: string; phone: string; status: string }>; dryRun: boolean; answer: (r: unknown) => void; notify: Notify }) {
  const done = result !== undefined;
  if (name === 'ask_user') return done ? <div className="ag-note"><span className="muted">{args.question}</span><b>{String(result.answer ?? '')}</b></div> : live ? <AskCard args={args} hasLogo={hasLogo} onAnswer={(a) => answer({ answer: a })} notify={notify} /> : null;
  if (name === 'approve') {
    if (done) return <div className={`ag-note${result.approved ? ' ok' : ''}`}><span className="muted">{args.title}</span><b>{result.approved ? 'Approved' : `Changes asked: ${result.feedback || ''}`}</b></div>;
    if (!live) return null;
    return args.kind === 'publish' ? <PublishCard args={args} dryRun={dryRun} onResult={answer} /> : <ApproveCard args={args} hasLogo={hasLogo} onResult={answer} />;
  }
  if (name === 'pick_audience') return done ? <div className="ag-note"><span className="muted">Groups and people</span><b>{result.skipped || !(result.chatIds ?? []).length ? 'Not chosen' : `${result.chatIds.length} chosen`}</b></div> : live ? <AudiencePicker numbers={numbers} message={args.message} destination={args.destination ?? 'both'} onPick={answer} /> : null;
  if (name === 'publish_post') return done ? <PublishResult r={result} /> : null;
  if (name === 'pick_pictures') return done ? <div className="ag-note"><span className="muted">Pictures</span><b>Kept {(result.selected ?? []).length}</b></div> : live ? <PickCard message={args.message} items={candidates} onPick={(ids) => answer({ selected: ids })} /> : null;
  if (!done) return null;
  if (result.ok === false) return <div className="ag-note bad"><b>{LABEL[name] ?? name}</b><span>{result.error}</span></div>;
  if (name === 'list_planner') return null;
  return <div className="ag-note ok"><b>{LABEL[name] ?? name}</b><span className="muted">{summary(name, result)}</span></div>;
}

const LABEL: Record<string, string> = { save_card_draft: 'Card draft saved', generate_pictures: 'Pictures made', find_web_pictures: 'Web pictures found', save_picture_drafts: 'Drafts saved', generate_video: 'Video made',
  create_status_campaign: 'Campaign planned' };
function summary(name: string, r: any): string {
  if (name === 'generate_video') return `${r.scenes} scenes, ${r.seconds} s, ${r.voice && r.voice !== 'none' ? 'with a voice-over' : 'no voice'}, ${r.brand === 'logo' ? 'your logo' : r.brand === 'name' ? 'your company name' : 'no branding'}, closing card added`;
  if (name === 'generate_pictures') return `${(r.candidates ?? []).length} picture(s)${r.note ? ` · ${r.note}` : ''}`;
  if (name === 'find_web_pictures') return `${(r.candidates ?? []).length} free-to-use picture(s)${r.note ? ` · ${r.note}` : ''}`;
  if (name === 'create_status_campaign') return `${r.campaign?.posts ?? ''} posts: review it in the Planner tab`;
  return r.post?.headline ?? '';
}

const MAX_LOGO = 256 * 1024;

function AskCard({ args, hasLogo, onAnswer, notify }: { args: any; hasLogo: boolean; onAnswer: (a: string) => void; notify: Notify }) {
  const [text, setText] = useState('');
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState('');
  const file = useRef<HTMLInputElement>(null);
  const opts: string[] = args.options ?? [];
  const typed = args.input === 'text' || args.input === 'number';
  const logoAsk = args.kind === 'logo' && !hasLogo;           // the workspace has no logo yet: the owner can add it right here

  async function upload(f: File | undefined) {
    if (!f) return;
    setErr('');
    if (!/^image\/(png|jpeg|webp|svg\+xml)$/.test(f.type)) { setErr('The logo must be a PNG, JPEG, WebP or SVG picture.'); return; }
    if (f.size > MAX_LOGO) { setErr(`The logo is ${Math.round(f.size / 1024)} KB: the limit is 256 KB. Use a smaller file.`); return; }
    setBusy(true);
    try {
      const dataUrl: string = await new Promise((res, rej) => { const r = new FileReader(); r.onload = () => res(String(r.result)); r.onerror = () => rej(new Error('The file could not be read')); r.readAsDataURL(f); });
      await api('/api/branding/logo', 'PUT', { dataUrl });
      notify('Logo saved to your branding', 'ok');
      onAnswer('Logo uploaded: use it');
    } catch (e) { setErr(errText(e)); }
    setBusy(false);
  }

  return (
    <div className="ag-card">
      <b>{args.question}</b>
      {opts.length > 0 && <div className="ag-chips">{opts.map((o) => <button key={o} type="button" className="chipb" disabled={busy || (logoAsk && /^upload/i.test(o))} onClick={() => onAnswer(o)}>{o}</button>)}</div>}
      {logoAsk && (
        <div className="row">
          <input ref={file} type="file" accept="image/png,image/jpeg,image/webp,image/svg+xml" hidden onChange={(e) => { void upload(e.target.files?.[0]); e.target.value = ''; }} />
          <button type="button" className="primary" disabled={busy} onClick={() => file.current?.click()}>{busy ? 'Uploading…' : 'Upload my logo here'}</button>
          <small className="muted">PNG, JPEG, WebP or SVG, up to 256 KB. A logo with a transparent background looks best. You can change it later in Settings &gt; Branding.</small>
        </div>
      )}
      {err && <div className="err">{err}</div>}
      {typed && (
        <form className="row" onSubmit={(e) => { e.preventDefault(); if (text.trim()) onAnswer(text.trim()); }}>
          <input value={text} onChange={(e) => setText(e.target.value)} type={args.input === 'number' ? 'number' : 'text'} maxLength={300} placeholder={opts.length ? 'Or type your own answer' : 'Type your answer'} style={{ flex: '1 1 220px' }} aria-label="Your answer" />
          <button type="submit" disabled={!text.trim()}>Send</button>
        </form>
      )}
    </div>
  );
}

// ---------------------------------------------------------------- plan cards (the owner edits, then approves)
function ApproveCard({ args, hasLogo, onResult }: { args: any; hasLogo: boolean; onResult: (r: unknown) => void }) {
  const [feedback, setFeedback] = useState('');
  const [asking, setAsking] = useState(false);
  const [payload, setPayload] = useState<any>(() => JSON.parse(JSON.stringify(args.payload ?? {})));
  const [picked, setPicked] = useState<boolean[]>(() => (args.payload?.images ?? []).map(() => true));
  const kind: string = args.kind;
  const lim = args.limits ?? {};
  const logoReady: boolean = args.hasLogo ?? hasLogo;
  const imgs: Array<{ title: string; prompt: string }> = payload.images ?? [];
  const chosen = imgs.filter((_, i) => picked[i]);
  const scenes: Array<{ title: string; prompt: string; seconds: number; say?: string }> = payload.scenes ?? [];
  const total = scenes.reduce((a, s) => a + Number(s.seconds || 0), 0);
  const costs: Record<string, number> = lim.costs ?? {};
  const voiceOn: boolean = !!payload.voice && payload.voice !== 'none';
  const chars = voiceOn ? scenes.reduce((a, s: any) => a + String(s.say ?? '').length, 0) + String(payload.outro?.say ?? '').length : 0;
  const voiceCredits = Math.ceil((chars * (lim.voiceRate ?? 0)) / 1000);
  const credits = kind === 'pictures' ? chosen.length * (lim.imageCredits ?? 90) : scenes.reduce((a, s) => a + (costs[String(s.seconds)] ?? Math.round(140 * Number(s.seconds || 0))), 0) + voiceCredits;
  const over = (kind === 'pictures' && chosen.length > (lim.maxImages ?? 3)) || (kind === 'video' && total > (lim.maxTotal ?? 24)) || credits > (lim.creditsLeft ?? 1e9);

  const approve = () => {
    if (kind === 'pictures') onResult({ approved: true, payload: { ...payload, images: chosen } });
    else onResult({ approved: true, payload });
  };
  const setScene = (i: number, patch: Partial<{ title: string; prompt: string; seconds: number; say: string }>) => setPayload((p: any) => ({ ...p, scenes: p.scenes.map((s: any, j: number) => (j === i ? { ...s, ...patch } : s)) }));

  return (
    <div className="ag-card ag-plan">
      <div className="row between"><b>{args.title}</b><span className="badge">{kind === 'video' ? 'Video plan' : 'Pictures plan'}</span></div>
      {args.summary && <p className="muted" style={{ margin: 0 }}>{args.summary}</p>}
      {payload.idea?.headline && <div className="stu-idea"><b>{payload.idea.headline}</b>{payload.idea.sub && <span>{payload.idea.sub}</span>}{payload.idea.caption && <small className="muted">{payload.idea.caption}</small>}</div>}

      {kind === 'pictures' && (
        <>
          {imgs.map((x, i) => (
            <div key={i} className={`stu-prompt${picked[i] ? ' on' : ''}`}>
              <label className="stu-pick"><input type="checkbox" checked={!!picked[i]} onChange={() => setPicked((c) => c.map((v, j) => (j === i ? !v : v)))} /><b>{x.title}</b></label>
              <textarea rows={2} value={x.prompt} maxLength={600} aria-label={`Prompt of ${x.title}`} onChange={(e) => setPayload((p: any) => ({ ...p, images: p.images.map((y: any, j: number) => (j === i ? { ...y, prompt: e.target.value } : y)) }))} />
            </div>
          ))}
          <label className="stu-pick"><input type="checkbox" checked={payload.branded !== false} onChange={(e) => setPayload((p: any) => ({ ...p, branded: e.target.checked }))} />
            <span><b>Branded post</b> <small className="muted">headline, brand colours{logoReady ? ' and your logo' : ' (no logo uploaded)'} on the picture. Untick for the picture alone.</small></span></label>
        </>
      )}

      {kind === 'video' && (
        <>
          {scenes.map((s, i) => (
            <div key={i} className="stu-prompt on">
              <div className="row between"><b>Scene {i + 1}: {s.title}</b>
                <label className="ag-sec">seconds <input type="number" min={lim.minSeconds ?? 3} max={lim.maxSeconds ?? 8} value={s.seconds} onChange={(e) => setScene(i, { seconds: Math.max(lim.minSeconds ?? 3, Math.min(lim.maxSeconds ?? 8, Number(e.target.value) || 3)) })} /></label></div>
              <textarea rows={2} value={s.prompt} maxLength={700} aria-label={`Scene ${i + 1}`} onChange={(e) => setScene(i, { prompt: e.target.value })} />
              {voiceOn && (() => {
                const room = Math.max(2, Math.round(Number(s.seconds || 0) * (lim.wordsPerSec ?? 2.2)));
                const words = String(s.say ?? '').trim().split(/\s+/).filter(Boolean).length;
                return (
                  <label>Spoken line <small className={words > room ? 'st-warn' : 'muted'}>({words}/{room} words fit {s.seconds} s)</small>
                    <input value={s.say ?? ''} maxLength={240} dir="auto" onChange={(e) => setScene(i, { say: e.target.value })} aria-label={`Spoken line of scene ${i + 1}`} />
                  </label>
                );
              })()}
            </div>
          ))}
          <details><summary className="muted">Look and feel shared by every scene (English)</summary><textarea rows={3} value={payload.style_anchor ?? ''} maxLength={600} onChange={(e) => setPayload((p: any) => ({ ...p, style_anchor: e.target.value }))} aria-label="Style of the video" /></details>
          <div className="ag-outro">
            <b>Closing card</b>
            <div className="st-cols">
              <label>Title<input value={payload.outro?.headline ?? ''} maxLength={60} onChange={(e) => setPayload((p: any) => ({ ...p, outro: { ...(p.outro ?? {}), headline: e.target.value } }))} /></label>
              <label>Call to action<input value={payload.outro?.cta ?? ''} maxLength={50} onChange={(e) => setPayload((p: any) => ({ ...p, outro: { ...(p.outro ?? {}), cta: e.target.value } }))} /></label>
            </div>
            <label>Contact line<input value={payload.outro?.contact ?? ''} maxLength={90} placeholder="website · WhatsApp number" onChange={(e) => setPayload((p: any) => ({ ...p, outro: { ...(p.outro ?? {}), contact: e.target.value } }))} /></label>
            {voiceOn && <label>Spoken line over the closing card <small className="muted">(at most {lim.outroWords ?? 5} words)</small><input value={payload.outro?.say ?? ''} maxLength={120} dir="auto" onChange={(e) => setPayload((p: any) => ({ ...p, outro: { ...(p.outro ?? {}), say: e.target.value } }))} aria-label="Spoken line of the closing card" /></label>}
          </div>
          <label>Branding
            <select value={payload.brand ?? 'name'} onChange={(e) => setPayload((p: any) => ({ ...p, brand: e.target.value, logo: e.target.value === 'logo' }))} aria-label="Branding of the video">
              {logoReady && <option value="logo">My logo on every scene and the closing card</option>}
              <option value="name">My company name on every scene and the closing card</option>
              <option value="none">No branding</option>
            </select>
            {!logoReady && <small className="muted">No logo is uploaded (Settings &gt; Branding), so the company name is used.</small>}
          </label>
          <div className="ag-note"><b>Voice</b><span className="muted">{args.voiceLabel ? `${args.voiceLabel}${voiceCredits ? ` · about ${voiceCredits} credits` : ''}` : 'No voice (silent video)'}</span></div>
        </>
      )}

      {asking ? (
        <form className="row" onSubmit={(e) => { e.preventDefault(); if (feedback.trim()) onResult({ approved: false, feedback: feedback.trim() }); }}>
          <input autoFocus value={feedback} onChange={(e) => setFeedback(e.target.value)} maxLength={400} placeholder="What should change?" style={{ flex: '1 1 240px' }} aria-label="What should change" />
          <button type="submit" disabled={!feedback.trim()}>Send</button><button type="button" className="ghost" onClick={() => setAsking(false)}>Back</button>
        </form>
      ) : (
        <div className="stu-foot">
          <div>
            <b>{kind === 'pictures' ? `${chosen.length} picture${chosen.length === 1 ? '' : 's'}` : `${scenes.length} scenes · ${total} s + closing card`}</b><small className="muted"> · about {credits} credits · {lim.creditsLeft ?? '?'} left</small>
            {over && <div className="err">That is more than the limit or the credits you have left.</div>}
          </div>
          <div className="row">
            <button type="button" className="ghost" onClick={() => setAsking(true)}>Change something…</button>
            <button type="button" className="primary" disabled={over || (kind === 'pictures' && !chosen.length)} onClick={approve}>
              {kind === 'pictures' ? `Approve: make ${chosen.length}` : 'Approve: make the video'}
            </button>
          </div>
        </div>
      )}
    </div>
  );
}

function PickCard({ message, items, onPick }: { message?: string; items: AgCandidate[]; onPick: (ids: string[]) => void }) {
  const [keep, setKeep] = useState<string[]>(() => items.slice(0, 1).map((c) => c.id));
  if (!items.length) {
    return <div className="ag-card"><b>These pictures are no longer available here (they are kept for 2 hours).</b><div className="row"><button type="button" onClick={() => onPick([])}>OK, I will ask again</button></div></div>;
  }
  return (
    <div className="ag-card">
      <b>{message || 'Tick the pictures to keep'}</b>
      <small className="muted">Each picture is shown as the finished post will look.</small>
      <div className="stu-grid">
        {items.map((c) => {
          const on = keep.includes(c.id);
          return (
            <label key={c.id} className={`stu-cand${on ? ' on' : ''}`}>
              <input type="checkbox" checked={on} onChange={() => setKeep((k) => (on ? k.filter((x) => x !== c.id) : [...k, c.id]))} />
              <img src={c.thumb} alt={c.title} /><span>{c.title}</span>
              {(c.license || c.credit) && <small className="muted">{c.credit || c.license}</small>}
              {safeUrl(c.page) && <a href={safeUrl(c.page)} target="_blank" rel="noopener noreferrer" onClick={(e) => e.stopPropagation()}><small>{c.source || 'source'}</small></a>}
            </label>
          );
        })}
      </div>
      <div className="row"><button type="button" className="primary" disabled={!keep.length} onClick={() => onPick(keep)}>{keep.length > 1 ? `Keep these ${keep.length}` : 'Keep this picture'}</button>
        <button type="button" className="ghost" onClick={() => onPick([])}>None of these</button></div>
    </div>
  );
}
