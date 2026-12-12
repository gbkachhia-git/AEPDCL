import { beforeEach, describe, expect, it } from 'vitest';
import { RANGE_MS, resolveTimeRange, timeRangeParams } from './timeRange';
import { alertFrameToNote, useNotifications } from './notifications';

describe('time range', () => {
  const NOW = Date.parse('2026-11-11T12:00:00Z');

  it.each(['15m', '1h', '24h', '7d', '30d'] as const)('%s resolves to a window of exactly that length ending now', (range) => {
    const { from, to } = resolveTimeRange({ range, from: null, to: null }, NOW);
    expect(to.getTime()).toBe(NOW);
    expect(to.getTime() - from.getTime()).toBe(RANGE_MS[range]);
  });

  it('custom range is used when valid, otherwise falls back to 24 h', () => {
    const ok = resolveTimeRange({ range: 'custom', from: '2026-11-01T00:00:00Z', to: '2026-11-02T00:00:00Z' }, NOW);
    expect(ok.from.toISOString()).toBe('2026-11-01T00:00:00.000Z');
    const reversed = resolveTimeRange({ range: 'custom', from: '2026-11-03T00:00:00Z', to: '2026-11-02T00:00:00Z' }, NOW);
    expect(reversed.to.getTime() - reversed.from.getTime()).toBe(RANGE_MS['24h']);
    const missing = resolveTimeRange({ range: 'custom', from: null, to: null }, NOW);
    expect(missing.to.getTime() - missing.from.getTime()).toBe(RANGE_MS['24h']);
  });

  it('API params: preset -> {range}; custom -> {range, from, to}', () => {
    expect(timeRangeParams({ range: '7d', from: null, to: null })).toEqual({ range: '7d' });
    expect(timeRangeParams({ range: 'custom', from: 'a', to: 'b' })).toEqual({ range: 'custom', from: 'a', to: 'b' });
    expect(timeRangeParams({ range: 'custom', from: null, to: null })).toEqual({ range: '24h' });
  });
});

describe('notifications', () => {
  beforeEach(() => useNotifications.getState().clear());

  it('extracts fields defensively from alert frames', () => {
    const n = alertFrameToNote({ channel: 'alerts', type: 'alert_new', alert: { alert_id: 7, severity: 'critical', message: 'DT overload', asset: { asset_id: 'DT-0042' }, raised_at: '2026-11-11T10:00:00Z' } });
    expect(n).toMatchObject({ id: '7', severity: 'critical', title: 'DT overload', assetId: 'DT-0042', cleared: false });
    expect(alertFrameToNote({ channel: 'alerts', type: 'alert_new' })).toBeNull();
    expect(alertFrameToNote({ channel: 'alerts', type: 'alert_new', alert: { title: 'no id' } })).toBeNull();
  });

  it('adds new alerts newest-first, updates in place, marks cleared, ignores unseen updates and other frames', () => {
    const { ingest } = useNotifications.getState();
    ingest({ channel: 'alerts', type: 'alert_new', alert: { id: 1, severity: 'high', title: 'A' } });
    ingest({ channel: 'alerts', type: 'alert_new', alert: { id: 2, severity: 'low', title: 'B' } });
    expect(useNotifications.getState().items.map((i) => i.id)).toEqual(['2', '1']);

    ingest({ channel: 'alerts', type: 'alert_update', alert: { id: 1, severity: 'critical', title: 'A' } });
    expect(useNotifications.getState().items.find((i) => i.id === '1')?.severity).toBe('critical');

    ingest({ channel: 'alerts', type: 'alert_cleared', alert: { id: 1, title: 'A' } });
    expect(useNotifications.getState().items.find((i) => i.id === '1')?.cleared).toBe(true);

    ingest({ channel: 'alerts', type: 'alert_update', alert: { id: 99, title: 'never seen' } });
    ingest({ channel: 'events', type: 'event', alert: { id: 3 } });
    expect(useNotifications.getState().items).toHaveLength(2);
  });

  it('markAllRead keeps items but clears unread; list is capped', () => {
    const { ingest, markAllRead } = useNotifications.getState();
    for (let i = 0; i < 60; i++) ingest({ channel: 'alerts', type: 'alert_new', alert: { id: i, title: `T${i}` } });
    expect(useNotifications.getState().items).toHaveLength(50);
    expect(useNotifications.getState().items.every((i) => !i.read)).toBe(true);
    markAllRead();
    expect(useNotifications.getState().items.every((i) => i.read)).toBe(true);
  });
});
