// A small AG-UI client (https://docs.ag-ui.com): posts a RunAgentInput, reads the Server-Sent Events of the answer and turns them into messages + state.
import { apiUrl, CREDENTIALS, workspaceHeaders } from '../../api';
import type { Post } from './shared';

export type AgToolCall = { id: string; type: 'function'; function: { name: string; arguments: string } };
export type AgMessage = { id: string; role: 'user' | 'assistant' | 'tool'; content?: string; toolCalls?: AgToolCall[]; toolCallId?: string };
export type AgEvent = { type: string; [k: string]: any };
export type AgPostCard = Pick<Post, 'id' | 'kind' | 'state' | 'headline' | 'sub' | 'caption' | 'hasImage' | 'hasBg' | 'scheduledAt' | 'template'>;
export type AgCandidate = { id: string; title: string; prompt: string; thumb: string; credit?: string; license?: string; source?: string; page?: string };
export type AgState = {
  posts: AgPostCard[]; candidates: AgCandidate[]; campaigns: Array<{ id: string; name: string; state: string }>; company?: string; hasLogo?: boolean; creditsLeft?: number; videosAllowed?: boolean; videoEditing?: boolean;
};
export type AgChat = { messages: AgMessage[]; state: AgState; running: boolean; error: string; needsSetup: boolean };

export const emptyChat = (): AgChat => ({ messages: [], state: { posts: [], candidates: [], campaigns: [] }, running: false, error: '', needsSetup: false });
export const newId = () => (crypto.randomUUID ? crypto.randomUUID().replace(/-/g, '').slice(0, 16) : Math.random().toString(36).slice(2, 18));

/** One AG-UI event applied to the conversation (pure): text and tool calls become messages exactly as the protocol describes. */
export function applyEvent(c: AgChat, e: AgEvent): AgChat {
  const msgs: AgMessage[] = c.messages.map((m) => (m.toolCalls ? { ...m, toolCalls: m.toolCalls.map((t) => ({ ...t, function: { ...t.function } })) } : { ...m }));
  const find = (id: string) => msgs.find((m) => m.id === id);
  switch (e.type) {
    case 'RUN_STARTED': return { ...c, running: true, error: '' };
    case 'TEXT_MESSAGE_START': if (!find(e.messageId)) msgs.push({ id: e.messageId, role: 'assistant', content: '' }); return { ...c, messages: msgs };
    case 'TEXT_MESSAGE_CONTENT': { const m = find(e.messageId); if (m) m.content = (m.content ?? '') + e.delta; return { ...c, messages: msgs }; }
    case 'TOOL_CALL_START': {
      let m = find(e.parentMessageId);
      if (!m) { m = { id: e.parentMessageId || newId(), role: 'assistant', content: '' }; msgs.push(m); }
      (m.toolCalls ??= []).push({ id: e.toolCallId, type: 'function', function: { name: e.toolCallName, arguments: '' } });
      return { ...c, messages: msgs };
    }
    case 'TOOL_CALL_ARGS': { for (const m of msgs) for (const t of m.toolCalls ?? []) if (t.id === e.toolCallId) t.function.arguments += e.delta; return { ...c, messages: msgs }; }
    case 'TOOL_CALL_RESULT': msgs.push({ id: e.messageId, role: 'tool', toolCallId: e.toolCallId, content: e.content }); return { ...c, messages: msgs };
    case 'STATE_SNAPSHOT': return { ...c, state: { posts: [], candidates: [], campaigns: [], ...e.snapshot } };
    case 'CUSTOM': return e.name === 'needs_setup' ? { ...c, needsSetup: true } : c;
    case 'RUN_ERROR': return { ...c, running: false, error: String(e.message || 'The agent stopped.') };
    case 'RUN_FINISHED': return { ...c, running: false };
    default: return c;                                                        // unknown events are tolerated (the protocol allows new ones)
  }
}

/** POST a run and call onEvent for every AG-UI event until the stream ends. Throws when the request itself is refused. */
export async function runAgent(opts: { threadId: string; messages: AgMessage[]; state: AgState; signal?: AbortSignal; onEvent: (e: AgEvent) => void }): Promise<void> {
  const res = await fetch(apiUrl('/api/status/agent/run'), {
    method: 'POST', credentials: CREDENTIALS, signal: opts.signal,
    headers: { 'Content-Type': 'application/json', Accept: 'text/event-stream', 'X-Requested-With': 'ConnectFlow', ...workspaceHeaders() },
    body: JSON.stringify({ threadId: opts.threadId, runId: newId(), state: { posts: opts.state.posts }, messages: opts.messages, tools: [], context: [], forwardedProps: {} }),
  });
  if (!res.ok || !res.body) {
    const j = await res.json().catch(() => ({}));
    const d = (j as any).detail;
    throw new Error(typeof d === 'string' ? d : Array.isArray(d) ? d.map((x: any) => x.msg).join(', ') : `Error ${res.status}`);
  }
  const reader = res.body.getReader();
  const dec = new TextDecoder();
  let buf = '';
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    buf += dec.decode(value, { stream: true }).replace(/\r\n/g, '\n');
    let i: number;
    while ((i = buf.indexOf('\n\n')) >= 0) {
      const block = buf.slice(0, i);
      buf = buf.slice(i + 2);
      const data = block.split('\n').filter((l) => l.startsWith('data:')).map((l) => l.slice(5).trimStart()).join('\n');
      if (data) { try { opts.onEvent(JSON.parse(data)); } catch { /* a broken event is skipped */ } }
    }
  }
}
