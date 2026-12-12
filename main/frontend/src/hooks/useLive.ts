import { useEffect, useRef, useSyncExternalStore } from 'react';
import { liveSocket } from '@/lib/live';
import type { LiveFrame, LiveHandler, LiveSnapshot } from '@/lib/liveSocket';

/**
 * Subscribe to one or more `/ws/live` channels for the lifetime of the component.
 *   useLive('alerts', (f) => ...)
 *   useLive(['telemetry:FDR-SS01-01', 'events'], handler)
 * The handler may change between renders without resubscribing. Returns the shared connection snapshot
 * (status, message counter, ...). Subscriptions are reference-counted across all components.
 */
export function useLive(channels: string | readonly string[] | null | undefined, handler?: LiveHandler): LiveSnapshot {
  const list = channels == null ? [] : typeof channels === 'string' ? [channels] : [...channels];
  const key = list.join('|');
  const handlerRef = useRef<LiveHandler | undefined>(handler);
  handlerRef.current = handler;

  useEffect(() => {
    if (!key) return;
    return liveSocket.subscribe(key.split('|'), (f: LiveFrame) => handlerRef.current?.(f));
  }, [key]);

  return useSyncExternalStore(liveSocket.subscribeStatus, liveSocket.getSnapshot);
}

/** Connection snapshot only (does not subscribe to any channel). */
export function useLiveStatus(): LiveSnapshot {
  return useSyncExternalStore(liveSocket.subscribeStatus, liveSocket.getSnapshot);
}
