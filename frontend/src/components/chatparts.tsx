import { useCallback, useEffect, useRef, useState } from 'react';
import { api, apiForm, apiUrl } from '../api';
import { fmtBytes } from './media';

export type Msg = {
  id: string; waId: string; direction: 'in' | 'out'; body: string; mediaKind: string | null; mime: string; fileName: string; size: number | null;
  author: string; authorName: string; authorPhone: string; at: string; source: string; quoted: { id: string; body: string } | null;
};

const MEDIA_WORD: Record<string, string> = { image: 'photo', video: 'video', document: 'document', voice: 'voice message', sticker: 'sticker', media: 'file' };
export const when = (iso: string) => new Date(iso).toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' });
const q = encodeURIComponent;
export const mediaUrl = (inst: string, messageId: string) => apiUrl(`/api/chats/media?instance_id=${q(inst)}&message_id=${q(messageId)}`);
export const avatarUrl = (inst: string, chatId: string) => apiUrl(`/api/chats/avatar?instance_id=${q(inst)}&chat_id=${q(chatId)}`);

const hue = (s: string) => { let h = 0; for (const c of s) h = (h * 31 + c.charCodeAt(0)) % 360; return h; };
const initials = (name: string) => {
  const w = name.replace(/[^\p{L}\p{N} ]/gu, '').trim().split(/\s+/).filter(Boolean);
  return ((w[0]?.[0] || '') + (w[1]?.[0] || '')).toUpperCase() || '#';
};
/** Who wrote a group message: the name if we know it, plus the number (or "Member" when WhatsApp gave neither). */
export const senderLabel = (m: Msg) => m.authorName || (m.authorPhone ? `+${m.authorPhone}` : m.author ? `+${m.author.split('@')[0]}` : 'Member');

// ---------------------------------------------------------------- icons
const Svg = ({ d, size = 20 }: { d: string; size?: number }) => <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d={d} /></svg>;
const IconClip = () => <Svg d="M21 11.5l-8.6 8.6a5.5 5.5 0 0 1-7.8-7.8l8.6-8.6a3.7 3.7 0 0 1 5.2 5.2l-8.6 8.6a1.8 1.8 0 0 1-2.6-2.6l7.9-7.9" />;
const IconMic = () => <Svg d="M12 14a3 3 0 0 0 3-3V6a3 3 0 0 0-6 0v5a3 3 0 0 0 3 3zM19 11a7 7 0 0 1-14 0M12 18v3" />;
const IconSend = () => <Svg d="M22 2L11 13M22 2l-7 20-4-9-9-4 20-7z" />;
const IconFile = () => <Svg d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8zM14 3v5h5" size={26} />;

// ---------------------------------------------------------------- profile picture (initials until it loads / when there is none)
export function Avatar({ inst, chatId, name, size = 40, show = false }: { inst: string; chatId: string; name: string; size?: number; show?: boolean }) {
  const [ok, setOk] = useState(true);
  const [tries, setTries] = useState(0);
  useEffect(() => { setOk(true); setTries(0); }, [inst, chatId]);
  // WhatsApp sometimes says "busy" (the server answers 503): try again in 2 minutes, at most 3 times. A chat with no picture is answered from cache, so this costs nothing.
  useEffect(() => {
    if (ok || tries >= 3) return;
    const t = window.setTimeout(() => { setTries((x) => x + 1); setOk(true); }, 120000);
    return () => window.clearTimeout(t);
  }, [ok, tries]);
  return (
    <span className="av" style={{ width: size, height: size, fontSize: Math.round(size * 0.38), background: `hsl(${hue(chatId)} 42% 40%)` }} aria-hidden="true">
      <span>{initials(name)}</span>
      {show && ok && <img src={avatarUrl(inst, chatId)} alt="" loading="lazy" onError={() => setOk(false)} />}
    </span>
  );
}

// ---------------------------------------------------------------- one message
function Media({ m, inst }: { m: Msg; inst: string }) {
  const [bad, setBad] = useState(false);
  const k = m.mediaKind;
  if (!k) return null;
  const url = mediaUrl(inst, m.id);
  const word = MEDIA_WORD[k] || 'file';
  if (bad) return <div className="muted media-missing">[{word}] is not available here{m.direction === 'in' ? ' (it may be too old or too big). Open WhatsApp on your phone to see it.' : '.'}</div>;
  if (k === 'image' || k === 'sticker') return <a href={url} target="_blank" rel="noreferrer"><img className={`media-img${k === 'sticker' ? ' sticker' : ''}`} src={url} alt={word} loading="lazy" onError={() => setBad(true)} /></a>;
  if (k === 'voice') return <audio className="media-audio" controls preload="none" src={url} onError={() => setBad(true)} />;
  if (k === 'video') return <video className="media-video" controls preload="none" playsInline src={url} onError={() => setBad(true)} />;
  return (
    <a className="file-card" href={url} download={m.fileName || undefined}>
      <IconFile /><span className="file-meta"><b>{m.fileName || 'File'}</b><small>{m.size ? fmtBytes(m.size) : word}{m.mime ? ` · ${m.mime.split('/').pop()}` : ''} · tap to download</small></span>
    </a>
  );
}

