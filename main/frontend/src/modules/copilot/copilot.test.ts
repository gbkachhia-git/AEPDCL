import { afterEach, describe, expect, it, vi } from 'vitest';
import { applyLiveEvent, SseParser, streamChat } from './stream';
import { filenameFromDisposition, fmtBytes, formatCell, levelOf, toCsv } from './utils';
import { fromServer } from './useCopilot';
import { sortCards } from './MessageView';
import type { Card, LiveState, TableColumn } from './types';
import { useAuth } from '@/stores/auth';

const live0 = (): LiveState => ({ tools: [], steps: [], text: '' });
const frame = (event: string, data: unknown) => `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`;

describe('SseParser', () => {
  it('parses complete events and keeps a partial one until the rest arrives', () => {
    const p = new SseParser();
    const text = frame('meta', { session_id: 'S1' }) + frame('tool', { tool: 'grid.status', status: 'running' });
    const cut = text.indexOf('running') + 2;
    const a = p.push(text.slice(0, cut));
    expect(a.map((e) => e.event)).toEqual(['meta']);
    const b = p.push(text.slice(cut));
    expect(b).toEqual([{ event: 'tool', data: { tool: 'grid.status', status: 'running' } }]);
  });
  it('tolerates CRLF, heartbeat comments and malformed frames', () => {
    const p = new SseParser();
    const out = p.push(': ping\n\n' + 'event: delta\r\ndata: {"text":"hi"}\r\n\r\n' + 'event: bad\ndata: {not json}\n\n' + frame('done', { answer: 'x' }));
    expect(out.map((e) => e.event)).toEqual(['delta', 'done']);
  });
  it('joins multi-line data', () => {
    expect(new SseParser().push('event: x\ndata: {"a":\ndata: 1}\n\n')).toEqual([{ event: 'x', data: { a: 1 } }]);
  });
});

describe('applyLiveEvent', () => {
  it('replaces a running tool with its finished state and de-duplicates agent steps', () => {
    let s = live0();
    s = applyLiveEvent(s, { event: 'tool', data: { tool: 'ops.investigate', status: 'running' } });
    s = applyLiveEvent(s, { event: 'tool', data: { tool: 'ops.investigate', status: 'ok', duration_ms: 12, summary: 'done' } });
    expect(s.tools).toEqual([{ tool: 'ops.investigate', status: 'ok', summary: 'done', duration_ms: 12 }]);
    const step = { seq: 1, agent: 'grid_monitoring' };
    s = applyLiveEvent(s, { event: 'agent_step', data: { run_id: 'R', step: { ...step, status: 'running' } } });
    s = applyLiveEvent(s, { event: 'agent_step', data: { run_id: 'R', step: { seq: 2 } } });
    s = applyLiveEvent(s, { event: 'agent_step', data: { run_id: 'R', step: { ...step, status: 'ok' } } }); // same step finished: replaced, not duplicated
    expect(s.steps.map((x) => x.seq)).toEqual([1, 2]);
    expect(s.steps[0].status).toBe('ok');
  });
  it('tracks status text, run id and streamed answer text', () => {
    let s = applyLiveEvent(live0(), { event: 'status', data: { text: 'Routing…' } });
    s = applyLiveEvent(s, { event: 'agent_run', data: { run_id: 'RUN-1' } });
    s = applyLiveEvent(s, { event: 'delta', data: { text: 'Hello ' } });
    s = applyLiveEvent(s, { event: 'delta', data: { text: 'world' } });
    expect(s).toMatchObject({ status: 'Routing…', runId: 'RUN-1', text: 'Hello world' });
    expect(applyLiveEvent(s, { event: 'unknown', data: {} })).toBe(s);
  });
});

function streamResponse(chunks: string[], status = 200): Response {
  const enc = new TextEncoder();
  const body = new ReadableStream({
    start(c) {
      chunks.forEach((x) => c.enqueue(enc.encode(x)));
      c.close();
    },
  });
  return new Response(body, { status, headers: { 'Content-Type': 'text/event-stream' } });
}

