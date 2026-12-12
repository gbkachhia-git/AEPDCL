import { act, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { FakeWS } from '@/test/fakeWebSocket';
import { liveSocket } from '@/lib/live';
import { useLive } from './useLive';

// Replace the app singleton with a LiveSocket wired to the fake WebSocket.
vi.mock('@/lib/live', async () => {
  const { LiveSocket } = await import('@/lib/liveSocket');
  const { FakeWS: Fake } = await import('@/test/fakeWebSocket');
  return {
    liveSocket: new LiveSocket({
      url: () => 'ws://t/ws/live',
      getToken: () => 'tok',
      WebSocketImpl: Fake as unknown as typeof WebSocket,
      random: () => 0.5,
      idleDisconnectMs: 100,
    }),
  };
});

beforeEach(() => {
  vi.useFakeTimers();
  FakeWS.reset();
});
afterEach(() => {
  act(() => liveSocket.disconnect());
  vi.useRealTimers();
});

describe('useLive', () => {
  it('subscribes on mount, forwards frames to the latest handler, and unsubscribes on unmount', () => {
    const first = vi.fn();
    const second = vi.fn();
    const { rerender, unmount } = renderHook(({ h }) => useLive('alerts', h), { initialProps: { h: first } });
    expect(FakeWS.instances).toHaveLength(1);
    act(() => FakeWS.last().open());
    expect(FakeWS.last().actions('subscribe')[0].channels).toEqual(['alerts']);

    act(() => FakeWS.last().message({ channel: 'alerts', type: 'alert_new', alert: { id: 1 } }));
    expect(first).toHaveBeenCalledTimes(1);

    rerender({ h: second }); // handler identity change must NOT resubscribe
    expect(FakeWS.last().actions('subscribe')).toHaveLength(1);
    act(() => FakeWS.last().message({ channel: 'alerts', type: 'alert_update', alert: { id: 1 } }));
    expect(second).toHaveBeenCalledTimes(1);
    expect(first).toHaveBeenCalledTimes(1);

    unmount();
    act(() => vi.advanceTimersByTime(0));
    expect(FakeWS.last().actions('unsubscribe')[0].channels).toEqual(['alerts']);
  });

  it('exposes the connection snapshot (status + message counter)', () => {
    const { result } = renderHook(() => useLive(['alerts', 'events']));
    expect(result.current.status).toBe('connecting');
    act(() => FakeWS.last().open());
    expect(result.current.status).toBe('open');
    const before = result.current.messageCount; // the singleton's counter is cumulative across tests
    act(() => {
      FakeWS.last().message({ channel: 'events', type: 'event' });
      vi.advanceTimersByTime(300);
    });
    expect(result.current.messageCount).toBe(before + 1);
  });

  it('changing the channel list only subscribes the new channel (shared channels do not flap)', () => {
    const { rerender } = renderHook(({ c }) => useLive(c), { initialProps: { c: ['alerts'] as string[] } });
    act(() => FakeWS.last().open());
    FakeWS.last().sent.length = 0;
    rerender({ c: ['alerts', 'telemetry:FDR-SS01-01'] });
    act(() => vi.advanceTimersByTime(0));
    const ws = FakeWS.last();
    expect(ws.actions('subscribe')).toEqual([{ action: 'subscribe', channels: ['telemetry:FDR-SS01-01'] }]);
    expect(ws.actions('unsubscribe')).toHaveLength(0);
  });

  it('does nothing for null/empty channel lists', () => {
    renderHook(() => useLive(null));
    expect(FakeWS.instances).toHaveLength(0);
  });
});
