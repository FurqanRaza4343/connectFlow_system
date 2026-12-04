// Create or edit a daily campaign: who gets it, what is sent (one post per day, rotating), and when.
import { ReactNode, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { api } from '../../api';
import { Modal } from '../Modal';
import { Asset, assetFile, precheck, Thumb, uploadAsset } from '../media';
import { fmtStamp } from '../status/shared';
import { Avatar } from '../chatparts';
import { usePoll } from '../util';
import { browserTz, Campaign, CampaignBody, CLimits, Chat, clockIn, CPreview, CTarget, Group, NumStatus, onMyClock, scheduleText, WEEKDAYS, zoneList } from './types';

type Person = CTarget & { phone?: string };           // a person typed by number has no chat id yet: the server makes it
type PostDraft = { key: number; text: string; assetId: string | null };
type Props = { nums: NumStatus[]; inst: NumStatus; existing: Campaign | null; seed: CTarget[] | null; limits: CLimits; onSaved: (c: Campaign) => void; onCancel: () => void };

let postKey = 1;
const newPost = (text = '', assetId: string | null = null): PostDraft => ({ key: postKey++, text, assetId });
const digitsOf = (s: string) => s.replace(/\D/g, '');

function Section({ n, title, hint, children }: { n: number; title: string; hint?: string; children: ReactNode }) {
  return (
    <section className="card gc-sec">
      <div className="gc-sec-h"><span className="gc-num" aria-hidden="true">{n}</span><div><h3>{title}</h3>{hint && <p className="muted gc-hint">{hint}</p>}</div></div>
      {children}
    </section>
  );
}

/** What the people will see in WhatsApp: the picture on top, the text under it. */
function Bubble({ text, image, label }: { text: string; image: Asset | null; label: string }) {
  return (
    <div className="gc-bubble" aria-label={`Preview of ${label}`}>
      {image && <div className="gc-bubble-img"><Thumb kind="image" label={image.label} src={image.thumbUrl || assetFile(image.id)} /></div>}
      {text ? <div className="gc-bubble-text">{text}</div> : !image ? <div className="muted gc-bubble-text">Nothing written yet</div> : null}
      <div className="gc-bubble-time">10:00 ✓✓</div>
    </div>
  );
}

function PicturePicker({ images, value, onClose, onPick, onUploaded }: { images: Asset[]; value: string | null; onClose: () => void; onPick: (id: string) => void; onUploaded: (a: Asset) => void }) {
  const [sel, setSel] = useState<string | null>(value);
  const [pct, setPct] = useState<number | null>(null);
  const [err, setErr] = useState('');
  const file = useRef<HTMLInputElement>(null);
  const upload = async (f: File | undefined) => {
    if (!f) return;
    const bad = precheck(f);
    if (bad) { setErr(bad); return; }
    if (!/^image\//.test(f.type)) { setErr('Only pictures can be sent in a campaign for now (JPEG, PNG or WebP).'); return; }
    setErr(''); setPct(0);
    try { const a = await uploadAsset(f, f.name.replace(/\.[^.]+$/, '').slice(0, 60), [], setPct); onUploaded(a); setSel(a.id); } catch (e: any) { setErr(e.message); }
    setPct(null);
  };
  return (
    <Modal title="Choose a picture" onClose={onClose} wide>
      {err && <div className="err">{err}</div>}
      {!images.length && <p className="muted">Your media library has no pictures yet. Upload one now (JPEG, PNG or WebP, up to 5 MB); it is saved in the library for next time.</p>}
      {images.length > 0 && (
        <div className="pick-grid" role="radiogroup" aria-label="Pictures">
          {images.map((a) => (
            <button key={a.id} type="button" className={`pick${sel === a.id ? ' on' : ''}`} role="radio" aria-checked={sel === a.id} onClick={() => setSel(a.id)}>
              <Thumb kind="image" label={a.label} src={a.thumbUrl || assetFile(a.id)} />
              <span className="pick-l">{a.label}</span>
              {sel === a.id && <span className="pick-tick" aria-hidden="true">✓</span>}
            </button>
          ))}
        </div>
      )}
      <div className="row between">
        <span className="row">
          <input ref={file} type="file" accept="image/jpeg,image/png,image/webp" hidden onChange={(e) => { upload(e.target.files?.[0]); e.target.value = ''; }} />
          <button type="button" disabled={pct !== null} onClick={() => file.current?.click()}>{pct !== null ? `Uploading ${pct}%…` : 'Upload a new picture'}</button>
        </span>
        <span className="row"><button onClick={onClose}>Cancel</button><button className="primary" disabled={!sel} onClick={() => sel && onPick(sel)}>Use this picture</button></span>
      </div>
    </Modal>
  );
}

export function CampaignEditor({ nums, inst, existing, seed, limits, onSaved, onCancel }: Props) {
  const e = existing;
  const [name, setName] = useState(e?.name ?? '');
  const [instanceId, setInstanceId] = useState(e?.instanceId ?? inst.id);
  const cur = nums.find((n) => n.id === instanceId) ?? inst;
  const [posts, setPosts] = useState<PostDraft[]>(() => (e ? e.posts.map((p) => newPost(p.text, p.assetId)) : [newPost()]));
  const [repeat, setRepeat] = useState(e?.repeat ?? true);
  const [targets, setTargets] = useState<Person[]>(() => e?.targets ?? seed ?? []);
  const [sendTime, setSendTime] = useState(e?.sendTime ?? '10:00');
  // a new campaign uses the workspace's zone, unless that is still the untouched default (UTC): then the zone of this computer (a campaign at "13:00" must mean 13:00 on the owner's clock)
  const [tzName, setTzName] = useState(e?.timezone ?? (limits.timezone && limits.timezone !== 'UTC' ? limits.timezone : browserTz()));
  const [days, setDays] = useState<number[]>(e?.days ?? [0, 1, 2, 3, 4, 5, 6]);
  const [startDate, setStartDate] = useState(e?.startDate ?? '');
  const [endDate, setEndDate] = useState(e?.endDate ?? '');
  const [alsoStatus, setAlsoStatus] = useState(e?.alsoStatus ?? false);
  const [gapOn, setGapOn] = useState(!!e && (e.gapMin !== 45 || e.gapMax !== 120));
  const [gapMin, setGapMin] = useState(e?.gapMin ?? 45);
  const [gapMax, setGapMax] = useState(e?.gapMax ?? 120);
  const [images, setImages] = useState<Asset[]>([]);
  const [picking, setPicking] = useState<number | null>(null);
  const [pv, setPv] = useState<CPreview | null>(null);
  const [pvErr, setPvErr] = useState('');
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState('');
  const tz = tzName;
  const zones = useMemo(() => zoneList(tzName, browserTz(), limits.timezone), [tzName, limits.timezone]);
  const me = browserTz();

  useEffect(() => { api<{ items: Asset[] }>('/api/assets').then((r) => setImages(r.items.filter((a) => a.kind === 'image'))).catch(() => { /* the picker says so */ }); }, []);
  const imageOf = useCallback((id: string | null) => (id ? images.find((a) => a.id === id) ?? null : null), [images]);

  // ---- what goes to the server
  const body = useCallback((): CampaignBody => ({
    name: name.trim() || 'Campaign', instanceId, posts: posts.map((p) => ({ text: p.text, assetId: p.assetId })),
    targets: targets.map((t) => (t.phone ? { chatId: '', phone: t.phone, name: t.name } : { chatId: t.chatId, phone: '', name: t.name })),
    sendTime, timezone: tzName, days, startDate: startDate || null, endDate: endDate || null, repeat, gapMin: gapOn ? gapMin : null, gapMax: gapOn ? gapMax : null, alsoStatus,
  }), [name, instanceId, posts, targets, sendTime, tzName, days, startDate, endDate, repeat, gapOn, gapMin, gapMax, alsoStatus]);

  // ---- what is missing, in plain words (shown next to the save button; the server checks everything again)
  const problems = useMemo(() => {
    const p: string[] = [];
    if (!name.trim()) p.push('Give the campaign a name.');
    if (!targets.length) p.push('Choose at least one group or person.');
    if (targets.length > limits.maxTargets) p.push(`At most ${limits.maxTargets} chats in one campaign.`);
    posts.forEach((x, i) => { if (!x.text.trim() && !x.assetId) p.push(`Post ${i + 1} is empty: write a text or choose a picture.`); if (x.assetId && x.text.length > limits.captionMax) p.push(`Post ${i + 1}: with a picture the text can be ${limits.captionMax} characters.`); });
    if (alsoStatus) posts.forEach((x, i) => { if (x.text.length > limits.statusTextMax) p.push(`Post ${i + 1}: a Status text can have at most ${limits.statusTextMax} characters (it has ${x.text.length}).`); });
    if (!days.length) p.push('Choose at least one day of the week.');
    if (startDate && endDate && endDate < startDate) p.push('The end date is before the start date.');
    return p;
  }, [name, targets, posts, days, startDate, endDate, limits, alsoStatus]);

  // ---- live check from the server (next runs, warnings, daily budget), a moment after the last change
  const timer = useRef<number | undefined>(undefined);
  useEffect(() => {
    window.clearTimeout(timer.current);
    if (!targets.length || posts.some((x) => !x.text.trim() && !x.assetId) || !days.length) { setPv(null); setPvErr(''); return; }
    timer.current = window.setTimeout(() => {
      api<CPreview>('/api/group-campaigns/preview', 'POST', { ...body(), id: e?.id ?? null }).then((r) => { setPv(r); setPvErr(''); }).catch((x) => { setPv(null); setPvErr(x.message); });
    }, 500);
    return () => window.clearTimeout(timer.current);
  }, [body, targets.length, posts, days.length, e?.id]);

  const save = async () => {
    setErr(''); setBusy(true);
    try { onSaved(await api<Campaign>(e ? `/api/group-campaigns/${e.id}` : '/api/group-campaigns', e ? 'PUT' : 'POST', body())); } catch (x: any) { setErr(x.message); }
    setBusy(false);
  };

  // ---- posts
  const setPost = (key: number, patch: Partial<PostDraft>) => setPosts((p) => p.map((x) => (x.key === key ? { ...x, ...patch } : x)));
  const move = (i: number, d: -1 | 1) => setPosts((p) => { const j = i + d; if (j < 0 || j >= p.length) return p; const n = [...p]; [n[i], n[j]] = [n[j], n[i]]; return n; });
  const nextIdx = e?.nextPost ?? 0;

  return (
    <div className="gc-editor">
      <div className="gc-editor-head">
        <button className="ghost" onClick={onCancel}>← Back to campaigns</button>
        <h3>{e ? `Edit: ${e.name}` : 'New daily campaign'}</h3>
      </div>
      <div className="gc-editor-grid">
        <div className="gc-editor-main">
          <Section n={1} title="Name" hint="Only you see this. It also appears in History next to each run.">
            <div className="gc-fields">
              <label>Campaign name<input value={name} onChange={(x) => setName(x.target.value)} maxLength={120} placeholder="For example: Morning offer to my groups" /></label>
              {nums.length > 1 && (
                <label>Sent from
                  <select value={instanceId} disabled={!!e} onChange={(x) => { setInstanceId(x.target.value); setTargets([]); }}>{nums.map((n) => <option key={n.id} value={n.id}>{n.label}{n.phone ? ` · +${n.phone}` : ''}</option>)}</select>
                  {e && <small className="muted">The number cannot be changed. Make a new campaign for another number.</small>}
                </label>
              )}
            </div>
          </Section>

          <Section n={2} title="Who gets it" hint="Groups and people. Each run sends to all of them, one by one with a pause in between.">
            <Targets inst={cur} targets={targets} setTargets={setTargets} limits={limits} />
          </Section>

          <Section n={3} title="What to send" hint={posts.length === 1 ? 'One post: it is sent every day. Add more posts to change the content day by day.' : `${posts.length} posts: post 1 goes out first, then post 2, and so on, one post per day.`}>
            <div className="gc-posts">
              {posts.map((p, i) => {
                const img = imageOf(p.assetId);
                const max = p.assetId ? limits.captionMax : limits.textMax;
                return (
                  <div key={p.key} className="gc-post">
                    <div className="gc-post-h">
                      <b>Post {i + 1}</b>
                      {posts.length > 1 && <span className="muted">{i === 0 ? 'goes out first' : `goes out on run ${i + 1}`}{e && nextIdx === i ? ' · next to go' : ''}</span>}
                      <span className="gc-post-tools">
                        <button type="button" className="ghost" disabled={i === 0} onClick={() => move(i, -1)} aria-label={`Move post ${i + 1} up`}>↑</button>
                        <button type="button" className="ghost" disabled={i === posts.length - 1} onClick={() => move(i, 1)} aria-label={`Move post ${i + 1} down`}>↓</button>
                        <button type="button" className="ghost danger" disabled={posts.length === 1} onClick={() => setPosts((q) => q.filter((x) => x.key !== p.key))} aria-label={`Remove post ${i + 1}`}>Remove</button>
                      </span>
                    </div>
                    <div className="gc-post-body">
                      <div className="gc-post-edit">
                        <div className="gc-pic-row">
                          {img ? <div className="gc-pic"><Thumb kind="image" label={img.label} src={img.thumbUrl || assetFile(img.id)} /></div> : p.assetId ? <div className="gc-pic gc-pic-missing">Picture missing</div> : null}
                          <button type="button" onClick={() => setPicking(p.key)}>{p.assetId ? 'Change picture' : 'Add a picture'}</button>
                          {p.assetId && <button type="button" className="ghost" onClick={() => setPost(p.key, { assetId: null })}>Remove picture</button>}
                        </div>
                        <textarea rows={4} value={p.text} maxLength={max} onChange={(x) => setPost(p.key, { text: x.target.value })} aria-label={`Text of post ${i + 1}`} placeholder={p.assetId ? 'Caption under the picture (optional)' : 'Write the message…'} />
                        <small className="muted">{p.text.length}/{max}{p.assetId ? ' · the text becomes the caption of the picture' : ' · text only, or add a picture above'}</small>
                      </div>
                      <Bubble text={p.text} image={img} label={`post ${i + 1}`} />
                    </div>
                  </div>
                );
              })}
              <label className="gc-check gc-status">
                <input type="checkbox" checked={alsoStatus} onChange={(x) => setAlsoStatus(x.target.checked)} />
                <span><b>Also post this to my WhatsApp Status</b><small className="muted">Every run posts the same picture and text on your Status as well, straight away, before the groups. A Status is shown to your contacts (WhatsApp has no Status for groups). Text up to {limits.statusTextMax} characters; a picture is posted as a picture status. If the Status fails, the groups are still sent and History says why.</small></span>
              </label>
              <div className="row between">
                <button type="button" disabled={posts.length >= limits.maxPosts} onClick={() => setPosts((p) => [...p, newPost()])}>+ Add another post</button>
                {posts.length > 1 && (
                  <label className="gc-check">
                    <input type="checkbox" checked={repeat} onChange={(x) => setRepeat(x.target.checked)} />
                    <span><b>Start again from post 1 after the last one</b><small className="muted">{repeat ? 'The campaign keeps going until you pause or delete it (or its end date).' : 'The campaign finishes after the last post.'}</small></span>
                  </label>
                )}
              </div>
            </div>
          </Section>

          <Section n={4} title="When" hint="The time is read on the clock of the time zone below, so check that zone first.">
            <div className="gc-when">
              <div className="gc-fields">
                <label>Time of day<input type="time" value={sendTime} onChange={(x) => setSendTime(x.target.value)} required /></label>
                <label>Time zone
                  <select value={tzName} onChange={(x) => setTzName(x.target.value)} aria-label="Time zone">{zones.map((z) => <option key={z} value={z}>{z}{z === me ? ' (this computer)' : ''}</option>)}</select>
                </label>
              </div>
              <small className="muted gc-tzline">Right now it is <b>{clockIn(tzName)}</b> in {tzName}{tzName !== me ? <> (this computer shows {clockIn(me)})</> : null}.</small>
              {tzName === 'UTC' && me !== 'UTC' && <div className="gc-warn">⚠ UTC is not the time on your clock: it is {clockIn(me)} here when it is {clockIn('UTC')} in UTC. If you mean your local time, choose <b>{me}</b> above.</div>}
              <div className="gc-days" role="group" aria-label="Days of the week">
                <span className="gc-days-l">Days</span>
                <div className="gc-chips">{WEEKDAYS.map((d, i) => <button key={d} type="button" className={`chipb${days.includes(i) ? ' on' : ''}`} aria-pressed={days.includes(i)} onClick={() => setDays((c) => (c.includes(i) ? c.filter((x) => x !== i) : [...c, i].sort()))}>{d}</button>)}</div>
                <div className="gc-presets">
                  <button type="button" className="link" onClick={() => setDays([0, 1, 2, 3, 4, 5, 6])}>Every day</button>
                  <button type="button" className="link" onClick={() => setDays([0, 1, 2, 3, 4])}>Mon–Fri</button>
                  <button type="button" className="link" onClick={() => setDays([5, 6])}>Weekend</button>
                </div>
              </div>
              <div className="gc-fields">
                <label>Start on <small className="muted">(optional)</small><input type="date" value={startDate} onChange={(x) => setStartDate(x.target.value)} /></label>
                <label>End date <small className="muted">(optional · last day it sends)</small><input type="date" value={endDate} min={startDate || undefined} onChange={(x) => setEndDate(x.target.value)} /></label>
              </div>
              <small className="muted gc-tzline">{endDate ? `The last post goes out on ${endDate}; after that the campaign finishes by itself.` : 'No end date: it keeps running until you pause or delete it' + (posts.length > 1 && !repeat ? ', or until the last post has gone out.' : '.')}</small>
              <details className="gc-adv" open={gapOn} onToggle={(x) => setGapOn((x.target as HTMLDetailsElement).open)}>
                <summary>Pause between chats (advanced)</summary>
                <div className="row" style={{ marginTop: 8 }}>
                  <input type="number" min={limits.gapFloor} max={900} value={gapMin} onChange={(x) => setGapMin(Number(x.target.value))} aria-label="Shortest pause in seconds" style={{ width: 90 }} /> to
                  <input type="number" min={gapMin} max={900} value={gapMax} onChange={(x) => setGapMax(Number(x.target.value))} aria-label="Longest pause in seconds" style={{ width: 90 }} /> seconds
                </div>
                <small className="muted">A random pause inside this range after each chat looks natural and keeps your number safer. The default is 45 to 120 seconds.</small>
              </details>
            </div>
          </Section>
        </div>

        <aside className="gc-editor-side">
          <div className="card gc-review">
            <h3>Review</h3>
            <ul className="gc-sum">
              <li><span className="muted">Schedule</span><b>{days.length ? scheduleText(days, sendTime) : 'Choose days'}</b></li>
              <li><span className="muted">Time zone</span><b>{tzName}</b></li>
              <li><span className="muted">Goes to</span><b>{targets.filter((t) => t.kind === 'group').length === 1 ? '1 group' : `${targets.filter((t) => t.kind === 'group').length} groups`} · {targets.filter((t) => t.kind !== 'group').length === 1 ? '1 person' : `${targets.filter((t) => t.kind !== 'group').length} people`}</b></li>
              <li><span className="muted">Posts</span><b>{posts.length}{posts.length > 1 ? (repeat ? ' (repeating)' : ' (once each)') : ' (every day)'}</b></li>
              <li><span className="muted">WhatsApp Status</span><b>{alsoStatus ? 'Also posted' : 'Not posted'}</b></li>
              <li><span className="muted">Ends</span><b>{endDate ? `After ${endDate}` : posts.length > 1 && !repeat ? 'After the last post' : 'No end date'}</b></li>
            </ul>
            {pv && (
              <div className="gc-budget" title={`Group messages this number may send per day: ${pv.budget.dailyMax}`}>
                <div className="gc-bar"><div style={{ width: `${Math.min(100, ((pv.perRun + pv.budget.others) / Math.max(1, pv.budget.dailyMax)) * 100)}%` }} className={pv.perRun + pv.budget.others > pv.budget.dailyMax ? 'over' : ''} /></div>
                <small className="muted">{pv.perRun} message{pv.perRun === 1 ? '' : 's'} per run{pv.budget.others ? ` + ${pv.budget.others} from your other campaigns` : ''} · this number may send {pv.budget.dailyMax} a day</small>
              </div>
            )}
            {pvErr && <div className="err">{pvErr}</div>}
            {pv?.warnings.map((w, i) => <div key={i} className="gc-warn">⚠ {w}</div>)}
            {pv && (
              <>
                <h4>Next sends</h4>
                {pv.upcoming.length === 0 ? <p className="muted">No run is left with these days and dates.</p> : (
                  <ol className="gc-next-list">
                    {pv.upcoming.slice(0, 7).map((u, i) => {
                      const post = posts[u.post];
                      const img = imageOf(post?.assetId ?? null);
                      return (
                        <li key={i}>
                          <span className="gc-when-t">{fmtStamp(u.at, pv.timezone)}{onMyClock(u.at, pv.timezone) ? <small className="muted gc-myclock"> = {onMyClock(u.at, pv.timezone)} on your clock</small> : null}</span>
                          <span className="gc-mini">{img ? <span className="gc-mini-img"><Thumb kind="image" label={img.label} src={img.thumbUrl || assetFile(img.id)} /></span> : null}<span className="gc-mini-t">Post {u.post + 1}{post?.text ? `: ${post.text.slice(0, 40)}${post.text.length > 40 ? '…' : ''}` : ''}</span></span>
                        </li>
                      );
                    })}
                  </ol>
                )}
              </>
            )}
            {!pv && !pvErr && <p className="muted">Choose who gets it and write a post to see the next sends and any warnings here.</p>}
            {err && <div className="err" role="alert">{err}</div>}
            {problems.length > 0 && <ul className="gc-problems">{problems.slice(0, 3).map((p, i) => <li key={i}>{p}</li>)}</ul>}
            <div className="row">
              <button className="primary" disabled={busy || problems.length > 0} onClick={save}>{busy ? 'Saving…' : e ? 'Save changes' : 'Start campaign'}</button>
              <button className="ghost" onClick={onCancel}>Cancel</button>
            </div>
            <small className="muted">While a campaign is unfinished, the chat AI never answers in its groups or to its people: replies to your post stay for you.</small>
            {!e && <small className="muted">The first run is the next time the clock reaches {sendTime} in {tzName}. You can pause or edit it any time.</small>}
          </div>
        </aside>
      </div>
      {picking !== null && (
        <PicturePicker images={images} value={posts.find((p) => p.key === picking)?.assetId ?? null} onClose={() => setPicking(null)}
          onUploaded={(a) => setImages((c) => [a, ...c.filter((x) => x.id !== a.id)])} onPick={(id) => { setPost(picking, { assetId: id }); setPicking(null); }} />
      )}
    </div>
  );
}

// ---------------------------------------------------------------- who: groups and people
function Targets({ inst, targets, setTargets, limits }: { inst: NumStatus; targets: Person[]; setTargets: (f: (t: Person[]) => Person[]) => void; limits: CLimits }) {
  const [tab, setTab] = useState<'groups' | 'people'>('groups');
  const groupsN = targets.filter((t) => t.kind === 'group').length;
  const peopleN = targets.length - groupsN;
  const full = targets.length >= limits.maxTargets;
  return (
    <div>
      <div className="gc-count" role="status">
        <b>{targets.length}</b> of {limits.maxTargets} chats <span className="muted">· {groupsN} group{groupsN === 1 ? '' : 's'} · {peopleN} {peopleN === 1 ? 'person' : 'people'}</span>
        {targets.length > 0 && <button className="link" onClick={() => setTargets(() => [])}>Clear all</button>}
      </div>
      <div className="gc-seg" role="tablist" aria-label="Who">
        <button role="tab" aria-selected={tab === 'groups'} className={tab === 'groups' ? 'on' : ''} onClick={() => setTab('groups')}>Groups</button>
        <button role="tab" aria-selected={tab === 'people'} className={tab === 'people' ? 'on' : ''} onClick={() => setTab('people')}>People</button>
      </div>
      {tab === 'groups' ? <GroupPick inst={inst} targets={targets} setTargets={setTargets} max={limits.maxTargets} full={full} /> : <PeoplePick inst={inst} targets={targets} setTargets={setTargets} full={full} />}
    </div>
  );
}

function GroupPick({ inst, targets, setTargets, max, full }: { inst: NumStatus; targets: Person[]; setTargets: (f: (t: Person[]) => Person[]) => void; max: number; full: boolean }) {
  const [groups, setGroups] = useState<Group[] | null>(null);
  const [q, setQ] = useState('');
  const [err, setErr] = useState('');
  const [busy, setBusy] = useState(false);
  const load = useCallback(() => { api<{ items: Group[] }>(`/api/groups?instance_id=${inst.id}`).then((r) => { setGroups(r.items); setErr(''); }).catch((x) => setErr(x.message)); }, [inst.id]);
  usePoll(load, 60000, [inst.id]);
  const refresh = async () => { setBusy(true); setErr(''); try { await api('/api/groups/refresh', 'POST', { instanceId: inst.id }); load(); setTimeout(load, 15000); } catch (x: any) { setErr(x.message); } setBusy(false); };
  const picked = new Set(targets.filter((t) => t.kind === 'group').map((t) => t.chatId));
  const term = q.trim().toLowerCase();
  const shown = (groups ?? []).filter((g) => !term || g.name.toLowerCase().includes(term));
  const flip = (g: Group) => setTargets((cur) => (cur.some((t) => t.chatId === g.chatId) ? cur.filter((t) => t.chatId !== g.chatId) : cur.length >= max ? cur : [...cur, { chatId: g.chatId, name: g.name, kind: 'group' }]));
  const addShown = () => setTargets((cur) => { const n = [...cur]; for (const g of shown) { if (n.length >= max) break; if (!n.some((t) => t.chatId === g.chatId)) n.push({ chatId: g.chatId, name: g.name, kind: 'group' }); } return n; });
  const dropShown = () => setTargets((cur) => cur.filter((t) => t.kind !== 'group' || !shown.some((g) => g.chatId === t.chatId)));
  const unknown = targets.filter((t) => t.kind === 'group' && groups && !groups.some((g) => g.chatId === t.chatId));
  return (
    <div>
      {err && <div className="err">{err}</div>}
      <div className="row" style={{ marginBottom: 8 }}>
        <input value={q} onChange={(x) => setQ(x.target.value)} placeholder={groups ? `Search ${groups.length} groups` : 'Search groups'} aria-label="Search groups" style={{ flex: '1 1 200px' }} />
        <button type="button" onClick={refresh} disabled={busy || inst.status !== 'ready'}>{busy ? 'Reading…' : 'Refresh groups'}</button>
      </div>
      <div className="row" style={{ marginBottom: 8 }}>
        <button type="button" className="ghost" disabled={!shown.length || full} onClick={addShown}>Tick all {shown.length} shown</button>
        <button type="button" className="ghost" disabled={!shown.some((g) => picked.has(g.chatId))} onClick={dropShown}>Untick shown</button>
        {full && <small className="muted">Limit reached: untick a chat to add another.</small>}
      </div>
      {!groups && !err && <div className="skeleton" style={{ height: 120 }} />}
      {groups && !groups.length && <p className="muted">No groups loaded yet. Press "Refresh groups" to read them from WhatsApp (members and admin-only settings are filled in over the next minute).</p>}
      {unknown.length > 0 && <div className="gc-warn">⚠ {unknown.length} chosen group(s) are no longer in this number's list ({unknown.slice(0, 2).map((u) => u.name).join(', ')}{unknown.length > 2 ? '…' : ''}). Untick them or press "Refresh groups".</div>}
      <div className="gc-list" role="group" aria-label="Groups">
        {shown.slice(0, 300).map((g) => {
          const on = picked.has(g.chatId);
          const blocked = g.announce === true && g.isAdmin === false;
          return (
            <label key={g.chatId} className={`gc-item${on ? ' on' : ''}`}>
              <input type="checkbox" checked={on} disabled={!on && full} onChange={() => flip(g)} />
              <Avatar inst={inst.id} chatId={g.chatId} name={g.name} size={34} show={inst.showAvatars} />
              <span className="gc-item-t"><b>{g.name}</b><small className="muted">{g.members === null ? 'Group' : `${g.members} members`}</small></span>
              {blocked && <span className="badge bad" title="Only admins can post here and this number is not an admin: it will be skipped">admins only</span>}
            </label>
          );
        })}
        {groups && groups.length > 0 && !shown.length && <p className="muted" style={{ margin: 8 }}>No group matches.</p>}
        {shown.length > 300 && <p className="muted" style={{ margin: 8 }}>Showing the first 300 of {shown.length}: search to narrow the list.</p>}
      </div>
    </div>
  );
}

function PeoplePick({ inst, targets, setTargets, full }: { inst: NumStatus; targets: Person[]; setTargets: (f: (t: Person[]) => Person[]) => void; full: boolean }) {
  const [pname, setPname] = useState('');
  const [phone, setPhone] = useState('');
  const [q, setQ] = useState('');
  const [chats, setChats] = useState<Chat[] | null>(null);
  const [err, setErr] = useState('');
  useEffect(() => {
    if (!inst.syncChats) return;
    const t = window.setTimeout(() => { api<{ items: Chat[] }>(`/api/chats?instance_id=${inst.id}&kind=individual&q=${encodeURIComponent(q)}&limit=30`).then((r) => setChats(r.items)).catch(() => setChats([])); }, 250);
    return () => window.clearTimeout(t);
  }, [inst.id, inst.syncChats, q]);
  const people = targets.filter((t) => t.kind !== 'group');
  const has = (chatId: string, ph?: string) => targets.some((t) => (chatId && t.chatId === chatId) || (ph && t.phone && digitsOf(t.phone) === digitsOf(ph)));
  const addTyped = () => {
    setErr('');
    const d = digitsOf(phone);
    if (d.length < 8 || d.length > 15) { setErr('Write the number with the country code, for example +92 300 1234567.'); return; }
    if (has('', phone)) { setErr('This person is already in the list.'); return; }
    setTargets((cur) => [...cur, { chatId: '', phone: phone.trim(), name: pname.trim() || `+${d}`, kind: 'individual' }]);
    setPname(''); setPhone('');
  };
  const addChat = (c: Chat) => setTargets((cur) => (cur.some((t) => t.chatId === c.chatId) ? cur : [...cur, { chatId: c.chatId, name: c.name, kind: 'individual' }]));
  return (
    <div>
      <p className="muted gc-hint">Add only people who expect your messages (customers, friends, members). Writing to people who do not know you is the fastest way for WhatsApp to restrict a number.</p>
      <div className="gc-add">
        <label>Name<input value={pname} onChange={(x) => setPname(x.target.value)} maxLength={120} placeholder="Ali Raza" /></label>
        <label>WhatsApp number<input value={phone} onChange={(x) => setPhone(x.target.value)} inputMode="tel" placeholder="+92 300 1234567" onKeyDown={(x) => { if (x.key === 'Enter') { x.preventDefault(); addTyped(); } }} /></label>
        <button type="button" disabled={full || !phone.trim()} onClick={addTyped}>Add person</button>
      </div>
      {err && <div className="err">{err}</div>}
      {inst.syncChats && (
        <div style={{ marginTop: 12 }}>
          <b>Or pick from your chats</b>
          <input value={q} onChange={(x) => setQ(x.target.value)} placeholder="Search name or number" aria-label="Search your chats" style={{ width: '100%', margin: '6px 0' }} />
          <div className="gc-list gc-list-s">
            {chats?.map((c) => {
              const on = has(c.chatId);
              return (
                <div key={c.chatId} className={`gc-item${on ? ' on' : ''}`}>
                  <Avatar inst={inst.id} chatId={c.chatId} name={c.name} size={30} show={inst.showAvatars} />
                  <span className="gc-item-t"><b>{c.name}</b><small className="muted">+{c.chatId.split('@')[0]}</small></span>
                  <button type="button" className="ghost" disabled={on || full} onClick={() => addChat(c)}>{on ? 'Added' : 'Add'}</button>
                </div>
              );
            })}
            {chats && !chats.length && <p className="muted" style={{ margin: 8 }}>No chat matches.</p>}
          </div>
        </div>
      )}
      {!inst.syncChats && <p className="muted gc-hint" style={{ marginTop: 10 }}>To pick people from your existing chats, turn on "Keep a copy of the chats" in Settings. You can always add a number by hand above.</p>}
      {people.length > 0 && (
        <div style={{ marginTop: 12 }}>
          <b>Added people ({people.length})</b>
          <ul className="gc-people">
            {people.map((p) => (
              <li key={p.chatId || p.phone}><span><b>{p.name}</b> <small className="muted">{p.phone ? p.phone : `+${p.chatId.split('@')[0]}`}</small></span><button type="button" className="ghost danger" onClick={() => setTargets((cur) => cur.filter((t) => t !== p))} aria-label={`Remove ${p.name}`}>Remove</button></li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}
