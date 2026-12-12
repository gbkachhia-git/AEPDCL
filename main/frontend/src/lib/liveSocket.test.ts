import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { FakeWS } from '@/test/fakeWebSocket';
import { LiveSocket, frameMatchesChannel, type LiveSocketOptions } from './liveSocket';

const make = (over: Partial<LiveSocketOptions> = {}) =>
  new LiveSocket({
    url: () => 'ws://host/ws/live',
    getToken: () => 'tok en',
    WebSocketImpl: FakeWS as unknown as typeof WebSocket,
    random: () => 0.5, // zero jitter -> deterministic back-off
    ...over,
  });

beforeEach(() => {
  vi.useFakeTimers();
  FakeWS.reset();
});
afterEach(() => {
  vi.useRealTimers();
});

describe('connection + subscription', () => {
  it('connects lazily on first subscription, with the (url-encoded) token', () => {
    const s = make();
    expect(FakeWS.instances).toHaveLength(0);
    s.subscribe(['alerts'], () => undefined);
    expect(FakeWS.instances).toHaveLength(1);
    expect(FakeWS.last().url).toBe('ws://host/ws/live?token=tok%20en');
    expect(s.getSnapshot().status).toBe('connecting');
  });

  it('stays idle (no socket) when there is no token', () => {
    const s = make({ getToken: () => null });
    s.subscribe(['alerts'], () => undefined);
    expect(FakeWS.instances).toHaveLength(0);
    expect(s.getSnapshot().status).toBe('idle');
  });

  it('sends one subscribe frame for all channels on open', () => {
    const s = make();
    s.subscribe(['alerts', 'events'], () => undefined);
    s.subscribe(['alerts'], () => undefined);
    FakeWS.last().open();
    expect(s.getSnapshot().status).toBe('open');
    const subs = FakeWS.last().actions('subscribe');
    expect(subs).toHaveLength(1);
    expect(subs[0].channels.sort()).toEqual(['alerts', 'events']);
  });

  it('reference-counts channels: subscribe/unsubscribe frames only on 0<->1 transitions', () => {
    const s = make();
    const un1 = s.subscribe(['alerts'], () => undefined);
    FakeWS.last().open();
    const ws = FakeWS.last();
    ws.sent.length = 0;

    const un2 = s.subscribe(['alerts', 'telemetry:FDR-1'], () => undefined);
    expect(ws.actions('subscribe')).toEqual([{ action: 'subscribe', channels: ['telemetry:FDR-1'] }]); // alerts already subscribed
    ws.sent.length = 0;

    un1();
    vi.advanceTimersByTime(0);
    expect(ws.actions('unsubscribe')).toHaveLength(0); // second handler still holds "alerts"
    un2();
    expect(ws.actions('unsubscribe')).toHaveLength(0); // deferred one tick...
    vi.advanceTimersByTime(0);
    expect(ws.actions('unsubscribe')).toEqual([{ action: 'unsubscribe', channels: ['alerts', 'telemetry:FDR-1'] }]);
  });

  it('a channel released and re-acquired within the same tick is never unsubscribed (no flapping)', () => {
    const s = make();
    const un = s.subscribe(['alerts'], () => undefined);
    FakeWS.last().open();
    const ws = FakeWS.last();
    ws.sent.length = 0;
    un();
    s.subscribe(['alerts', 'events'], () => undefined); // e.g. a component's channel list grew
    vi.advanceTimersByTime(0);
    expect(ws.actions('unsubscribe')).toHaveLength(0);
    expect(ws.actions('subscribe')).toEqual([{ action: 'subscribe', channels: ['events'] }]); // "alerts" still subscribed server-side
  });

  it('unsubscribe functions are idempotent', () => {
    const s = make();
    const un = s.subscribe(['a'], () => undefined);
    s.subscribe(['a'], () => undefined);
    FakeWS.last().open();
    un();
    un();
    expect(s.activeChannels()).toEqual(['a']); // the other handler is unaffected by the double call
  });

  it('closes after the idle delay once the last subscriber leaves, and cancels if one returns', () => {
    const s = make({ idleDisconnectMs: 1000 });
    const un = s.subscribe(['alerts'], () => undefined);
    FakeWS.last().open();
    un();
    vi.advanceTimersByTime(500);
    const un2 = s.subscribe(['alerts'], () => undefined); // e.g. React StrictMode remount / route change
    vi.advanceTimersByTime(5000);
    expect(FakeWS.last().readyState).toBe(1);
    un2();
    vi.advanceTimersByTime(1100);
    expect(FakeWS.last().readyState).toBe(3);
    expect(s.getSnapshot().status).toBe('closed');
  });
});

