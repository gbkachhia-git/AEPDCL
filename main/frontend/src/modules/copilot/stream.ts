import { API_BASE } from '@/lib/config';
import { useAuth } from '@/stores/auth';
import type { AssistantPayload, LiveState } from './types';

export type SseEvent = { event: string; data: any };

/** Incremental Server-Sent-Events parser: feed chunks of text, get back complete events (partial trailing event is kept). */
export class SseParser {
  private buf = '';
  push(chunk: string): SseEvent[] {
    this.buf += chunk;
    const out: SseEvent[] = [];
    let idx: number;
    // events are separated by a blank line (\n\n); tolerate \r\n
    this.buf = this.buf.replace(/\r\n/g, '\n');
    while ((idx = this.buf.indexOf('\n\n')) >= 0) {
      const raw = this.buf.slice(0, idx);
      this.buf = this.buf.slice(idx + 2);
      let event = 'message';
      const data: string[] = [];
      for (const line of raw.split('\n')) {
        if (line.startsWith(':')) continue; // comment / heartbeat
        if (line.startsWith('event:')) event = line.slice(6).trim();
        else if (line.startsWith('data:')) data.push(line.slice(5).replace(/^ /, ''));
      }
      if (!data.length) continue;
      try {
        out.push({ event, data: JSON.parse(data.join('\n')) });
      } catch {
        /* ignore malformed frame */
      }
    }
    return out;
  }
}

export interface StreamHandlers {
  onMeta?: (m: { session_id: string; user_message_id?: number }) => void;
  onLive?: (patch: (s: LiveState) => LiveState) => void;
  onDone: (p: AssistantPayload) => void;
  onError: (message: string, status?: number) => void;
}

/** Reducer for live (pre-`done`) events: tool progress, agent steps, relayed status text. Pure — unit-tested. */
export function applyLiveEvent(s: LiveState, ev: SseEvent): LiveState {
  const d = ev.data ?? {};
  switch (ev.event) {
    case 'status':
      return { ...s, status: String(d.text ?? '') };
    case 'tool': {
      const tools = s.tools.filter((t) => !(t.tool === d.tool && t.status === 'running'));
      tools.push({ tool: d.tool, status: d.status, summary: d.summary, duration_ms: d.duration_ms });
      return { ...s, tools };
    }
    case 'agent_run':
      return { ...s, runId: d.run_id };
    case 'agent_step': {
      // a step is relayed again when its status changes (running -> ok): replace in place, keep order by seq
      const i = s.steps.findIndex((x) => x.seq === d.step?.seq);
      if (i >= 0) return { ...s, steps: s.steps.map((x, k) => (k === i ? d.step : x)) };
      return { ...s, steps: [...s.steps, d.step].sort((a, b) => a.seq - b.seq) };
    }
    case 'delta':
      return { ...s, text: s.text + String(d.text ?? '') };
    default:
      return s;
  }
}

/** POST /copilot/chat with `stream:true` and relay SSE events. Resolves when the stream ends; abort with the signal. */
export async function streamChat(body: { message: string; session_id?: string | null }, h: StreamHandlers, signal?: AbortSignal): Promise<void> {
  const call = (token: string | null) =>
    fetch(`${API_BASE}/copilot/chat`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Accept: 'text/event-stream', ...(token ? { Authorization: `Bearer ${token}` } : {}) },
      body: JSON.stringify({ ...body, stream: true }),
      signal,
    });
  let res = await call(useAuth.getState().accessToken);
  if (res.status === 401) {
    const fresh = await useAuth.getState().refresh();
    if (fresh) res = await call(fresh);
  }
  if (!res.ok || !res.body) {
    let msg = `Request failed (${res.status})`;
    try {
      const j = await res.json();
      msg = j?.error?.message ?? msg;
    } catch {
      /* not json */
    }
    h.onError(msg, res.status);
    return;
  }
  const reader = res.body.getReader();
  const dec = new TextDecoder();
  const p = new SseParser();
  let finished = false;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    for (const ev of p.push(dec.decode(value, { stream: true }))) {
      if (ev.event === 'meta') h.onMeta?.(ev.data);
      else if (ev.event === 'done') {
        finished = true;
        h.onDone(ev.data as AssistantPayload);
      } else if (ev.event === 'error') {
        finished = true;
        h.onError(ev.data?.message ?? 'The Copilot failed', ev.data?.status);
      } else h.onLive?.((s) => applyLiveEvent(s, ev));
    }
  }
  if (!finished) h.onError('The connection closed before the answer was complete.');
}
