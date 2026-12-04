// Daily campaigns of one number: the list with what happens next, and the actions (pause, send now, skip, edit, delete).
import { useCallback, useEffect, useState } from 'react';
import { api } from '../../api';
import { assetFile, Asset, Thumb } from '../media';
import { fmtStamp } from '../status/shared';
import { usePoll } from '../util';
import { Campaign, CLimits, CRun, CTarget, NumStatus, onMyClock, scheduleText } from './types';
import { CampaignEditor } from './CampaignEditor';

type Props = { nums: NumStatus[]; inst: NumStatus; canEdit: boolean; seed: CTarget[] | null; onSeedUsed: () => void; onHistory: () => void };
type Ask = { id: string; kind: 'run' | 'delete' | 'skip' };
type Mode = { kind: 'list' } | { kind: 'edit'; c: Campaign | null; seed: CTarget[] | null };

const STATUS: Record<Campaign['status'], [string, string]> = { active: ['Running', 'ok'], paused: ['Paused', 'warn'], finished: ['Finished', ''] };
const RUN_BADGE: Record<string, string> = { done: 'ok', running: 'ok', paused: 'warn', cancelled: 'bad' };

export function Campaigns({ nums, inst, canEdit, seed, onSeedUsed, onHistory }: Props) {
  const [items, setItems] = useState<Campaign[] | null>(null);
  const [limits, setLimits] = useState<CLimits | null>(null);
  const [images, setImages] = useState<Record<string, Asset>>({});
  const [mode, setMode] = useState<Mode>(() => (seed ? { kind: 'edit', c: null, seed } : { kind: 'list' }));
  const [open, setOpen] = useState<string | null>(null);
  const [detail, setDetail] = useState<Campaign | null>(null);
  const [ask, setAsk] = useState<Ask | null>(null);
  const [busy, setBusy] = useState('');
  const [err, setErr] = useState('');
  const [msg, setMsg] = useState('');

  useEffect(() => { if (seed) onSeedUsed(); }, [seed, onSeedUsed]);
  useEffect(() => { setMode({ kind: 'list' }); setOpen(null); setAsk(null); }, [inst.id]);
  useEffect(() => { api<{ items: Asset[] }>('/api/assets').then((r) => setImages(Object.fromEntries(r.items.filter((a) => a.kind === 'image').map((a) => [a.id, a])))).catch(() => { /* thumbnails are optional */ }); }, []);
  const load = useCallback(() => { api<{ items: Campaign[]; limits: CLimits }>(`/api/group-campaigns?instance_id=${inst.id}`).then((r) => { setItems(r.items); setLimits(r.limits); setErr(''); }).catch((e) => setErr(e.message)); }, [inst.id]);
  usePoll(load, 15000, [inst.id]);
  const loadDetail = useCallback(() => { if (open) api<Campaign>(`/api/group-campaigns/${open}`).then(setDetail).catch(() => { /* the list shows the error */ }); }, [open]);
  usePoll(loadDetail, 15000, [open]);

  const act = async (c: Campaign, action: 'pause' | 'resume' | 'skip' | 'run-now', done: string) => {
    setErr(''); setMsg(''); setBusy(c.id + action); setAsk(null);
    try { await api(`/api/group-campaigns/${c.id}/${action}`, 'POST'); setMsg(done); load(); loadDetail(); } catch (e: any) { setErr(e.message); }
    setBusy('');
  };
  const remove = async (c: Campaign) => {
    setErr(''); setMsg(''); setBusy(c.id + 'del'); setAsk(null);
    try { const r = await api<{ stoppedRuns: number }>(`/api/group-campaigns/${c.id}`, 'DELETE'); setMsg(`Deleted "${c.name}".${r.stoppedRuns ? ' The run that was sending has been stopped.' : ''}`); if (open === c.id) setOpen(null); load(); } catch (e: any) { setErr(e.message); }
    setBusy('');
  };

  if (mode.kind === 'edit' && limits) {
    return <CampaignEditor nums={nums} inst={inst} existing={mode.c} seed={mode.seed} limits={limits}
      onCancel={() => setMode({ kind: 'list' })}
      onSaved={(c) => { setMode({ kind: 'list' }); setMsg(mode.c ? `Saved "${c.name}". The next run is ${c.nextRunAt ? fmtStamp(c.nextRunAt, c.timezone) : 'not planned'}.` : `"${c.name}" is running. The first post goes out ${c.nextRunAt ? fmtStamp(c.nextRunAt, c.timezone) : 'soon'}.`); load(); loadDetail(); }} />;
  }

  const unfinished = (items ?? []).filter((c) => c.status !== 'finished').length;
  const atMax = !!limits && unfinished >= limits.maxCampaigns;

  return (
    <div className="gc-stack">
      <div className="gc-top">
        <div>
          <h3>Daily campaigns</h3>
          <p className="muted">Post to your groups and people automatically: a picture and text, or text only, at the time you choose. With several posts, post 1 goes out first, post 2 the next day, and so on.</p>
        </div>
        {canEdit && <button className="primary" disabled={atMax || inst.status !== 'ready'} title={atMax ? `At most ${limits?.maxCampaigns} unfinished campaigns` : inst.status !== 'ready' ? 'Link this number first' : ''} onClick={() => setMode({ kind: 'edit', c: null, seed: null })}>+ New campaign</button>}
      </div>
      {limits?.dryRun && <div className="gc-warn">⚠ Test mode (dry-run) is ON in Outreach settings: campaigns run on schedule, but nothing is really sent until you turn it off there.</div>}
      {err && <div className="err" role="alert">{err}</div>}
      {msg && <div className="okbox" role="status">{msg}</div>}
      {!items && !err && [0, 1].map((i) => <div key={i} className="skeleton" style={{ height: 120 }} />)}

      {items && !items.length && (
        <div className="card gc-empty">
          <h3>No daily campaign yet</h3>
          <ol className="gc-steps">
            <li><b>Choose who</b><span className="muted">Groups and, if you like, single people with their name.</span></li>
            <li><b>Write the post</b><span className="muted">A picture with a caption, or text only. Add more posts to change it day by day.</span></li>
            <li><b>Pick the time</b><span className="muted">For example every day at 10:00. You can pause, skip or edit any time.</span></li>
          </ol>
          {canEdit ? <button className="primary" disabled={inst.status !== 'ready'} onClick={() => setMode({ kind: 'edit', c: null, seed: null })}>Create your first campaign</button> : <span className="muted">Ask an operator, admin or owner to create one.</span>}
        </div>
      )}

      {items?.map((c) => {
        const [label, tone] = STATUS[c.status];
        const lost = c.posts.some((p) => p.missing);
        const next = c.nextPost != null ? c.posts[c.nextPost] : null;
        const thumbs = c.posts.slice(0, 3);
        const expanded = open === c.id;
        const d = detail?.id === c.id ? detail : null;
        return (
          <article key={c.id} className={`card gc-card ${c.status}`}>
            <div className="gc-card-top">
              <div className="gc-thumbs" aria-hidden="true">
                {thumbs.map((p, i) => {
                  const a = p.assetId ? images[p.assetId] : null;
                  return <div key={i} className="gc-th">{a ? <Thumb kind="image" label={a.label} src={a.thumbUrl || assetFile(a.id)} /> : <span className="gc-th-t">{p.assetId ? '🖼' : 'Aa'}</span>}</div>;
                })}
                {c.posts.length > 3 && <div className="gc-th gc-th-more">+{c.posts.length - 3}</div>}
              </div>
              <div className="gc-card-main">
                <div className="gc-title"><b>{c.name}</b> <span className={`badge ${tone}`}>{label}</span></div>
                <div className="muted">{scheduleText(c.days, c.sendTime)} <small>({c.timezone})</small>{c.startDate ? ` · from ${c.startDate}` : ''}{c.endDate ? ` · last day ${c.endDate}` : ''}{c.alsoStatus ? ' · also on your Status' : ''}</div>
                <div className="gc-meta">{c.groups} group{c.groups === 1 ? '' : 's'} · {c.people} {c.people === 1 ? 'person' : 'people'} · {c.posts.length} post{c.posts.length === 1 ? '' : 's'}{c.posts.length > 1 ? (c.repeat ? ' (repeating)' : ' (once each)') : ''} · {c.runs} run{c.runs === 1 ? '' : 's'} so far</div>
                {c.status === 'active' && c.nextRunAt && <div className="gc-next"><b>Next:</b> {fmtStamp(c.nextRunAt, c.timezone)}{c.posts.length > 1 && c.nextPost != null ? ` · post ${c.nextPost + 1} of ${c.posts.length}` : ''}{next?.text ? <span className="muted"> · “{next.text.slice(0, 50)}{next.text.length > 50 ? '…' : ''}”</span> : null}</div>}
                {c.status === 'active' && c.nextRunAt && onMyClock(c.nextRunAt, c.timezone) && (
                  <div className="gc-warn">⚠ This campaign runs on <b>{c.timezone}</b> time. On your computer's clock the next send is <b>{onMyClock(c.nextRunAt, c.timezone)}</b>, not {c.sendTime}. If that is not what you want, press Edit and change the time zone.</div>
                )}
                {c.status === 'paused' && <div className="gc-next muted">Paused: nothing is sent until you press Resume (days that pass meanwhile are not made up).</div>}
                {c.status === 'finished' && <div className="gc-next muted">{c.lastNote || 'All posts were sent.'}</div>}
                {lost && <div className="gc-warn">⚠ A picture of this campaign was removed from the media library. Edit the campaign and choose another one, or that run will be skipped.</div>}
                {c.status !== 'finished' && c.lastNote && <div className="gc-warn">⚠ {c.lastNote}</div>}
              </div>
            </div>
            {canEdit && (
              <div className="gc-actions">
                {c.status === 'active' && <button disabled={!!busy} onClick={() => act(c, 'pause', `Paused "${c.name}".`)}>Pause</button>}
                {c.status === 'paused' && <button className="primary" disabled={!!busy} onClick={() => act(c, 'resume', `Resumed "${c.name}".`)}>Resume</button>}
                {c.status !== 'finished' && <button disabled={!!busy} onClick={() => setAsk({ id: c.id, kind: 'run' })}>Send now</button>}
                {c.status === 'active' && <button disabled={!!busy} onClick={() => setAsk({ id: c.id, kind: 'skip' })}>Skip next</button>}
                <button disabled={!!busy} onClick={() => setMode({ kind: 'edit', c, seed: null })}>Edit</button>
                <button className="ghost danger" disabled={!!busy} onClick={() => setAsk({ id: c.id, kind: 'delete' })}>Delete</button>
                <button className="ghost gc-more" aria-expanded={expanded} onClick={() => { setDetail(null); setOpen(expanded ? null : c.id); }}>{expanded ? 'Hide details' : 'Details'}</button>
              </div>
            )}
            {!canEdit && <div className="gc-actions"><button className="ghost" aria-expanded={expanded} onClick={() => { setDetail(null); setOpen(expanded ? null : c.id); }}>{expanded ? 'Hide details' : 'Details'}</button></div>}
            {ask?.id === c.id && (
              <div className="gc-ask" role="alertdialog" aria-label="Please confirm">
                {ask.kind === 'run' && <span>Send {c.nextPost != null ? `post ${c.nextPost + 1}` : 'the next post'} to {c.targets.length} chat{c.targets.length === 1 ? '' : 's'} right now? It uses today's allowance of this number. The schedule stays as it is.</span>}
                {ask.kind === 'skip' && <span>Skip the run of {c.nextRunAt ? fmtStamp(c.nextRunAt, c.timezone) : 'the next time'}? The post stays for the following day.</span>}
                {ask.kind === 'delete' && <span>Delete "{c.name}"? A run that is sending right now is stopped. Past runs stay in History.</span>}
                <span className="row">
                  <button className={ask.kind === 'delete' ? 'danger' : 'primary'} onClick={() => (ask.kind === 'run' ? act(c, 'run-now', 'Started. It appears in History with its progress.') : ask.kind === 'skip' ? act(c, 'skip', 'Skipped. The next run is the one after.') : remove(c))}>{ask.kind === 'run' ? 'Yes, send now' : ask.kind === 'skip' ? 'Yes, skip it' : 'Yes, delete'}</button>
                  <button className="ghost" onClick={() => setAsk(null)}>No</button>
                </span>
              </div>
            )}
            {expanded && (
              <div className="gc-detail">
                <div>
                  <h4>Next sends</h4>
                  {c.status !== 'active' || !c.upcoming.length ? <p className="muted">{c.status === 'active' ? 'No run is left.' : 'Nothing is planned while the campaign is not running.'}</p> : (
                    <ol className="gc-next-list">{c.upcoming.map((u, i) => <li key={i}><span className="gc-when-t">{fmtStamp(u.at, c.timezone)}</span><span className="gc-mini-t">Post {u.post + 1}{c.posts[u.post]?.text ? `: ${c.posts[u.post].text.slice(0, 48)}${c.posts[u.post].text.length > 48 ? '…' : ''}` : ''}</span></li>)}</ol>
                  )}
                </div>
                <div>
                  <h4>Recent runs</h4>
                  {!d && <div className="skeleton" style={{ height: 60 }} />}
                  {d && !d.history?.length && <p className="muted">No run yet.</p>}
                  {d && d.history && d.history.length > 0 && <ul className="gc-runs">{d.history.slice(0, 8).map((r: CRun) => (
                    <li key={r.id}>
                      <span className="gc-when-t">{fmtStamp(r.at, c.timezone)}</span>
                      {r.didNotRun ? <span className="badge warn">did not run</span> : <span className={`badge ${RUN_BADGE[r.status] ?? ''}`}>{r.status}</span>}
                      {!r.didNotRun && <span className="muted">{r.sent} sent · {r.failed} failed · {r.skipped} skipped{r.postIndex != null ? ` · post ${r.postIndex + 1}` : ''}</span>}
                      {r.note && <small className="muted">{r.note}</small>}
                      {r.statusNote && <small className="muted">WhatsApp Status: {r.statusNote}</small>}
                    </li>))}</ul>}
                  <button className="link" onClick={onHistory}>Open History →</button>
                </div>
                <div className="gc-who">
                  <h4>Goes to</h4>
                  <div className="gc-chips">{c.targets.map((t) => <span key={t.chatId} className={`tag${t.kind === 'group' ? '' : ' via'}`}>{t.name}</span>)}</div>
                </div>
              </div>
            )}
          </article>
        );
      })}
    </div>
  );
}
