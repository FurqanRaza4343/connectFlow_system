// Types and small helpers shared by the Chats & groups screens.

export type NumStatus = { id: string; label: string; phone: string; status: string; syncChats: boolean; showAvatars: boolean; syncedAt: string | null; chats: number; groups: number; messages: number; retentionDays: number };
export type Chat = { instanceId: string; chatId: string; kind: 'individual' | 'group'; name: string; lastBody: string; lastDirection: 'in' | 'out' | ''; lastAt: string | null; unread: number; leadId: string | null; aiMuted?: boolean };
export type AiMode = 'off' | 'personal' | 'groups' | 'all';
export type AiGroupsInfo = { total: number; silent: number; silentNames: string[] };
export type AiState = { mode: AiMode; groups?: AiGroupsInfo; groupsAll: boolean; persona?: string; instructions: string; since: string | null; dryRun: boolean; today: Record<string, number>; syncChats: boolean; limits: { perChatHour: number; dailyMax: number; humanQuietMin: number } };
export type AiLogRow = { id: string; chatId: string; chatName: string; kind: string; incoming: string; reply: string; status: 'sent' | 'dry' | 'skipped' | 'failed'; reason: string; at: string };
export type Group = { chatId: string; name: string; members: number | null; isAdmin: boolean | null; announce: boolean | null; lastAt: string | null; detailsAt: string | null; aiMuted?: boolean };
export type Limits = { maxGroups: number; dailyMax: number; gapFloor: number; dryRun: boolean; planDailyMessages: number; statusTextMax: number };
export type Preview = { groups: Array<{ chatId: string; name: string; skip: boolean }>; count: number; gapMin: number; gapMax: number; estimatedMinutes: number; warnings: string[]; dryRun: boolean; remainingToday: number };
export type JobItem = { chatId: string; name: string; status: 'pending' | 'sending' | 'sent' | 'failed' | 'skipped'; error: string; sentAt: string | null };
export type Job = { id: string; instanceId: string; status: 'running' | 'paused' | 'done' | 'cancelled'; note: string; text: string; assetId: string | null; total: number; sent: number; failed: number; skipped: number; gapMin: number; gapMax: number; nextAt: string | null; resumeAt: string | null; createdAt: string; finishedAt: string | null; statusPostId: string | null; statusNote: string; campaignId?: string | null; postIndex?: number | null; items?: JobItem[] };

// ---------------------------------------------------------------- daily campaigns
export type CTarget = { chatId: string; name: string; kind: 'group' | 'individual' };
export type CPost = { text: string; assetId: string | null; missing?: boolean };
export type CUpcoming = { at: string; post: number };
export type CRun = { id: string; at: string; status: string; total: number; sent: number; failed: number; skipped: number; note: string; postIndex: number | null; finishedAt: string | null; didNotRun: boolean; statusNote?: string };
export type Campaign = {
  id: string; name: string; status: 'active' | 'paused' | 'finished'; instanceId: string; instanceLabel: string; posts: CPost[]; targets: CTarget[]; groups: number; people: number;
  sendTime: string; days: number[]; timezone: string; startDate: string | null; endDate: string | null; repeat: boolean; gapMin: number; gapMax: number; alsoStatus: boolean;
  nextPost: number | null; runs: number; nextRunAt: string | null; lastRunAt: string | null; lastNote: string; createdAt: string; upcoming: CUpcoming[]; history?: CRun[];
};
export type CLimits = { maxTargets: number; maxPosts: number; maxCampaigns: number; dailyMax: number; gapFloor: number; dryRun: boolean; timezone: string; captionMax: number; textMax: number; statusTextMax: number };
export type CPreview = { upcoming: CUpcoming[]; timezone: string; warnings: string[]; targets: CTarget[]; perRun: number; budget: { dailyMax: number; sentToday: number; others: number } };
export type CampaignBody = {
  name: string; instanceId: string; posts: Array<{ text: string; assetId: string | null }>; targets: Array<{ chatId: string; phone: string; name: string }>;
  sendTime: string; timezone: string; days: number[]; startDate: string | null; endDate: string | null; repeat: boolean; gapMin: number | null; gapMax: number | null; alsoStatus: boolean;
};

// ---------------------------------------------------------------- time zones: a campaign runs on the clock of ITS zone; the owner must always see what that means on their own clock
export const browserTz = (): string => { try { return Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC'; } catch { return 'UTC'; } };
const FALLBACK_ZONES = ['Asia/Karachi', 'Asia/Dubai', 'Asia/Riyadh', 'Asia/Kolkata', 'Asia/Dhaka', 'Asia/Kabul', 'Asia/Tashkent', 'Europe/London', 'Europe/Istanbul', 'America/New_York', 'America/Chicago', 'America/Los_Angeles', 'Australia/Sydney', 'UTC'];
/** Every zone the browser knows, plus the ones that must be offered (the current one, the computer's). */
export function zoneList(...must: string[]): string[] {
  let all: string[] = [];
  try { all = ((Intl as unknown as { supportedValuesOf?: (k: string) => string[] }).supportedValuesOf?.('timeZone')) ?? []; } catch { /* an old browser */ }
  return [...new Set([...must.filter(Boolean), ...(all.length ? all : FALLBACK_ZONES), 'UTC'])].sort();
}
export const clockIn = (tz: string): string => { try { return new Date().toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit', timeZone: tz }); } catch { return ''; } };
const stamp = (iso: string, tz: string) => { try { return new Date(iso).toLocaleString('en-GB', { weekday: 'short', day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit', timeZone: tz }); } catch { return ''; } };
/** What a campaign moment is on the owner's own clock, '' when that is the same wall time (or the zone is the computer's). */
export const onMyClock = (iso: string, tz: string): string => { const me = browserTz(); if (me === tz) return ''; const a = stamp(iso, tz), b = stamp(iso, me); return a && b && a !== b ? b : ''; };

export const WEEKDAYS =['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'] as const;

/** "Every day at 10:00", "Mon, Wed, Fri at 10:00" ... in plain words. */
export function scheduleText(days: number[], time: string): string {
  const d = [...days].sort();
  const words = d.length === 7 ? 'Every day' : d.join() === '0,1,2,3,4' ? 'Monday to Friday' : d.join() === '5,6' ? 'Saturday and Sunday' : d.map((x) => WEEKDAYS[x]).join(', ');
  return `${words} at ${time}`;
}