export function Bubble({ m, inst, group, onReply }: { m: Msg; inst: string; group: boolean; onReply?: (m: Msg) => void }) {
  const who = senderLabel(m);
  return (
    <div className={`bubble ${m.direction}`}>
      {group && m.direction === 'in' && <span className="who" style={{ color: `hsl(${hue(m.author || who)} 55% 42%)` }}>{who}{m.authorName && m.authorPhone ? <small> +{m.authorPhone}</small> : null}</span>}
      {m.quoted && <div className="quote">{m.quoted.body || 'Message'}</div>}
      <Media m={m} inst={inst} />
      {m.body ? <div>{m.body}</div> : !m.mediaKind ? <div className="muted">(empty message)</div> : null}
      <small className="bubble-foot">{m.source === 'groupsend' ? 'group send · ' : m.source === 'manual' ? 'from here · ' : ''}{when(m.at)}{onReply && m.waId && <button className="link reply-btn" onClick={() => onReply(m)} aria-label="Reply to this message">Reply</button>}</small>
    </div>
  );
}

// ---------------------------------------------------------------- the box under a chat: text, file, voice note, reply
const MAX_FILE = 15 * 1024 * 1024;
const MAX_REC_SECS = 300;
const ACCEPT = 'image/jpeg,image/png,image/webp,video/mp4,audio/*,.pdf,.doc,.docx,.xls,.xlsx,.ppt,.pptx,.txt,.csv';
const pickMime = () => ['audio/ogg;codecs=opus', 'audio/webm;codecs=opus', 'audio/webm', 'audio/mp4'].find((t) => (window as any).MediaRecorder?.isTypeSupported?.(t)) || '';
const mmss = (s: number) => `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;

export function Composer({ inst, chatId, disabledReason, replyTo, onCancelReply, onSent }: {
  inst: string; chatId: string; disabledReason: string; replyTo: Msg | null; onCancelReply: () => void; onSent: (m: Msg) => void;
}) {
  const [text, setText] = useState('');
  const [file, setFile] = useState<File | null>(null);
  const [preview, setPreview] = useState('');
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState('');
  const [recording, setRecording] = useState(false);
  const [secs, setSecs] = useState(0);
  const rec = useRef<MediaRecorder | null>(null);
  const chunks = useRef<Blob[]>([]);
  const tick = useRef<number | undefined>(undefined);
  const fileInput = useRef<HTMLInputElement>(null);
  const area = useRef<HTMLTextAreaElement>(null);

  const dropRecorder = useCallback(() => {
    window.clearInterval(tick.current);
    const r = rec.current;
    rec.current = null;
    if (r) { r.onstop = null; try { if (r.state !== 'inactive') r.stop(); } catch { /* already stopped */ } r.stream.getTracks().forEach((t) => t.stop()); }
    setRecording(false);
  }, []);
  // a different chat (or leaving the page) discards a half-written message and an unfinished recording
  useEffect(() => { setText(''); setFile(null); setErr(''); dropRecorder(); }, [chatId, inst, dropRecorder]);
  useEffect(() => dropRecorder, [dropRecorder]);
  useEffect(() => {
    if (!file || !file.type.startsWith('image/')) { setPreview(''); return; }
    const u = URL.createObjectURL(file);
    setPreview(u);
    return () => URL.revokeObjectURL(u);
  }, [file]);
  useEffect(() => { const a = area.current; if (a) { a.style.height = 'auto'; a.style.height = `${Math.min(a.scrollHeight, 140)}px`; } }, [text]);

  const pick = (f: File | undefined) => {
    setErr('');
    if (!f) return;
    if (f.size > MAX_FILE) { setErr(`This file is ${fmtBytes(f.size)}. WhatsApp files can be at most ${fmtBytes(MAX_FILE)} here.`); return; }
    setFile(f);
  };

  const send = async () => {
    const t = text.trim();
    if (busy || (!file && !t)) return;
    setBusy(true); setErr('');
    try {
      let m: Msg;
      if (file) {
        const f = new FormData();
        f.append('instance_id', inst); f.append('chat_id', chatId); f.append('caption', t); f.append('quoted_id', replyTo?.waId || ''); f.append('file', file);
        m = await apiForm<Msg>('/api/chats/send-file', f);
      } else {
        m = await api<Msg>('/api/chats/send', 'POST', { instanceId: inst, chatId, text: t, quotedId: replyTo?.waId || '' });
      }
      setText(''); setFile(null); if (fileInput.current) fileInput.current.value = '';
      onCancelReply(); onSent(m);
    } catch (e: any) { setErr(e.message); }
    setBusy(false);
  };

  const startRec = async () => {
    setErr('');
    if (!navigator.mediaDevices?.getUserMedia || !(window as any).MediaRecorder) { setErr('This browser cannot record audio. Use a recent Chrome, Edge, Firefox or Safari.'); return; }
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      const mime = pickMime();
      const r = new MediaRecorder(stream, mime ? { mimeType: mime } : undefined);
      chunks.current = [];
      r.ondataavailable = (e) => { if (e.data.size) chunks.current.push(e.data); };
      r.start();
      rec.current = r; setSecs(0); setRecording(true);
      tick.current = window.setInterval(() => setSecs((s) => s + 1), 1000);
    } catch { setErr('The microphone is blocked. Allow the microphone for this site in your browser, then try again.'); }
  };

  const finishRec = async (sendIt: boolean) => {
    const r = rec.current;
    if (!r) return;
    window.clearInterval(tick.current);
    await new Promise<void>((done) => { r.onstop = () => done(); try { r.stop(); } catch { done(); } });
    r.stream.getTracks().forEach((t) => t.stop());
    rec.current = null; setRecording(false);
    if (!sendIt) return;
    const type = r.mimeType || 'audio/webm';
    const blob = new Blob(chunks.current, { type });
    if (blob.size < 1500) { setErr('That recording was too short.'); return; }
    setBusy(true);
    try {
      const f = new FormData();
      f.append('instance_id', inst); f.append('chat_id', chatId); f.append('quoted_id', replyTo?.waId || '');
      f.append('file', blob, `voice.${type.includes('ogg') ? 'ogg' : type.includes('mp4') ? 'm4a' : 'webm'}`);
      const m = await apiForm<Msg>('/api/chats/send-voice', f);
      onCancelReply(); onSent(m);
    } catch (e: any) { setErr(e.message); }
    setBusy(false);
  };
  useEffect(() => { if (recording && secs >= MAX_REC_SECS) void finishRec(true); }, [secs, recording]); // eslint-disable-line react-hooks/exhaustive-deps

  if (disabledReason) return <div className="composer-note muted">{disabledReason}</div>;
  const canSend = !!file || !!text.trim();
  return (
    <div className="composer-wrap">
      {replyTo && <div className="reply-bar"><div><b>Replying to</b> <span className="muted">{(replyTo.body || `[${MEDIA_WORD[replyTo.mediaKind || ''] || 'message'}]`).slice(0, 120)}</span></div><button className="ghost" onClick={onCancelReply} aria-label="Cancel reply">×</button></div>}
      {err && <div className="err" style={{ margin: '0 0 8px' }}>{err}</div>}
      {file && (
        <div className="file-chip">
          {preview ? <img src={preview} alt="" /> : <IconFile />}
          <span className="file-meta"><b>{file.name}</b><small>{fmtBytes(file.size)} · add a caption below if you like</small></span>
          <button className="ghost" onClick={() => { setFile(null); if (fileInput.current) fileInput.current.value = ''; }} aria-label="Remove the file">×</button>
        </div>
      )}
      {recording ? (
        <div className="rec-row"><span className="rec-dot" /><b>Recording {mmss(secs)}</b><span className="muted">max {mmss(MAX_REC_SECS)}</span><span style={{ flex: 1 }} /><button className="ghost" onClick={() => finishRec(false)}>Cancel</button><button className="primary" onClick={() => finishRec(true)} disabled={busy}>Send voice note</button></div>
      ) : (
        <div className="composer-row">
          <input ref={fileInput} type="file" accept={ACCEPT} hidden onChange={(e) => pick(e.target.files?.[0])} />
          <button className="ghost icon-btn" onClick={() => fileInput.current?.click()} disabled={busy} title="Attach a picture, video, audio or document" aria-label="Attach a file"><IconClip /></button>
          <textarea ref={area} rows={1} value={text} maxLength={file ? 1024 : 4096} placeholder={file ? 'Add a caption (optional)' : 'Type a message'} aria-label="Message" disabled={busy}
            onChange={(e) => setText(e.target.value)}
            onKeyDown={(e) => { if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing && window.matchMedia('(pointer: fine)').matches) { e.preventDefault(); void send(); } }} />
          {canSend
            ? <button className="primary icon-btn" onClick={send} disabled={busy} title="Send" aria-label="Send">{busy ? '…' : <IconSend />}</button>
            : <button className="ghost icon-btn" onClick={startRec} disabled={busy} title="Record a voice note" aria-label="Record a voice note"><IconMic /></button>}
        </div>
      )}
    </div>
  );
}