describe('streamChat', () => {
  afterEach(() => vi.unstubAllGlobals());
  const payload = { answer: 'All good', status: 'ok', cards: [], notes: [], followups: [], provenance: { sources: [], tools: [], mode: 'deterministic', mode_label: 'Deterministic engine' }, message_id: 7, session_id: 'S1' };

  it('relays meta, live events and the final message in order', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(streamResponse([frame('meta', { session_id: 'S1' }), frame('status', { text: 'Working' }), frame('delta', { text: 'All ' }), frame('done', payload)])));
    const calls: string[] = [];
    let live = live0();
    await streamChat({ message: 'hi' }, { onMeta: (m) => calls.push('meta:' + m.session_id), onLive: (fn) => { live = fn(live); calls.push('live'); }, onDone: (p) => calls.push('done:' + p.message_id), onError: (m) => calls.push('err:' + m) });
    expect(calls).toEqual(['meta:S1', 'live', 'live', 'done:7']);
    expect(live.text).toBe('All ');
    const [, init] = (fetch as ReturnType<typeof vi.fn>).mock.calls[0];
    expect(JSON.parse(init.body)).toEqual({ message: 'hi', stream: true });
  });
  it('reports an error event and a stream that ends without a final message', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValueOnce(streamResponse([frame('error', { message: 'boom', status: 500 })])).mockResolvedValueOnce(streamResponse([frame('status', { text: 'x' })])));
    const errs: string[] = [];
    await streamChat({ message: 'a' }, { onDone: () => errs.push('done'), onError: (m) => errs.push(m) });
    await streamChat({ message: 'b' }, { onDone: () => errs.push('done'), onError: (m) => errs.push(m) });
    expect(errs[0]).toBe('boom');
    expect(errs[1]).toMatch(/closed before the answer was complete/);
  });
  it('surfaces the API error message (e.g. the 429 rate limit) before any stream starts', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(JSON.stringify({ error: { code: 'rate_limited', message: 'Too many Copilot messages' } }), { status: 429 })));
    let got: [string, number | undefined] | null = null;
    await streamChat({ message: 'a' }, { onDone: () => undefined, onError: (m, s) => (got = [m, s]) });
    expect(got).toEqual(['Too many Copilot messages', 429]);
  });
  it('refreshes the token once on 401 and retries', async () => {
    const refresh = vi.fn().mockResolvedValue('fresh');
    useAuth.setState({ accessToken: 'old', refresh } as never);
    const f = vi.fn().mockResolvedValueOnce(new Response('', { status: 401 })).mockResolvedValueOnce(streamResponse([frame('done', payload)]));
    vi.stubGlobal('fetch', f);
    let done = false;
    await streamChat({ message: 'a' }, { onDone: () => (done = true), onError: () => undefined });
    expect(done).toBe(true);
    expect(f.mock.calls[0][1].headers.Authorization).toBe('Bearer old');
    expect(f.mock.calls[1][1].headers.Authorization).toBe('Bearer fresh');
    expect(refresh).toHaveBeenCalledTimes(1);
  });
});

describe('utils', () => {
  const cols: TableColumn[] = [{ key: 'asset_id', label: 'Asset', format: 'text', link: 'asset' }, { key: 'loading', label: 'Loading %', format: 'float:1' }];
  it('formats cells by the backend format language', () => {
    expect(formatCell(112.04, 'float:1')).toBe('112.0');
    expect(formatCell(5, 'pct:2')).toBe('5.00 %');
    expect(formatCell(1234.6, 'int')).toBe('1,235');
    expect(formatCell(null)).toBe('—');
    expect(formatCell('abc', 'float:2')).toBe('abc');
    expect(formatCell('2026-11-12T00:00:00Z', 'datetime')).not.toBe('2026-11-12T00:00:00Z');
  });
  it('builds RFC-4180 CSV with quoting and raw values', () => {
    const csv = toCsv([...cols, { key: 'note', label: 'Note, with comma', format: 'text' }], [{ asset_id: 'DT-0001', loading: 112.04, note: 'say "hi"' }, { asset_id: 'DT-0002', loading: null, note: 'a\nb' }]);
    expect(csv.split('\r\n')[0]).toBe('Asset,Loading %,"Note, with comma"');
    expect(csv).toContain('DT-0001,112.04,"say ""hi"""');
    expect(csv).toContain('DT-0002,,"a\nb"');
  });
  it('helpers', () => {
    expect(levelOf('critical')).toBe('critical');
    expect(levelOf('weird')).toBeUndefined();
    expect(fmtBytes(2048)).toBe('2 KB');
    expect(filenameFromDisposition('attachment; filename="r_2026.pdf"')).toBe('r_2026.pdf');
    expect(filenameFromDisposition(null, 'x.csv')).toBe('x.csv');
  });
});

describe('conversation mapping and card order', () => {
  it('maps stored messages, hides system/tool rows and attaches the message id to the payload', () => {
    const out = fromServer([
      { id: 1, role: 'user', content: 'hi' },
      { id: 2, role: 'assistant', content: 'hello', payload: { answer: 'hello' } as never },
      { id: 3, role: 'tool', content: 'x' },
    ]);
    expect(out.map((m) => m.role)).toEqual(['user', 'assistant']);
    expect(out[1].payload?.message_id).toBe(2);
  });
  it('shows investigations and proposals first and the SQL / asset chips last', () => {
    const cards = [{ type: 'assets' }, { type: 'table' }, { type: 'sql' }, { type: 'proposals' }, { type: 'agent_run' }, { type: 'chart' }] as unknown as Card[];
    expect(sortCards(cards).map((c) => c.type)).toEqual(['agent_run', 'proposals', 'table', 'chart', 'sql', 'assets']);
  });
});
