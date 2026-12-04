// History of the group sends (one-off and from campaigns), with progress and a pause / cancel control.
import { useCallback, useEffect, useState } from 'react';
import { api } from '../../api';
import { usePoll } from '../util';
import { when } from '../chatparts';
import type { Job, NumStatus } from './types';

export function SendsView({ inst, canEdit, onOpenCampaigns }: { inst: NumStatus; canEdit: boolean; onOpenCampaigns: () => void }) {
  const [jobs, setJobs] = useState<Job[] | null>(null);
  const [names, setNames] = useState<Record<string, string>>({});       // campaign id -> name (a run from a campaign says which one)
  useEffect(() => { api<{ items: Array<{ id: string; name: string }> }>(`/api/group-campaigns?instance_id=${inst.id}`).then((r) => setNames(Object.fromEntries(r.items.map((c) => [c.id, c.name])))).catch(() => { /* names are optional */ }); }, [inst.id]);
  const [open, setOpen] = useState<string | null>(null);
  const [detail, setDetail] = useState<Job | null>(null);
  const [err, setErr] = useState('');
  const load = useCallback(() => { api<Job[]>(`/api/group-sends?instance_id=${inst.id}`).then((r) => { setJobs(r); setErr(''); }).catch((e) => setErr(e.message)); }, [inst.id]);
  usePoll(load, 5000, [inst.id]);
  const loadDetail = useCallback(() => { if (open) api<Job>(`/api/group-sends/${open}`).then(setDetail).catch(() => { /* ignore */ }); }, [open]);
  usePoll(loadDetail, 5000, [open]);
  const act = async (id: string, action: 'pause' | 'resume' | 'cancel') => { setErr(''); try { await api(`/api/group-sends/${id}/${action}`, 'POST'); load(); loadDetail(); } catch (e: any) { setErr(e.message); } };

  return (
    <div>
      {err && <div className="err">{err}</div>}
      {!jobs && <div className="skeleton" style={{ height: 100 }} />}
      {jobs && !jobs.length && <div className="card gc-empty"><h3>Nothing sent yet</h3><p className="muted">Every message to groups and people shows up here with its progress: the ones you send yourself and the ones your daily campaigns send.</p><button onClick={onOpenCampaigns}>Open daily campaigns</button></div>}
      {jobs?.map((j) => {
        const done = j.sent + j.failed + j.skipped;
        const pct = j.total ? Math.round((done / j.total) * 100) : 0;
        const camp = j.campaignId ? names[j.campaignId] || 'a deleted campaign' : '';
        const missed = !!j.campaignId && j.total === 0;
        return (
          <div key={j.id} className="card" style={{ marginBottom: 10 }}>
            <div className="row between" style={{ gap: 10, flexWrap: 'wrap' }}>
              <div>{missed ? <b>Missed run</b> : <b>{j.total} chat{j.total === 1 ? '' : 's'}</b>} {camp && <span className="gc-tag" title="Sent by a daily campaign">{camp}{j.postIndex != null ? ` · post ${j.postIndex + 1}` : ''}</span>} {missed ? <span className="badge warn">did not run</span> : <span className={`badge ${j.status === 'done' ? 'ok' : j.status === 'cancelled' ? 'bad' : j.status === 'paused' ? 'warn' : 'ok'}`}>{j.status}</span>} <span className="muted">{when(j.createdAt)}</span></div>
              <div className="row" style={{ gap: 8 }}>
                {canEdit && j.status === 'running' && <button onClick={() => act(j.id, 'pause')}>Pause</button>}
                {canEdit && j.status === 'paused' && <button className="primary" onClick={() => act(j.id, 'resume')}>Resume</button>}
                {canEdit && (j.status === 'running' || j.status === 'paused') && <button className="danger" onClick={() => act(j.id, 'cancel')}>Cancel</button>}
                {!missed && <button className="ghost" onClick={() => { setDetail(null); setOpen(open === j.id ? null : j.id); }}>{open === j.id ? 'Hide' : 'Details'}</button>}
              </div>
            </div>
            {!missed && <div className="muted" style={{ margin: '6px 0' }}>{j.text ? j.text.slice(0, 140) : '(picture only)'}{j.assetId ? ' · with picture' : ''}</div>}
            {!missed && <div style={{ background: 'var(--line)', borderRadius: 6, height: 8, overflow: 'hidden' }}><div style={{ width: `${pct}%`, height: '100%', background: 'var(--brand)' }} /></div>}
            {!missed && <div className="muted" style={{ fontSize: 12.5, marginTop: 4 }}>{j.sent} sent · {j.failed} failed · {j.skipped} skipped · {j.total - done} waiting{j.status === 'running' && j.nextAt ? ` · next in about ${Math.max(0, Math.round((new Date(j.nextAt).getTime() - Date.now()) / 1000))} s` : ''}</div>}
            {j.statusNote && <div className="okbox" style={{ marginTop: 6 }}>WhatsApp Status: {j.statusNote}</div>}
            {j.note && <div className="err" style={{ marginTop: 6 }}>{j.note}{j.status === 'paused' && j.resumeAt ? ` (resumes ${when(j.resumeAt)})` : ''}</div>}
            {open === j.id && detail?.id === j.id && (
              <table style={{ width: '100%', marginTop: 8 }}><tbody>
                {detail.items?.map((i) => <tr key={i.chatId}><td style={{ textAlign: 'left' }}>{i.name}</td><td><span className={`badge ${i.status === 'sent' ? 'ok' : i.status === 'failed' ? 'bad' : i.status === 'skipped' ? 'warn' : ''}`}>{i.status}</span></td><td className="muted" style={{ textAlign: 'left' }}>{i.error || (i.sentAt ? when(i.sentAt) : '')}</td></tr>)}
              </tbody></table>
            )}
          </div>
        );
      })}
    </div>
  );
}