describe('reconnect', () => {
  it('backs off exponentially (1s, 2s, 4s … capped) and re-subscribes after reconnecting', () => {
    const s = make({ minBackoffMs: 1000, maxBackoffMs: 5000 });
    s.subscribe(['alerts', 'events'], () => undefined);
    FakeWS.last().open();

    FakeWS.last().drop();
    expect(s.getSnapshot().status).toBe('reconnecting');
    expect(s.getSnapshot().reconnectAttempts).toBe(1);
    expect(FakeWS.instances).toHaveLength(1);
    vi.advanceTimersByTime(999);
    expect(FakeWS.instances).toHaveLength(1);
    vi.advanceTimersByTime(1);
    expect(FakeWS.instances).toHaveLength(2);

    FakeWS.last().drop(); // 2nd consecutive failure -> 2 s
    vi.advanceTimersByTime(1999);
    expect(FakeWS.instances).toHaveLength(2);
    vi.advanceTimersByTime(1);
    expect(FakeWS.instances).toHaveLength(3);

    FakeWS.last().drop(); // 4 s
    vi.advanceTimersByTime(4000);
    expect(FakeWS.instances).toHaveLength(4);

    FakeWS.last().drop(); // would be 8 s, capped to 5 s
    vi.advanceTimersByTime(4999);
    expect(FakeWS.instances).toHaveLength(4);
    vi.advanceTimersByTime(1);
    expect(FakeWS.instances).toHaveLength(5);

    // success resets the counter and re-sends every subscription
    FakeWS.last().open();
    expect(s.getSnapshot().reconnectAttempts).toBe(0);
    expect(s.getSnapshot().status).toBe('open');
    expect(FakeWS.last().actions('subscribe')[0].channels.sort()).toEqual(['alerts', 'events']);

    FakeWS.last().drop();
    vi.advanceTimersByTime(1000); // back to the 1 s base after a success
    expect(FakeWS.instances).toHaveLength(6);
  });

  it('applies jitter within ±20 %', () => {
    const s = make({ minBackoffMs: 1000, random: () => 1 }); // +jitter extreme
    s.subscribe(['a'], () => undefined);
    FakeWS.last().open();
    FakeWS.last().drop();
    vi.advanceTimersByTime(1199);
    expect(FakeWS.instances).toHaveLength(1);
    vi.advanceTimersByTime(1);
    expect(FakeWS.instances).toHaveLength(2);
  });

  it('does not reconnect after an intentional disconnect()', () => {
    const s = make();
    s.subscribe(['a'], () => undefined);
    FakeWS.last().open();
    s.disconnect();
    vi.advanceTimersByTime(60_000);
    expect(FakeWS.instances).toHaveLength(1);
    expect(s.getSnapshot().status).toBe('closed');
  });

  it('close code 4401 -> onAuthError; reconnects only when credentials were refreshed', async () => {
    const onAuthError = vi.fn().mockResolvedValueOnce(true).mockResolvedValueOnce(false);
    const s = make({ onAuthError });
    s.subscribe(['a'], () => undefined);
    FakeWS.last().open();
    FakeWS.last().drop(4401);
    await vi.advanceTimersByTimeAsync(0);
    expect(onAuthError).toHaveBeenCalledTimes(1);
    expect(FakeWS.instances).toHaveLength(2); // immediate retry (no back-off wait)

    FakeWS.last().open();
    FakeWS.last().drop(4401);
    await vi.advanceTimersByTimeAsync(0);
    expect(onAuthError).toHaveBeenCalledTimes(2);
    expect(FakeWS.instances).toHaveLength(2); // refresh failed -> stop
    expect(s.getSnapshot().status).toBe('closed');
  });

  it('reset() reconnects with the current token (login / refresh)', () => {
    let token = 'one';
    const s = make({ getToken: () => token });
    s.subscribe(['a'], () => undefined);
    FakeWS.last().open();
    token = 'two';
    s.reset();
    expect(FakeWS.instances).toHaveLength(2);
    expect(FakeWS.last().url).toContain('token=two');
  });
});

