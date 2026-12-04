import { useEffect, useRef, useState } from 'react';
import { api } from '../../api';
import { effectiveFit, Idea, IDEA_WORDS, imageUrl, linkMode, Notify, PALETTES, Post, PRESETS, Seed, SHARP_W, shrinkPhoto, STORY_H, STORY_W, StatusData, storySize, errText, useElapsed, WRITE_ONE_WORDS } from './shared';

type Style = 'card' | 'ai' | 'own';
type Form = {
  headline: string; sub: string; badge: string; cta: string; caption: string; link: string; template: string; style: Style;
  linkMode: 'none' | 'wa' | 'url'; linkUrl: string; overlay: number; pos: string; plain: boolean; custom: boolean; accent: string; dark: string; ink: string;
  fit: '' | 'contain' | 'cover'; zoom: number; px: number; py: number;     // how the picture sits in the story
};
const DEF = { accent: '#004ecb', dark: '#0b1b3a', ink: '#ffffff' };

/** An ISO time as the "YYYY-MM-DDTHH:mm" a datetime-local input wants (the computer's clock). */
function localInput(iso: string | null | undefined): string {
  if (!iso) return '';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '';
  const z = (n: number) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${z(d.getMonth() + 1)}-${z(d.getDate())}T${z(d.getHours())}:${z(d.getMinutes())}`;
}

/** edit: the post is being edited (an AI picture it carries is then shown as such; a repost starts from a card because it does not carry the picture). */
function formFrom(p: Post | null, edit = false): Form {
  const custom = !!(p && (p.accent || p.dark || p.ink));
  return {
    headline: p?.headline ?? '', sub: p?.sub ?? '', badge: p?.badge ?? '', cta: p?.cta ?? '', caption: p?.caption ?? '', link: p?.link ?? '', template: p?.template || 'gradient',
    style: p?.bgUpload ? 'own' : p?.hasBg && edit ? 'ai' : 'card', linkMode: linkMode(p?.btnLink ?? ''), linkUrl: p && linkMode(p.btnLink) === 'url' ? p.btnLink : '',
    overlay: p?.overlay ?? 48, pos: p?.pos || 'center', plain: p?.plain ?? false, custom, accent: p?.accent || DEF.accent, dark: p?.dark || DEF.dark, ink: p?.ink || DEF.ink,
    fit: p?.fit ?? '', zoom: p?.zoom ?? 100, px: p?.px ?? 0, py: p?.py ?? 0,
  };
}

/** Create tab: make ONE Status yourself, in five short steps (words, picture, button and contact, look, when) next to a live 9:16 preview. The AI Agent has its own tab; the only AI help here is
 *  "suggest words". Remounted (key) whenever a post is loaded into it. */
export function Composer({ data, canEdit, seed, notify, onDone, onOpen, presetWhen }: { data: StatusData; canEdit: boolean; seed: Seed; notify: Notify; onDone: () => void; onOpen: (p: Post) => void; presetWhen?: string }) {
  const cap = data.capabilities;
  const post = seed?.post ?? null;
  const editId = seed && !seed.repost ? seed.post.id : null;
  const replaceId = seed?.repost ? seed.post.id : null;

  const [aiUsed, setAiUsed] = useState(false);               // an AI suggestion was applied to the words
  const [f, setF] = useState<Form>(() => formFrom(post, !!editId));
  const [prompt, setPrompt] = useState(post?.prompt ?? '');
  const [imagePrompt, setImagePrompt] = useState(post?.imagePrompt ?? '');
  const [ideas, setIdeas] = useState<Idea[]>([]);
  const [ideasSince, setIdeasSince] = useState<number | null>(null);
  const [bgKey, setBgKey] = useState('');
  const [fileName, setFileName] = useState('');
  const [preview, setPreview] = useState(post?.hasImage ? imageUrl(post.id, String(Date.now())) : '');
  const [previewBusy, setPreviewBusy] = useState(false);
  const [busy, setBusy] = useState('');
  const [when, setWhen] = useState(presetWhen || localInput(editId ? post?.scheduledAt : null));   // a day clicked in the planner calendar arrives here as "YYYY-MM-DDT10:00"; an edited post brings its own time
  const [dims, setDims] = useState<{ w: number; h: number } | null>(null); // size of the picture picked in this session
  const [deleteOld, setDeleteOld] = useState(true);
  const file = useRef<HTMLInputElement>(null);
  const sec = useElapsed(ideasSince);
  const [writeSince, setWriteSince] = useState<number | null>(null);
  const wsec = useElapsed(writeSince);

  const set = <K extends keyof Form>(k: K, v: Form[K]) => setF((x) => ({ ...x, [k]: v }));
  const ownPicture = !!bgKey || !!post?.bgUpload;
  const style: Style = f.style === 'own' && !ownPicture ? 'card' : f.style;
  const showPic = style === 'own' || ownPicture;
  const usePic = ownPicture && style === 'own';
  const body = (x: Form = f) => {
    const st: Style = x.style === 'own' && !ownPicture ? 'card' : x.style;
    return {
      headline: x.headline, sub: x.sub, badge: x.badge, cta: x.cta, caption: x.caption, link: x.link, template: x.template, style: st, kind: 'image',
      mode: prompt.trim() ? 'prompt' : aiUsed || post?.mode === 'ai' ? 'ai' : 'own', prompt, image_prompt: imagePrompt, bg_upload: st === 'own' ? bgKey : '',
      btn_link: x.linkMode === 'wa' ? 'wa' : x.linkMode === 'url' ? x.linkUrl.trim() : '',
      overlay: Number(x.overlay), pos: x.pos, plain: x.plain, accent: x.custom ? x.accent : '', dark: x.custom ? x.dark : '', ink: x.custom ? x.ink : '',
      fit: x.fit, zoom: Number(x.zoom), px: Number(x.px), py: Number(x.py),
    };
  };
  // nothing is compulsory: a picture alone, a caption alone or a headline alone is a valid Status. Only an empty one is refused (the server checks the same).
  const onCard = (x: Form) => !!(x.headline.trim() || x.sub.trim() || x.badge.trim() || x.cta.trim());
  const hasContent = (x: Form = f) => usePic || onCard(x) || !!x.caption.trim() || !!x.link.trim();
  const picOnly = (x: Form) => x.plain || (usePic && !onCard(x) && !x.link.trim());     // a picture with no words of its own is shown as it is
  const textOnly = !usePic && !onCard(f) && !!(f.caption.trim() || f.link.trim());      // only a caption: posted as a WhatsApp text Status
  const EMPTY = 'Add a picture or some text first';

  async function runPreview(x: Form = f) {
    if (!hasContent(x)) { notify(EMPTY, 'bad'); return; }
    if (post?.kind === 'video') { notify('This is an AI video: you can change its words, the video itself is shown on the right.', 'ok'); return; }
    setPreviewBusy(true);
    try { const r = await api<{ png: string }>('/api/status/preview', 'POST', { ...body(x), post_id: editId && !bgKey ? editId : '' }); setPreview(r.png); } catch (e) { notify(errText(e), 'bad'); } finally { setPreviewBusy(false); }
  }

  async function suggest() {
    setIdeasSince(Date.now());
    try { const r = await api<{ ideas: Idea[] }>('/api/status/ideas', 'POST', { prompt: prompt.trim(), count: 3 }); setIdeas(r.ideas); } catch (e) { notify(errText(e), 'bad'); } finally { setIdeasSince(null); }
  }

  /** A fresh AI picture for the post being edited (the old one is kept if a new one cannot be made). */
  async function newPicture() {
    if (!editId) return;
    setWriteSince(Date.now());
    try {
      const r = await api<{ post: Post }>(`/api/status/posts/${editId}`, 'PUT', { ...body(), style: 'ai', new_background: true });
      notify(r.post.error ? r.post.error : 'New AI picture made', r.post.error ? 'bad' : 'ok');
      onOpen(r.post);
    } catch (e) { notify(errText(e), 'bad'); } finally { setWriteSince(null); }
  }

  function applyIdea(i: Idea) {
    const next: Form = { ...f, headline: i.headline, sub: i.sub, badge: i.badge, cta: i.cta, caption: i.caption, template: i.badge ? 'badge' : 'gradient' };
    setF(next); setImagePrompt(i.imagePrompt || ''); setIdeas([]); setPreview(''); setAiUsed(true);
    void runPreview(next);
  }

  function palette(i: number) {
    const [, accent, dark] = PALETTES[i];
    const next = { ...f, accent, dark, ink: '#ffffff', custom: true };
    setF(next);
    if (hasContent(next)) void runPreview(next);
  }

  async function pick(file0: File | undefined) {
    if (!file0) return;
    if (file0.size > 25 * 1024 * 1024) { notify('The picture is too large (max 25 MB)', 'bad'); return; }
    try {
      const { data: url, w, h } = await shrinkPhoto(file0);      // phone photos are several MB: the browser makes a story-sized JPEG first
      const r = await api<{ file: string }>('/api/status/upload', 'POST', { data_url: url });
      setBgKey(r.file); setFileName(file0.name); setDims({ w, h }); setF((x) => ({ ...x, style: 'own', fit: '', zoom: 100, px: 0, py: 0 })); notify('Picture attached: press Preview', 'ok');
    } catch (e) { notify(errText(e), 'bad'); }
  }

  // moving the picture or zooming re-draws the preview by itself, half a second after the last change
  const frameKey = `${f.fit}|${f.zoom}|${f.px}|${f.py}`;
  const firstFrame = useRef(true);
  useEffect(() => {
    if (firstFrame.current) { firstFrame.current = false; return; }
    if (!showPic || !hasContent()) return;
    const t = setTimeout(() => { void runPreview(); }, 500);
    return () => clearTimeout(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [frameKey]);

  async function save(action: 'draft' | 'schedule' | 'post') {
    if (!hasContent()) { notify(EMPTY, 'bad'); return; }
    let iso = '';
    if (action === 'schedule') {
      if (!when) { notify('Choose a date and time to schedule', 'bad'); return; }
      iso = new Date(when).toISOString();
    }
    if (action === 'post' && !confirm(`Post this Status now?\n\nIt becomes visible to your WhatsApp contacts for 24 hours.${cap.dryRun ? '\n\nDry run is ON: nothing will actually be sent.' : ''}`)) return;
    setBusy(action);
    try {
      const b = body();
      let dry = cap.dryRun;
      if (editId && action === 'draft') await api(`/api/status/posts/${editId}`, 'PUT', { ...b, new_background: b.style === 'ai' });
      else if (editId) {
        await api(`/api/status/posts/${editId}`, 'PUT', { ...b, new_background: false });
        if (action === 'post') { const r = await api<{ dryRun?: boolean }>(`/api/status/posts/${editId}/post`, 'POST'); dry = !!r.dryRun || dry; }
        else await api(`/api/status/posts/${editId}/schedule`, 'POST', { scheduled_at: iso });
      } else {
        const r = await api<{ post?: Post; result?: { dryRun?: boolean }; dryRun?: boolean }>('/api/status/posts', 'POST', { ...b, action, scheduled_at: iso || undefined });
        dry = !!(r.result?.dryRun ?? r.dryRun) || dry;
      }
      notify(action === 'post' && dry ? 'Dry run: saved, nothing was sent to WhatsApp' : action === 'post' ? 'Posted to your WhatsApp Status' : action === 'schedule' ? 'Scheduled' : 'Saved', 'ok');
      if (replaceId && action === 'post' && !dry && deleteOld) {
        try { await api(`/api/status/posts/${replaceId}/delete-wa`, 'POST'); notify('Posted the new one and deleted the old Status from WhatsApp', 'ok'); }
        catch (e) { notify(`The new Status is live, but the old one could not be deleted (${errText(e)}). Delete it from the Posts tab or on the phone.`, 'bad'); }
      }
      onDone();
    } catch (e) { notify(errText(e), 'bad'); } finally { setBusy(''); }
  }

  const browserZone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  const ideaLabel = ideasSince === null ? null : `${IDEA_WORDS[Math.floor(sec / 4) % IDEA_WORDS.length]} ${sec}s`;
  const writeLabel = writeSince === null ? null : `${WRITE_ONE_WORDS[Math.floor(wsec / 6) % WRITE_ONE_WORDS.length]} ${wsec}s`;
  const srcBtn = (v: Style, title: string, hint: string, disabled = false) => (
    <button type="button" className={`st-src${f.style === v ? ' on' : ''}`} aria-pressed={f.style === v} disabled={disabled} onClick={() => set('style', v)}><b>{title}</b><small>{hint}</small></button>
  );

  return (
    <>
      {replaceId && (
        <div className="st-note amber">
          <b>You are editing a copy of a Status that is already live.</b> WhatsApp cannot change a posted Status, so the edited version is posted as a NEW one (its viewers start from zero).
          <label className="chk st-gap"><input type="checkbox" checked={deleteOld} onChange={(e) => setDeleteOld(e.target.checked)} />Delete the old live Status when I press <b>Post now</b></label>
          {post?.bgUpload && <small className="muted">The copy does not carry the uploaded background picture: upload it again if you want it.</small>}
        </div>
      )}
      {presetWhen && !editId && <div className="st-note blue">Adding a post for <b>{presetWhen.slice(0, 10)}</b>. Fill it in below, then press <b>Schedule</b>: the time is already filled in, change it if you like.</div>}
      <div className="st-grid">
        <div className="card">
          <h2>{editId ? 'Edit this post' : 'Create a Status'}</h2>
          <p className="muted st-small" style={{ marginTop: 0 }}>Make one Status yourself. Everything is <b>optional</b>: a picture or some text is enough.</p>
          {!canEdit && <p className="muted st-small">You have read-only access: you can look around, but only an operator, admin or owner can create posts.</p>}
          <fieldset className="fs st-fs" disabled={!canEdit}>
            <section className="st-sec">
              <h3><span className="st-n">1</span>Words</h3>
              <details className="st-help" open={ideas.length > 0}>
                <summary>✦ Need words? Let the AI suggest them</summary>
                <div className="stack">
                  <p className="muted st-small">It reads your company data and current offers (Brand kit tab) and never invents a discount. Tell it what the post is about, or leave this empty.</p>
                  <textarea rows={2} value={prompt} onChange={(e) => setPrompt(e.target.value)} maxLength={800} placeholder="e.g. A 30% off offer for our AI chatbot service, valid this week" aria-label="What the post is about" />
                  <div className="st-chips">{PRESETS.map(([n, t]) => <button key={n} type="button" className="chipb" onClick={() => setPrompt(t)}>{n}</button>)}</div>
                  <div><button type="button" disabled={ideasSince !== null || writeSince !== null} onClick={suggest}>{ideaLabel ?? 'Suggest 3 ideas'}</button></div>
                  {ideas.length > 0 && (
                    <div className="stack st-ideas">
                      {ideas.map((x, i) => <button type="button" key={i} className="st-idea" onClick={() => applyIdea(x)}><b>{x.headline}</b><small className="muted">{x.sub || x.caption}</small></button>)}
                    </div>
                  )}
                </div>
              </details>
              <label>Headline<input maxLength={120} placeholder="Short and clear (max ~60 characters)" value={f.headline} onChange={(e) => set('headline', e.target.value)} /></label>
              <label>Second line<input maxLength={160} value={f.sub} onChange={(e) => set('sub', e.target.value)} /></label>
              <label>Offer badge<input maxLength={14} placeholder="30% OFF" value={f.badge} onChange={(e) => set('badge', e.target.value)} /></label>
              <label>Caption under the picture<textarea rows={3} maxLength={900} placeholder="A short description. Max 1024 characters with the link." value={f.caption} onChange={(e) => set('caption', e.target.value)} /></label>
            </section>

            <section className="st-sec">
              <h3><span className="st-n">2</span>Picture</h3>
              <div className="st-srcs">
                {srcBtn('card', 'Designed card', 'Your words on the brand colours. Free.')}
                {srcBtn('own', 'My picture', 'Upload a photo from this device.')}
                {srcBtn('ai', 'AI picture', cap.aiImages ? 'Made by AI. Uses your AI credits.' : 'Not set up on this server yet.', !cap.aiImages)}
              </div>
              <input ref={file} type="file" accept="image/png,image/jpeg,image/webp" hidden onChange={(e) => { void pick(e.target.files?.[0]); e.target.value = ''; }} />
              {(f.style === 'own' || ownPicture) && (
                <div className="row">
                  <button type="button" onClick={() => file.current?.click()}>{ownPicture ? 'Choose another picture' : 'Upload my picture'}</button>
                  <small className="muted">{ownPicture ? `${fileName || 'picture'} attached` : 'PNG, JPEG or WebP (big phone photos are fine). Until you upload one, the designed card is used.'}</small>
                </div>
              )}
              {f.style === 'ai' && !(editId && post?.hasBg && !post.bgUpload) && <small className="muted">The AI makes the picture when you save. {imagePrompt ? <>It will draw: <i>{imagePrompt}</i></> : 'Pick an idea above first so it knows what to draw.'}</small>}
              {editId && post?.hasBg && !post.bgUpload && f.style === 'ai' && post.kind !== 'video' && (
                <div className="row"><button type="button" disabled={writeSince !== null} onClick={newPicture}>{writeLabel ?? '↻ Make a new AI picture'}</button><small className="muted">The picture of this post was made by AI Creativity. Changing words or colours keeps it; this makes another one.</small></div>
              )}
              {showPic && (
                <div className="st-cols">
                  <label><span>Darken the picture: <b>{f.overlay}%</b></span><input type="range" min={0} max={85} value={f.overlay} onChange={(e) => set('overlay', Number(e.target.value))} /></label>
                  <label>Text position<select value={f.pos} onChange={(e) => set('pos', e.target.value)}><option value="top">top</option><option value="center">center</option><option value="bottom">bottom</option></select></label>
                  <label className="chk"><input type="checkbox" checked={f.plain} onChange={(e) => set('plain', e.target.checked)} />Picture only (no text on it)</label>
                </div>
              )}
              {showPic && <Frame f={f} plain={picOnly(f)} set={set} dims={dims} />}
            </section>

            <section className="st-sec">
              <h3><span className="st-n">3</span>Button and contact</h3>
              <label>Button text<input maxLength={40} placeholder="Message us today" value={f.cta} onChange={(e) => set('cta', e.target.value)} /></label>
              <div className="st-cols">
                <label>Button link
                  <select value={f.linkMode} onChange={(e) => set('linkMode', e.target.value as Form['linkMode'])}>
                    <option value="none">No link</option><option value="wa">Chat on WhatsApp</option><option value="url">My own link (website, Instagram, Facebook…)</option>
                  </select>
                </label>
                {f.linkMode === 'url' && <label>Link<input maxLength={300} placeholder="https://instagram.com/yourpage" value={f.linkUrl} onChange={(e) => set('linkUrl', e.target.value)} /></label>}
              </div>
              <small className="muted">A Status picture cannot be tapped, so the link goes into the <b>caption</b> as “👉 button text: link”.</small>
              <label>Contact line<input maxLength={200} placeholder="yourwebsite.com · instagram.com/yourpage" value={f.link} onChange={(e) => set('link', e.target.value)} /><small className="muted">Shown on the picture and in the caption.</small></label>
            </section>

            <section className="st-sec">
              <h3><span className="st-n">4</span>Look</h3>
              <details className="st-help">
                <summary>Design and colours (optional)</summary>
                <div className="stack">
                  <label>Design<select value={f.template} onChange={(e) => set('template', e.target.value)}>{cap.templates.map((t) => <option key={t} value={t}>{t}</option>)}</select></label>
                  <Colours v={f} onChange={(p) => setF((x) => ({ ...x, ...p }))} onPalette={palette} />
                </div>
              </details>
            </section>

            <section className="st-sec">
              <h3><span className="st-n">5</span>Save or send</h3>
              <div className="st-actions">
                <button type="button" disabled={previewBusy} onClick={() => runPreview()}>{previewBusy ? 'Drawing…' : 'Preview'}</button>
                <button type="button" disabled={!!busy} onClick={() => save('draft')}>{editId ? 'Save changes' : 'Save draft'}</button>
                <span className="st-sched">
                  <label className="st-when">Schedule for<input type="datetime-local" value={when} onChange={(e) => setWhen(e.target.value)} />{browserZone !== cap.timezone && <small className="muted">your computer's clock ({browserZone}); the planner shows {cap.timezone}</small>}</label>
                  <button type="button" disabled={!!busy} onClick={() => save('schedule')}>Schedule</button>
                </span>
                <button type="button" className="primary" disabled={!!busy} onClick={() => save('post')}>{busy === 'post' ? 'Posting…' : 'Post now'}</button>
              </div>
              {editId && <small className="muted">Editing post {editId.slice(0, 8)}. <button type="button" className="link" onClick={onDone}>Start a new one</button></small>}
            </section>
          </fieldset>
        </div>
        <div className="card st-prevcard">
          <h2>Preview</h2>
          <div className="st-prev">
            {preview ? (post?.kind === 'video' ? <video src={preview} controls muted loop autoPlay playsInline preload="auto" /> : <img src={preview} alt="Status preview" />) : <div className="muted st-prev-empty">Add a picture or any text (headline, caption…) and press <b>Preview</b>.<br />Your logo and colours (Brand kit tab) are used.</div>}
          </div>
          {textOnly && <p className="st-small muted">Only a caption: it is posted as a <b>WhatsApp text Status</b> (your words on a colour background). The preview is a rough picture of that.</p>}
          {usePic && picOnly(f) && !f.plain && <p className="st-small muted">No words on the picture: it is posted as it is (your caption, if any, goes under it).</p>}
          {dims && ownPicture && dims.w < SHARP_W && (
            <p className="st-warn st-small">This picture is only {dims.w} x {dims.h} px, so it looks soft on a full-screen Status. Use a picture at least {STORY_W} px wide for a sharp result; <b>Whole picture</b> keeps it from being enlarged more than needed.</p>
          )}
        </div>
      </div>
    </>
  );
}

/** Picture size and position: whole picture / fill the screen, zoom in and out, move. The preview on the right is re-drawn after every change. */
function Frame({ f, plain, set, dims }: { f: Form; plain: boolean; set: <K extends keyof Form>(k: K, v: Form[K]) => void; dims: { w: number; h: number } | null }) {
  const fit = effectiveFit(f.fit, plain, dims);
  const zoomBy = (d: number) => set('zoom', Math.min(300, Math.max(30, f.zoom + d)));
  const moved = f.fit !== '' || f.zoom !== 100 || f.px !== 0 || f.py !== 0;
  const sz = dims ? storySize(dims.w, dims.h, fit, f.zoom) : null;
  return (
    <div className="st-frame">
      <b>Picture size and position</b>
      <div className="st-chips">
        <button type="button" className={`chipb${fit === 'contain' ? ' on' : ''}`} onClick={() => set('fit', 'contain')}>Whole picture</button>
        <button type="button" className={`chipb${fit === 'cover' ? ' on' : ''}`} onClick={() => set('fit', 'cover')}>Fill the screen (edges cut)</button>
      </div>
      <label><span>Zoom: <b>{f.zoom}%</b></span>
        <span className="st-zoomrow">
          <button type="button" aria-label="Zoom out" onClick={() => zoomBy(-10)} disabled={f.zoom <= 30}>-</button>
          <input type="range" min={30} max={300} step={5} value={f.zoom} onChange={(e) => set('zoom', Number(e.target.value))} />
          <button type="button" aria-label="Zoom in" onClick={() => zoomBy(10)} disabled={f.zoom >= 300}>+</button>
        </span>
      </label>
      <div className="st-cols">
        <label><span>Move left / right: <b>{f.px}</b></span><input type="range" min={-100} max={100} step={5} value={f.px} onChange={(e) => set('px', Number(e.target.value))} /></label>
        <label><span>Move up / down: <b>{f.py}</b></span><input type="range" min={-100} max={100} step={5} value={f.py} onChange={(e) => set('py', Number(e.target.value))} /></label>
      </div>
      <div className="row"><button type="button" disabled={!moved} onClick={() => { set('fit', ''); set('zoom', 100); set('px', 0); set('py', 0); }}>Reset</button></div>
      <small className="muted">
        The Status is always <b>{STORY_W} x {STORY_H} px</b> (tall, 9:16). A wide picture is shown whole with a soft blurred copy of itself behind it; <b>Fill the screen</b> zooms until it covers everything and cuts what does not fit. Zoom out below 100% to make it smaller, zoom in to crop in on a part.
        {dims && sz && <> Your picture is <b>{dims.w} x {dims.h} px</b>; on the Status it covers about <b>{sz.w} x {sz.h} px</b>{sz.upscale > 1.8 ? <span className="st-warn"> (it is stretched x{sz.upscale.toFixed(1)}, so it will look a little soft; a picture at least {SHARP_W} px wide looks sharp)</span> : '.'}</>}
      </small>
    </div>
  );
}

/** Custom colours + palette chips, shared by the composer and the brand kit. */
export function Colours({ v, onChange, onPalette, disabled }: {
  v: { custom: boolean; accent: string; dark: string; ink: string }; onChange: (p: Partial<{ custom: boolean; accent: string; dark: string; ink: string }>) => void; onPalette: (i: number) => void; disabled?: boolean;
}) {
  return (
    <div className="st-colours">
      <label className="chk"><input type="checkbox" disabled={disabled} checked={v.custom} onChange={(e) => onChange({ custom: e.target.checked })} />Custom colours <small className="muted">— otherwise the brand kit colours are used</small></label>
      <div className="st-pickrow">
        <label className="chk">Main <input type="color" disabled={disabled} value={v.accent} onChange={(e) => onChange({ accent: e.target.value, custom: true })} /></label>
        <label className="chk">Dark <input type="color" disabled={disabled} value={v.dark} onChange={(e) => onChange({ dark: e.target.value, custom: true })} /></label>
        <label className="chk">Text <input type="color" disabled={disabled} value={v.ink} onChange={(e) => onChange({ ink: e.target.value, custom: true })} /></label>
      </div>
      <div className="st-chips">
        {PALETTES.map(([n, a], i) => <button key={n} type="button" className="chipb" disabled={disabled} title={n} onClick={() => onPalette(i)}><span className="st-dot" style={{ background: a }} />{n}</button>)}
      </div>
      <small className="muted">The text colour is chosen automatically unless you set Custom colours.</small>
    </div>
  );
}
