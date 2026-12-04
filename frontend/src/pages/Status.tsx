import { useCallback, useEffect, useRef, useState } from 'react';
import { api, Me } from '../api';
import '../status.css';
import { AgentChat } from '../components/status/AgentChat';
import { Brand } from '../components/status/Brand';
import { Composer } from '../components/status/Composer';
import { Planner } from '../components/status/Planner';
import { Posts, usePostOps } from '../components/status/Posts';
import { canEditRole, errText, Post, Seed, StatusData } from '../components/status/shared';

type StatusTab = 'agent' | 'create' | 'planner' | 'brand' | 'posts';
const TABS: Array<[StatusTab, string]> = [['agent', '✦ AI Agent'], ['create', 'Create'], ['planner', 'Planner'], ['brand', 'Brand kit & Autopilot'], ['posts', 'Posts']];

/** WhatsApp Status: create a post, plan a campaign, set the brand kit and autopilot, and see every post. */
export function Status({ me, go }: { me: Me; go: (hash: string) => void }) {
  const [data, setData] = useState<StatusData | null>(null);
  const [err, setErr] = useState('');
  const [tab, setTab] = useState<StatusTab>('agent');
  const [seed, setSeed] = useState<Seed>(null);
  const [seedKey, setSeedKey] = useState(0);
  const [presetWhen, setPresetWhen] = useState('');   // a calendar day the owner clicked "+" on: "YYYY-MM-DDT10:00"
  const [flash, setFlash] = useState<{ text: string; kind: 'ok' | 'bad' } | null>(null);
  const flashTimer = useRef<ReturnType<typeof setTimeout>>();
  const canEdit = canEditRole(me.role);
  const canProfile = ['owner', 'admin'].includes(me.role);
  const [useBusy, setUseBusy] = useState(false);

  const reload = useCallback(() => { api<StatusData>('/api/status').then((d) => { setData(d); setErr(''); }).catch((e) => setErr(errText(e))); }, []);
  useEffect(() => { reload(); }, [reload]);
  useEffect(() => () => clearTimeout(flashTimer.current), []);
  // The Posts tab refreshes itself every 15 s (a scheduled post turns "posted" while you look); the timer dies with the tab.
  useEffect(() => {
    if (tab !== 'posts') return;
    const t = setInterval(reload, 15000);
    return () => clearInterval(t);
  }, [tab, reload]);

  const notify = useCallback((text: string, kind: 'ok' | 'bad' = 'ok') => {
    setFlash({ text, kind });
    clearTimeout(flashTimer.current);
    flashTimer.current = setTimeout(() => setFlash(null), kind === 'bad' ? 9000 : 4500);
  }, []);
  const ops = usePostOps(data?.capabilities ?? { renderer: true, aiImages: false, templates: [], plan: { postsPerDay: 1, autopilot: false, campaigns: false, creditsPerMonth: 0, videos: false }, creativity: { available: false, creditsBudget: 0, creditsPlan: 0, creditsUsed: 0, creditsLeft: 0, imagesLeftMonth: 0, imagesLeftToday: 0, videosAllowed: false, imageCredits: 150, videoCredits: 1000 }, dryRun: true, timezone: 'UTC', numbers: [], numberReady: true, audience: 0, contactsFound: 0, fake: false }, notify, reload);

  const useContacts = async () => {
    setUseBusy(true);
    try {
      await api('/api/status/profile', 'PUT', { use_contacts: true });
      const r = await api<{ found: number; used: number }>('/api/status/contacts/refresh', 'POST');
      notify(r.found ? `Your Status will now be shown to ${r.used} of your ${r.found} WhatsApp contacts.` : 'No contacts were found on this number.', r.found ? 'ok' : 'bad');
      reload();
    } catch (e) { notify(errText(e), 'bad'); } finally { setUseBusy(false); }
  };
  const load = (p: Post, repost: boolean) => { setSeed({ post: p, repost }); setPresetWhen(''); setSeedKey((k) => k + 1); setTab('create'); window.scrollTo({ top: 0, behavior: 'smooth' }); };
  const addAt = (date: string) => { setSeed(null); setPresetWhen(`${date}T10:00`); setSeedKey((k) => k + 1); setTab('create'); window.scrollTo({ top: 0, behavior: 'smooth' }); };
  const composerDone = () => { setSeed(null); setPresetWhen(''); setSeedKey((k) => k + 1); reload(); };

  if (!data) return <section><h2>WhatsApp Status</h2>{err ? <div className="err">{err} <button onClick={reload}>Try again</button></div> : <div className="skeleton" style={{ height: 160 }} />}</section>;
  const cap = data.capabilities;

  return (
    <section className="st">
      <h2>WhatsApp Status</h2>
      <div className="st-banners">
        {cap.dryRun && (
          <div className="st-note amber">
            <b>Dry run is ON.</b> Posts are only simulated and nothing reaches WhatsApp. This is the workspace's Outreach “dry run” switch (it also stops outreach messages): turn it off in <button type="button" className="link" onClick={() => go('outreach/setup')}>Outreach settings</button> when you are ready.
          </div>
        )}
        {!cap.numberReady && (
          <div className="st-note red">No WhatsApp number is connected, so nothing can be posted yet. <button type="button" className="link" onClick={() => go('numbers')}>Connect a number</button></div>
        )}
        {cap.numberReady && cap.audience === 0 && (
          <div className="st-note amber">
            <b>Nobody can see a Status yet.</b> A Status is only seen by people on its audience list: leads you contacted or who replied, numbers you add by hand (Brand kit &amp; Autopilot tab), or your own WhatsApp contacts.
            {canProfile && <div className="st-gap"><button type="button" className="primary" disabled={useBusy} onClick={useContacts}>{useBusy ? 'Reading your contacts…' : 'Use my WhatsApp contacts'}</button> <small className="muted">The same people who normally see your WhatsApp Status (up to 256, the ones you talk to most first). You can switch it off again in Brand kit &amp; Autopilot.</small></div>}
          </div>
        )}
        {!cap.renderer && <div className="st-note amber">The picture renderer is not available right now, so posts go out as <b>text statuses</b>.</div>}
        <div className="st-note">
          <b>Who sees a Status?</b> Only people who have your WhatsApp number saved in their contacts ({cap.audience} right now). It stays for 24 hours. WhatsApp does not tell us who viewed it: look at <b>Status → My status</b> on the phone. Keep to 1 to 3 posts a day.
          <small className="muted"> Your plan: up to {cap.plan.postsPerDay} posts a day · Autopilot {cap.plan.autopilot ? 'included' : 'not included'} · Campaigns {cap.plan.campaigns ? 'included' : 'not included'}.</small>
        </div>
      </div>
      {flash && <div className={`st-toast ${flash.kind}`} role="status" onClick={() => setFlash(null)}>{flash.text}</div>}

      <div className="subtabs" role="tablist">
        {TABS.map(([id, label]) => <button key={id} role="tab" aria-selected={tab === id} className={tab === id ? 'on' : ''} onClick={() => setTab(id)}>{label}</button>)}
      </div>

      {/* the agent stays mounted (only hidden) so a conversation, a running video and a pending plan card survive a visit to another tab */}
      <div hidden={tab !== 'agent'}><AgentChat data={data} canEdit={canEdit} notify={notify} presetWhen={presetWhen} onOpen={(p) => load(p, false)} /></div>
      {tab === 'create' && <Composer key={seedKey} data={data} canEdit={canEdit} seed={seed} notify={notify} onDone={composerDone} onOpen={(p) => load(p, false)} presetWhen={presetWhen} />}
      {tab === 'planner' && <Planner data={data} canEdit={canEdit} notify={notify} reloadData={reload} onEdit={(p) => load(p, false)} onRepost={(p) => load(p, true)} onAddAt={addAt} />}
      {tab === 'brand' && <Brand key={JSON.stringify(data.profile)} data={data} canSave={canProfile} notify={notify} onSaved={reload} goBilling={() => go('billing')} />}
      {tab === 'posts' && <Posts posts={data.posts} cap={cap} canEdit={canEdit} ops={ops} onEdit={(p) => load(p, false)} onRepost={(p) => load(p, true)} />}
    </section>
  );
}