describe('message dispatch', () => {
  it('routes frames by channel and counts them (pong excluded)', () => {
    const s = make();
    const alerts = vi.fn();
    const events = vi.fn();
    s.subscribe(['alerts'], alerts);
    s.subscribe(['events'], events);
    FakeWS.last().open();
    FakeWS.last().message({ channel: 'alerts', type: 'alert_new', alert: { id: 1 } });
    FakeWS.last().message({ channel: 'events', type: 'event' });
    FakeWS.last().message({ type: 'pong' });
    expect(alerts).toHaveBeenCalledTimes(1);
    expect(events).toHaveBeenCalledTimes(1);
    expect(s.getSnapshot().messageCount).toBe(2); // pong not counted
    expect(s.getSnapshot().lastMessageAt).not.toBeNull();
  });

  it('throttles status-listener notifications for bursts of frames (one render per interval, not per frame)', () => {
    const s = make({ notifyIntervalMs: 250 });
    s.subscribe(['alerts'], () => undefined);
    FakeWS.last().open();
    const listener = vi.fn();
    s.subscribeStatus(listener);
    for (let i = 0; i < 50; i++) FakeWS.last().message({ channel: 'alerts', type: 'alert_new', alert: { id: i } });
    expect(listener).not.toHaveBeenCalled();
    vi.advanceTimersByTime(250);
    expect(listener).toHaveBeenCalledTimes(1);
    expect(s.getSnapshot().messageCount).toBe(50);
  });

  it('delivers telemetry to asset-, type- and channel-level subscriptions', () => {
    const s = make();
    const asset = vi.fn();
    const type = vi.fn();
    const all = vi.fn();
    const other = vi.fn();
    s.subscribe(['telemetry:FDR-SS01-01'], asset);
    s.subscribe(['telemetry:type:feeder'], type);
    s.subscribe(['telemetry'], all);
    s.subscribe(['telemetry:FDR-OTHER'], other);
    FakeWS.last().open();
    FakeWS.last().message({ channel: 'telemetry', type: 'telemetry', asset_id: 'FDR-SS01-01', asset_type: 'feeder', values: { p_kw: 1 } });
    expect([asset, type, all].map((f) => f.mock.calls.length)).toEqual([1, 1, 1]);
    expect(other).not.toHaveBeenCalled();
  });

  it('expands telemetry_batch frames into individual telemetry frames', () => {
    const s = make();
    const h = vi.fn();
    s.subscribe(['telemetry:DT-1'], h);
    FakeWS.last().open();
    FakeWS.last().message({
      type: 'telemetry_batch',
      items: [
        { asset_id: 'DT-1', asset_type: 'distribution_transformer', values: { p_kw: 5 } },
        { asset_id: 'DT-2', asset_type: 'distribution_transformer', values: { p_kw: 6 } },
      ],
    });
    expect(h).toHaveBeenCalledTimes(1);
    expect(h.mock.calls[0][0]).toMatchObject({ channel: 'telemetry', type: 'telemetry', asset_id: 'DT-1' });
  });

  it('a throwing handler does not break other handlers; malformed frames are ignored', () => {
    const errSpy = vi.spyOn(console, 'error').mockImplementation(() => undefined);
    const s = make();
    const good = vi.fn();
    s.subscribe(['alerts'], () => {
      throw new Error('boom');
    });
    s.subscribe(['alerts'], good);
    FakeWS.last().open();
    FakeWS.last().message('not json{');
    FakeWS.last().message({ channel: 'alerts', type: 'alert_new' });
    expect(good).toHaveBeenCalledTimes(1);
    errSpy.mockRestore();
  });

  it('sends application pings while open and stops after close', () => {
    const s = make({ pingIntervalMs: 1000 });
    s.subscribe(['a'], () => undefined);
    FakeWS.last().open();
    vi.advanceTimersByTime(3100);
    expect(FakeWS.last().actions('ping')).toHaveLength(3);
    s.disconnect();
    const ws = FakeWS.last();
    ws.sent.length = 0;
    vi.advanceTimersByTime(5000);
    expect(ws.sent).toHaveLength(0);
  });
});

