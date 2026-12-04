import { useEffect, useRef, useState } from 'react';
import { api, Me, setWorkspace, Workspace, WorkspaceRow } from '../api';

/** The brand tile: the workspace's own colour (or the app's green) with its first letter, or its logo when it is the active one. */
function Tile({ name, color, logo, size = 32 }: { name: string; color: string | null; logo?: string | null; size?: number }) {
  return (
    <span className="ws-tile" style={{ width: size, height: size, background: logo ? 'transparent' : color || 'var(--brand)', fontSize: Math.round(size * 0.44) }} aria-hidden="true">
      {logo ? <img src={logo} alt="" /> : (name.trim()[0] || '?').toUpperCase()}
    </span>
  );
}

function numbersText(r: WorkspaceRow): string {
  const { total, ready } = r.numbers;
  if (!total) return 'No number yet';
  if (ready === total) return total === 1 ? '1 number connected' : `${total} numbers connected`;
  return total === 1 ? 'Number disconnected' : `${total - ready} of ${total} disconnected`;
}

/** The workspace (brand) switcher at the top of the sidebar. Shown when the user has several workspaces, or may create one (the platform owner). Switching reloads the page on the same
 *  tab, so every screen, cache and poll starts clean in the other brand: nothing of one workspace can stay on screen in another. */
export function WorkspaceSwitcher({ me, go }: { me: Me; go: (hash: string) => void }) {
  const mine: Workspace[] = me.workspaces || [];
  const active = mine.find((w) => w.active) || mine[0];
  const canCreate = !!me.canCreateWorkspace;
  const [open, setOpen] = useState(false);
  const [rows, setRows] = useState<WorkspaceRow[] | null>(null);
  const [adding, setAdding] = useState(false);
  const [name, setName] = useState('');
  const [busy, setBusy] = useState('');
  const [err, setErr] = useState('');
  const box = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    api<{ items: WorkspaceRow[] }>('/api/workspaces').then((r) => setRows(r.items)).catch(() => setRows(null));
    const out = (e: MouseEvent) => { if (box.current && !box.current.contains(e.target as Node)) setOpen(false); };
    const esc = (e: KeyboardEvent) => { if (e.key === 'Escape') setOpen(false); };
    document.addEventListener('mousedown', out);
    document.addEventListener('keydown', esc);
    return () => { document.removeEventListener('mousedown', out); document.removeEventListener('keydown', esc); };
  }, [open]);

  if (!active || (mine.length <= 1 && !canCreate)) return null;
  const logo = me.tenant?.brand.logo || null;

  const pick = async (id: string) => {
    if (id === active.id) { setOpen(false); return; }
    setErr(''); setBusy(id);
    try { await api('/api/workspaces/switch', 'POST', { tenantId: id }); setWorkspace(id); location.reload(); }
    catch (e: any) { setErr(e.message); setBusy(''); }
  };
  const create = async () => {
    if (name.trim().length < 2) { setErr('Give the workspace a name'); return; }
    setErr(''); setBusy('new');
    try { await api('/api/workspaces', 'POST', { name: name.trim() }); location.hash = 'overview'; location.reload(); }
    catch (e: any) { setErr(e.message); setBusy(''); }
  };

  const list: Array<WorkspaceRow | Workspace> = rows || mine;
  return (
    <div className="ws" ref={box}>
      <button className="ws-btn" aria-haspopup="menu" aria-expanded={open} onClick={() => setOpen((v) => !v)} title="Switch workspace">
        <Tile name={active.name} color={active.color} logo={logo} />
        <span className="ws-name"><b>{active.name}</b><small>{me.tenant?.plan.name} · {active.role}</small></span>
        <svg className="ws-caret" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round"><path d="M7 10l5 5 5-5" /></svg>
      </button>
      {open && (
        <div className="ws-menu" role="menu">
          <div className="ws-head">Your workspaces</div>
          {list.map((w) => {
            const r = 'numbers' in w ? (w as WorkspaceRow) : null;
            return (
              <button key={w.id} role="menuitem" className={`ws-item${w.active ? ' on' : ''}`} disabled={!!busy} onClick={() => pick(w.id)}>
                <Tile name={w.name} color={w.color} logo={w.active ? logo : null} size={30} />
                <span className="ws-name"><b>{w.name}</b><small>{r ? numbersText(r) : w.role}{w.suspended ? ' · suspended' : ''}</small></span>
                {r && r.unread > 0 && !w.active && <span className="ws-unread" title="Unread notifications">{r.unread > 99 ? '99+' : r.unread}</span>}
                {w.active ? <svg className="ws-tick" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round"><path d="M5 12l5 5 9-10" /></svg> : busy === w.id ? <small>…</small> : null}
              </button>
            );
          })}
          {err && <div className="ws-err">{err}</div>}
          <div className="ws-foot">
            <button className="ws-link" onClick={() => { setOpen(false); go('numbers'); }}>Manage numbers of {active.name}</button>
            {canCreate && !adding && <button className="ws-link" onClick={() => setAdding(true)}>+ New workspace</button>}
            {canCreate && adding && (
              <div className="ws-new">
                <input autoFocus value={name} maxLength={120} placeholder="Brand name" aria-label="New workspace name" onChange={(e) => setName(e.target.value)} onKeyDown={(e) => { if (e.key === 'Enter') void create(); }} />
                <button className="primary" disabled={busy === 'new'} onClick={create}>{busy === 'new' ? 'Creating…' : 'Create'}</button>
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
