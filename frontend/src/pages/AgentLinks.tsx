import { useEffect, useState } from 'react';
import { api, apiUrl } from '../api';
import { Logo } from '../components/Logo';

/** What the server shows next to the summary for steps that spend credits or reach people: the exact plan, price and chats the approval is bound to. */
type Details = { title?: string; credits?: number; creditsLeft?: number; postId?: string; facts?: string[][]; sections?: Array<{ heading: string; items: string[] }>; warnings?: string[] };
type Approval = { action: string; summary: string; details?: Details | null; status: string; workspace: string; expiresAt: string; canDecide: boolean; needsRole: string };

const TITLE: Record<string, string> = { go_live: 'Go live: start sending real messages', plan_switch: 'Change your plan (charges your card)', delete_number: 'Delete a WhatsApp number', status_autopilot: 'Status autopilot: post to your Status without review', chat_ai_on: 'Let the AI answer your chats by itself',
  status_pictures: 'Make AI pictures (uses your AI credits)', status_video: 'Make a story video (uses your AI credits)', status_publish: 'Send a post to your Status and/or groups' };

/** #approve?c=...  the page behind the link an AI app gives you when a step needs your own decision (going live, paying, deleting). The user must be signed in (App.tsx). */
export function ApprovePage({ token, onClose }: { token: string; onClose: () => void }) {
  const [a, setA] = useState<Approval | null>(null);
  const [err, setErr] = useState('');
  const [done, setDone] = useState('');
  const [busy, setBusy] = useState(false);
  useEffect(() => { api<Approval>(`/api/agent/approvals/${encodeURIComponent(token)}`).then(setA).catch((e: any) => setErr(e.message)); }, [token]);
  const decide = async (approve: boolean) => {
    setBusy(true); setErr('');
    try { const r = await api<{ status: string }>(`/api/agent/approvals/${encodeURIComponent(token)}/decide`, 'POST', { approve }); setDone(r.status); }
    catch (e: any) { setErr(e.message); } finally { setBusy(false); }
  };
  return (
    <div className="center cx-center">
      <div className="card cx-card stack">
        <Logo size={30} />
        <h1>{a ? TITLE[a.action] || 'Approve an action' : 'Approval'}</h1>
        {err && <div className="err">{err}</div>}
        {!a && !err && <div className="skeleton" style={{ height: 100 }} />}
        {a && !done && (
          <>
            <p className="muted">Your AI app asked to do this in <b>{a.workspace}</b>:</p>
            <div className="st-note blue">{a.summary}</div>
            {a.details && <DetailsView d={a.details} />}
            {a.status !== 'pending' && <div className="err">This request is {a.status}. Ask your AI app to start again.</div>}
            {a.status === 'pending' && !a.canDecide && <div className="err">Only the workspace {a.needsRole} can approve this.</div>}
            {a.status === 'pending' && a.canDecide && (
              <div className="row" style={{ gap: 10 }}>
                <button className="primary" disabled={busy} onClick={() => decide(true)}>Approve</button>
                <button className="ghost" disabled={busy} onClick={() => decide(false)}>Don't allow</button>
              </div>
            )}
            <p className="muted st-small">The link works once and expires 15 minutes after it was made. Nothing happens until you press Approve and your AI app repeats its request.</p>
          </>
        )}
        {done && <div className="okbox">{done === 'approved' ? 'Approved. Go back to your AI app and tell it to continue.' : 'Declined. Nothing was changed.'}</div>}
        {(done || (err && !a)) && <button className="ghost" onClick={onClose}>Open my dashboard</button>}
      </div>
    </div>
  );
}

type QrState = { status: string; qr: string | null; phone: string; label: string };

/** #qr?t=...  the page the AI app's QR link opens: no login (the link itself is the secret, 5 minutes). WhatsApp changes the code about every 20 seconds, so it polls. */
export function QrLinkPage({ token }: { token: string }) {
  const [s, setS] = useState<QrState | null>(null);
  const [err, setErr] = useState('');
  useEffect(() => {
    let stop = false;
    const t = setInterval(() => tick(), 3000);
    const tick = () => api<QrState>(`/api/qr-page/${encodeURIComponent(token)}`)
      .then((r) => { if (!stop) { setS(r); setErr(''); } })
      .catch((e: any) => { if (stop) return; setErr(e.message); if (e.status === 404) { setS(null); clearInterval(t); } });   // expired link: stop asking
    tick();
    return () => { stop = true; clearInterval(t); };
  }, [token]);
  return (
    <div className="center cx-center">
      <div className="card cx-card stack" style={{ textAlign: 'center' }}>
        <Logo size={30} />
        <h1>Link your WhatsApp</h1>
        {err && <div className="err">{err}</div>}
        {s?.status === 'ready' ? (
          <div className="okbox">Connected{s.phone ? ` (+${s.phone})` : ''}. You can close this page and go back to your AI app.</div>
        ) : s?.qr ? (
          <>
            <img alt="WhatsApp QR code" src={s.qr} style={{ width: 280, maxWidth: '100%', margin: '0 auto', background: '#fff', padding: 8, borderRadius: 12 }} />
            <p className="muted">On your phone: WhatsApp &rarr; Settings &rarr; Linked devices &rarr; Link a device, then scan this code. It refreshes by itself.</p>
          </>
        ) : !err ? (
          <p className="muted">{s ? 'Getting the QR code ready…' : 'Loading…'}</p>
        ) : null}
        {s && s.label && <small className="muted">Number: {s.label}</small>}
      </div>
    </div>
  );
}


/** The structured part of an approval: facts, the price, the scenes / chats, warnings. Everything here comes from the server (it is what the approval is bound to), as plain text. */
function DetailsView({ d }: { d: Details }) {
  return (
    <div className="stack" style={{ gap: 10 }}>
      {d.title && <b>{d.title}</b>}
      {d.postId && <div className="ag-thumb" style={{ width: 90, height: 160 }}><img src={apiUrl(`/api/status/posts/${encodeURIComponent(d.postId)}/image`)} alt="The post that will be sent" onError={(e) => { (e.target as HTMLImageElement).style.display = 'none'; }} /></div>}
      {d.facts && d.facts.length > 0 && (
        <table className="cx-facts"><tbody>{d.facts.map(([k, v], i) => <tr key={i}><th style={{ textAlign: 'left', verticalAlign: 'top', paddingRight: 12, whiteSpace: 'nowrap' }}>{k}</th><td>{v}</td></tr>)}</tbody></table>
      )}
      {typeof d.credits === 'number' && d.credits > 0 && <div className="st-note amber"><b>About {d.credits} AI credits</b>{typeof d.creditsLeft === 'number' ? ` of the ${d.creditsLeft} left this month` : ''}. They are used when the job runs, once you approve.</div>}
      {(d.sections ?? []).map((sec, i) => (
        <div key={i} className="stack" style={{ gap: 4 }}>
          <b>{sec.heading}</b>
          <ul style={{ margin: 0, paddingLeft: 18 }}>{sec.items.map((it, j) => <li key={j} style={{ overflowWrap: 'anywhere' }}>{it}</li>)}</ul>
        </div>
      ))}
      {(d.warnings ?? []).map((w, i) => <div key={i} className="st-note amber">{w}</div>)}
    </div>
  );
}
