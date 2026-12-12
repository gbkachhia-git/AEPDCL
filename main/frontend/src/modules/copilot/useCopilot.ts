import { useCallback, useEffect, useRef, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { api, errorMessage } from '@/lib/http';
import { streamChat } from './stream';
import type { AssistantPayload, LiveState, UiMessage } from './types';

const emptyLive = (): LiveState => ({ tools: [], steps: [], text: '' });
let seq = 0;
const uid = () => `m${Date.now()}-${seq++}`;

interface ServerMessage {
  id: number;
  role: 'user' | 'assistant' | 'system' | 'tool';
  content: string | null;
  payload?: AssistantPayload | null;
}

/** Map persisted chat messages to UI messages (system/tool rows are not shown). */
export function fromServer(msgs: ServerMessage[]): UiMessage[] {
  return msgs
    .filter((m) => m.role === 'user' || m.role === 'assistant')
    .map((m) => ({
      key: `s${m.id}`,
      id: m.id,
      role: m.role as 'user' | 'assistant',
      content: m.content ?? '',
      payload: m.role === 'assistant' && m.payload ? { ...m.payload, message_id: m.id } : undefined,
    }));
}

/**
 * Conversation state machine: loads a stored session, sends a message over the SSE stream, shows live progress
 * (tool calls, agent steps, partial text) in a pending assistant message and swaps in the final payload on `done`.
 */
export function useCopilot(sessionId: string | null, setSessionId: (id: string | null) => void) {
  const [messages, setMessages] = useState<UiMessage[]>([]);
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(false);
  const abortRef = useRef<AbortController | null>(null);
  const skipLoad = useRef<string | null>(null);
  const qc = useQueryClient();

  // load a stored conversation (but not the one we just created while streaming — it would wipe the live message)
  useEffect(() => {
    if (!sessionId) {
      setMessages([]);
      return;
    }
    if (skipLoad.current === sessionId) {
      skipLoad.current = null;
      return;
    }
    let cancelled = false;
    setLoading(true);
    api
      .get(`/copilot/sessions/${sessionId}`)
      .then((r) => !cancelled && setMessages(fromServer(r.data.messages)))
      .catch(() => !cancelled && setMessages([]))
      .finally(() => !cancelled && setLoading(false));
    return () => {
      cancelled = true;
    };
  }, [sessionId]);

  const send = useCallback(
    async (text: string) => {
      const q = text.trim();
      if (!q || busy) return;
      const aKey = uid();
      setMessages((m) => [...m, { key: uid(), role: 'user', content: q }, { key: aKey, role: 'assistant', content: q, pending: true, live: { ...emptyLive(), status: 'Sending…' } }]);
      setBusy(true);
      const ac = new AbortController();
      abortRef.current = ac;
      const patch = (fn: (m: UiMessage) => UiMessage) => setMessages((ms) => ms.map((x) => (x.key === aKey ? fn(x) : x)));
      try {
        await streamChat(
          { message: q, session_id: sessionId },
          {
            onMeta: (meta) => {
              if (!sessionId) {
                skipLoad.current = meta.session_id;
                setSessionId(meta.session_id);
              }
            },
            onLive: (fn) => patch((x) => ({ ...x, live: fn(x.live ?? emptyLive()) })),
            onDone: (p) => patch((x) => ({ key: x.key, id: p.message_id, role: 'assistant', content: p.answer, payload: p })),
            onError: (msg) => patch((x) => ({ ...x, pending: false, live: undefined, error: msg })),
          },
          ac.signal,
        );
      } catch (e) {
        const aborted = (e as Error)?.name === 'AbortError';
        patch((x) => ({ ...x, pending: false, live: undefined, error: aborted ? 'Stopped. Nothing was changed; an investigation already started keeps running on the Agents page.' : errorMessage(e) }));
      } finally {
        setBusy(false);
        abortRef.current = null;
        qc.invalidateQueries({ queryKey: ['/copilot/sessions'] });
      }
    },
    [busy, sessionId, setSessionId, qc],
  );

  const stop = useCallback(() => abortRef.current?.abort(), []);
  return { messages, busy, loading, send, stop, setMessages };
}