describe('server control frames (real platform protocol: hello / subscribed / unsubscribed / pong)', () => {
  it('are not counted as data frames and never reach channel handlers', () => {
    const s = make();
    const h = vi.fn();
    s.subscribe(['alerts'], h);
    FakeWS.last().open();
    FakeWS.last().message({ type: 'hello', user: 'operator', throttle_hz: 2.0, channels: ['alerts', 'events'] });
    FakeWS.last().message({ type: 'subscribed', channels: ['alerts'], denied: [], subscriptions: ['alerts'] });
    FakeWS.last().message({ type: 'unsubscribed', channels: ['x'], denied: [], subscriptions: ['alerts'] });
    FakeWS.last().message({ type: 'pong', ts: 1 });
    expect(h).not.toHaveBeenCalled();
    expect(s.getSnapshot().messageCount).toBe(0);
    expect(s.getSnapshot().lastMessageAt).toBeNull();
    FakeWS.last().message({ channel: 'alerts', type: 'alert_new', alert: { id: 1 } });
    expect(s.getSnapshot().messageCount).toBe(1);
    expect(h).toHaveBeenCalledTimes(1);
  });

  it('hello populates server info (user, throttle, offered channels)', () => {
    const s = make();
    s.subscribe(['alerts'], () => undefined);
    expect(s.getSnapshot().server).toBeNull();
    FakeWS.last().open();
    FakeWS.last().message({ type: 'hello', user: 'operator', throttle_hz: 2.0, channels: ['alerts', 'events', 'telemetry'] });
    expect(s.getSnapshot().server).toEqual({ user: 'operator', throttleHz: 2, channels: ['alerts', 'events', 'telemetry'] });
  });

  it('records channels the server denied (RBAC), prunes them when unsubscribed, and clears on reconnect', () => {
    const s = make({ minBackoffMs: 100 });
    const unAudit = s.subscribe(['alerts', 'audit'], () => undefined);
    FakeWS.last().open();
    FakeWS.last().message({ type: 'subscribed', channels: ['alerts', 'audit'], denied: ['audit'], subscriptions: ['alerts'] });
    expect(s.getSnapshot().deniedChannels).toEqual(['audit']);

    unAudit(); // handler gone -> "audit" no longer wanted
    vi.advanceTimersByTime(0);
    FakeWS.last().message({ type: 'unsubscribed', channels: ['alerts', 'audit'], denied: [], subscriptions: [] });
    expect(s.getSnapshot().deniedChannels).toEqual([]);

    s.subscribe(['events'], () => undefined);
    FakeWS.last().message({ type: 'subscribed', channels: ['events'], denied: ['events'], subscriptions: [] });
    expect(s.getSnapshot().deniedChannels).toEqual(['events']);
    FakeWS.last().drop();
    vi.advanceTimersByTime(100);
    FakeWS.last().open();
    expect(s.getSnapshot().deniedChannels).toEqual([]); // fresh session, will be re-evaluated by the new server reply
  });
});

describe('frameMatchesChannel', () => {
  it('matches exact channel, telemetry scopes, and rejects the rest', () => {
    expect(frameMatchesChannel('alerts', { channel: 'alerts' })).toBe(true);
    expect(frameMatchesChannel('alerts', { channel: 'events' })).toBe(false);
    expect(frameMatchesChannel('telemetry', { channel: 'telemetry', asset_id: 'x' })).toBe(true);
    expect(frameMatchesChannel('telemetry:x', { channel: 'telemetry', asset_id: 'x' })).toBe(true);
    expect(frameMatchesChannel('telemetry:y', { channel: 'telemetry', asset_id: 'x' })).toBe(false);
    expect(frameMatchesChannel('telemetry:type:feeder', { type: 'telemetry', asset_type: 'feeder' })).toBe(true);
    expect(frameMatchesChannel('telemetry:type:feeder', { type: 'telemetry', asset_type: 'substation' })).toBe(false);
  });
});
