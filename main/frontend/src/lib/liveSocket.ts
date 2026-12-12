/**
 * LiveSocket — a single shared WebSocket to `/ws/live` (docs/05 §4) with:
 *  - reference-counted channel subscriptions (subscribe/unsubscribe frames sent only on 0↔1 transitions)
 *  - automatic reconnect with exponential back-off + jitter, re-subscribing everything on (re)open
 *  - application-level ping
 *  - close code 4401 (invalid token) handling via `onAuthError`
 *  - lazy connect on first subscription, delayed disconnect when the last subscriber leaves
 * No React / store imports: the class is unit-tested with a fake WebSocket.
 */

export type LiveStatus = 'idle' | 'connecting' | 'open' | 'reconnecting' | 'closed';

export interface LiveFrame {
  channel?: string;
  type?: string;
  asset_id?: string;
  asset_type?: string;
  [k: string]: unknown;
}

export type LiveHandler = (frame: LiveFrame) => void;

/** Info the server announces in its `hello` control frame. */
export interface LiveServerInfo {
  user?: string;
  throttleHz?: number;
  /** Channels the server offers to this user. */
  channels: string[];
}

export interface LiveSnapshot {
  status: LiveStatus;
  /** From the server's `hello` frame (null until received). */
  server: LiveServerInfo | null;
  /** Channels the server refused to subscribe (permission) in its last `subscribed` reply. */
  deniedChannels: string[];
  messageCount: number;
  lastMessageAt: number | null;
  reconnectAttempts: number;
  lastError: string | null;
  openedAt: number | null;
}

export interface LiveSocketOptions {
  /** Base URL without token, e.g. ws://host/ws/live */
  url: () => string;
  /** Returns null when not authenticated: the socket then stays idle. */
  getToken: () => string | null;
  WebSocketImpl?: typeof WebSocket;
  /** Called on close code 4401. Resolve true when credentials were refreshed and a retry makes sense. */
  onAuthError?: () => Promise<boolean>;
  minBackoffMs?: number;
  maxBackoffMs?: number;
  jitter?: number;
  pingIntervalMs?: number;
  idleDisconnectMs?: number;
  /** Throttle for snapshot listeners (message counter updates). */
  notifyIntervalMs?: number;
  random?: () => number;
}

interface HandlerEntry {
  channels: Set<string>;
  fn: LiveHandler;
}

export function frameMatchesChannel(sub: string, frame: LiveFrame): boolean {
  const ch = frame.channel;
  if (ch === sub) return true;
  const isTelemetry = ch === 'telemetry' || (typeof frame.type === 'string' && frame.type.startsWith('telemetry'));
  if (isTelemetry) {
    if (sub === 'telemetry') return true;
    if (frame.asset_id && sub === `telemetry:${frame.asset_id}`) return true;
    if (frame.asset_type && sub === `telemetry:type:${frame.asset_type}`) return true;
  }
  return false;
}

export class LiveSocket {
  private ws: WebSocket | null = null;
  private handlers = new Set<HandlerEntry>();
  private refs = new Map<string, number>();
  private listeners = new Set<() => void>();
  private snapshot: LiveSnapshot = {
    status: 'idle',
    server: null,
    deniedChannels: [],
    messageCount: 0,
    lastMessageAt: null,
    reconnectAttempts: 0,
    lastError: null,
    openedAt: null,
  };
  private attempts = 0;
  private reconnectTimer: ReturnType<typeof setTimeout> | null = null;
  private pingTimer: ReturnType<typeof setInterval> | null = null;
  private idleTimer: ReturnType<typeof setTimeout> | null = null;
  private pendingUnsub = new Set<string>();
  private unsubTimer: ReturnType<typeof setTimeout> | null = null;
  private notifyTimer: ReturnType<typeof setTimeout> | null = null;
  private intentionalClose = false;
  private readonly o: Required<Omit<LiveSocketOptions, 'WebSocketImpl' | 'onAuthError'>> &
    Pick<LiveSocketOptions, 'WebSocketImpl' | 'onAuthError'>;

  constructor(opts: LiveSocketOptions) {
    this.o = {
      minBackoffMs: 1000,
      maxBackoffMs: 30000,
      jitter: 0.2,
      pingIntervalMs: 25000,
      idleDisconnectMs: 1500,
      notifyIntervalMs: 250,
      random: Math.random,
      ...opts,
    };
  }

  // ---- external-store API (useSyncExternalStore) ----
  getSnapshot = (): LiveSnapshot => this.snapshot;
  subscribeStatus = (l: () => void): (() => void) => {
    this.listeners.add(l);
    return () => this.listeners.delete(l);
  };

  // ---- subscriptions ----
  subscribe(channels: string[], fn: LiveHandler): () => void {
    const entry: HandlerEntry = { channels: new Set(channels), fn };
    this.handlers.add(entry);
    if (this.idleTimer) {
      clearTimeout(this.idleTimer);
      this.idleTimer = null;
    }
    const added: string[] = [];
    for (const c of entry.channels) {
      const n = (this.refs.get(c) ?? 0) + 1;
      this.refs.set(c, n);
      if (n === 1) {
        // Re-subscribed before a deferred unsubscribe was flushed: the server still has it, send nothing.
        if (this.pendingUnsub.delete(c)) continue;
        added.push(c);
      }
    }
    if (this.isOpen()) {
      if (added.length) this.send({ action: 'subscribe', channels: added });
    } else if (this.snapshot.status === 'idle' || this.snapshot.status === 'closed') {
      this.connect();
    }
    let done = false;
    return () => {
      if (done) return;
      done = true;
      this.handlers.delete(entry);
      const removed: string[] = [];
      for (const c of entry.channels) {
        const n = (this.refs.get(c) ?? 1) - 1;
        if (n <= 0) {
          this.refs.delete(c);
          removed.push(c);
        } else this.refs.set(c, n);
      }
      if (this.isOpen() && removed.length) {
        // Deferred one tick: React effect cleanup + re-subscribe (changing a channel list) must not flap a shared channel.
        for (const c of removed) this.pendingUnsub.add(c);
        this.scheduleUnsubFlush();
      }
      if (this.handlers.size === 0) this.scheduleIdleDisconnect();
    };
  }

  private scheduleUnsubFlush(): void {
    if (this.unsubTimer) return;
    this.unsubTimer = setTimeout(() => {
      this.unsubTimer = null;
      const channels = [...this.pendingUnsub].filter((c) => !this.refs.has(c));
      this.pendingUnsub.clear();
      if (channels.length) this.send({ action: 'unsubscribe', channels });
    }, 0);
  }

  activeChannels(): string[] {
    return [...this.refs.keys()];
  }

  // ---- connection lifecycle ----
  connect(): void {
    const token = this.o.getToken();
    if (!token) {
      this.update({ status: 'idle' });
      return;
    }
    if (this.ws && (this.ws.readyState === 0 || this.ws.readyState === 1)) return;
    this.intentionalClose = false;
    this.clearReconnect();
    const Impl = this.o.WebSocketImpl ?? WebSocket;
    this.update({ status: this.attempts > 0 ? 'reconnecting' : 'connecting' });
    let ws: WebSocket;
    try {
      ws = new Impl(`${this.o.url()}?token=${encodeURIComponent(token)}`);
    } catch (e) {
      this.update({ lastError: String(e) });
      this.scheduleReconnect();
      return;
    }
    this.ws = ws;
    ws.onopen = () => {
      if (this.ws !== ws) return;
      this.pendingUnsub.clear(); // a fresh server-side session knows nothing about old subscriptions
      this.attempts = 0;
      this.update({ status: 'open', reconnectAttempts: 0, lastError: null, openedAt: Date.now(), deniedChannels: [] });
      const channels = this.activeChannels();
      if (channels.length) this.send({ action: 'subscribe', channels });
      this.startPing();
    };
    ws.onmessage = (ev: MessageEvent) => this.onMessage(ev.data);
    ws.onerror = () => {
      if (this.ws === ws) this.update({ lastError: 'WebSocket error' });
    };
    ws.onclose = (ev: CloseEvent) => {
      if (this.ws !== ws) return;
      this.ws = null;
      this.stopPing();
      if (this.intentionalClose) {
        this.update({ status: 'closed' });
        return;
      }
      if (ev.code === 4401 && this.o.onAuthError) {
        this.update({ lastError: 'Session rejected (4401)' });
        this.o.onAuthError().then(
          (retry) => {
            if (retry && this.handlers.size > 0) this.connect();
            else this.update({ status: 'closed' });
          },
          () => this.update({ status: 'closed' }),
        );
        return;
      }
      this.scheduleReconnect();
    };
  }

  /** Close and stop reconnecting (e.g. on logout). Subscriptions are kept so `connect()` can resume. */
  disconnect(): void {
    this.intentionalClose = true;
    this.clearReconnect();
    this.stopPing();
    const ws = this.ws;
    this.ws = null;
    if (ws) {
      try {
        ws.close(1000, 'client disconnect');
      } catch {
        /* ignore */
      }
    }
    this.attempts = 0;
    this.update({ status: 'closed', reconnectAttempts: 0, openedAt: null });
  }

  /** Drop the current connection and reconnect right away (e.g. after the token changed). */
  reset(): void {
    this.disconnect();
    if (this.handlers.size > 0) this.connect();
  }

  // ---- internals ----
  private isOpen(): boolean {
    return !!this.ws && this.ws.readyState === 1;
  }

  private send(obj: unknown): void {
    if (!this.isOpen()) return;
    try {
      this.ws!.send(JSON.stringify(obj));
    } catch {
      /* socket closing; the close handler will reconnect */
    }
  }

  private onMessage(data: unknown): void {
    let frame: LiveFrame;
    try {
      frame = JSON.parse(typeof data === 'string' ? data : String(data));
    } catch {
      return;
    }
    if (!frame || typeof frame !== 'object') return;
    if (this.handleControl(frame)) return;
    this.snapshot = { ...this.snapshot, messageCount: this.snapshot.messageCount + 1, lastMessageAt: Date.now() };
    this.scheduleNotify();
    const frames: LiveFrame[] =
      frame.type === 'telemetry_batch' && Array.isArray(frame.items)
        ? (frame.items as LiveFrame[]).map((i) => ({ channel: 'telemetry', type: 'telemetry', ...i }))
        : [frame];
    for (const f of frames) {
      for (const h of [...this.handlers]) {
        for (const sub of h.channels) {
          if (frameMatchesChannel(sub, f)) {
            try {
              h.fn(f);
            } catch (e) {
              console.error('[live] handler error', e);
            }
            break;
          }
        }
      }
    }
  }

  /**
   * Protocol control frames (no `channel`): hello / subscribed / unsubscribed / pong. They update connection info but
   * are NOT counted as data frames and never reach channel handlers. Returns true when the frame was a control frame.
   */
  private handleControl(frame: LiveFrame): boolean {
    switch (frame.type) {
      case 'pong':
        return true;
      case 'hello':
        this.update({
          server: {
            user: typeof frame.user === 'string' ? frame.user : undefined,
            throttleHz: typeof frame.throttle_hz === 'number' ? frame.throttle_hz : undefined,
            channels: Array.isArray(frame.channels) ? (frame.channels as string[]) : [],
          },
        });
        return true;
      case 'subscribed':
      case 'unsubscribed': {
        // `denied` = channels the server refused for this user (RBAC). Keep the union, pruned to channels still wanted.
        const denied = frame.type === 'subscribed' && Array.isArray(frame.denied) ? (frame.denied as string[]) : [];
        const prev = this.snapshot.deniedChannels;
        const next = [...new Set([...prev, ...denied])].filter((c) => this.refs.has(c));
        if (next.length !== prev.length || next.some((c, i) => c !== prev[i])) this.update({ deniedChannels: next });
        return true;
      }
      default:
        return false;
    }
  }

  private startPing(): void {
    this.stopPing();
    this.pingTimer = setInterval(() => this.send({ action: 'ping' }), this.o.pingIntervalMs);
  }
  private stopPing(): void {
    if (this.pingTimer) clearInterval(this.pingTimer);
    this.pingTimer = null;
  }

  private nextDelay(): number {
    const base = Math.min(this.o.maxBackoffMs, this.o.minBackoffMs * 2 ** Math.max(0, this.attempts - 1));
    const j = base * this.o.jitter * (this.o.random() * 2 - 1);
    return Math.max(0, Math.round(base + j));
  }

  private scheduleReconnect(): void {
    if (this.handlers.size === 0) {
      this.update({ status: 'closed' });
      return;
    }
    this.attempts += 1;
    this.update({ status: 'reconnecting', reconnectAttempts: this.attempts });
    this.clearReconnect();
    this.reconnectTimer = setTimeout(() => {
      this.reconnectTimer = null;
      this.connect();
    }, this.nextDelay());
  }
  private clearReconnect(): void {
    if (this.reconnectTimer) clearTimeout(this.reconnectTimer);
    this.reconnectTimer = null;
  }

  private scheduleIdleDisconnect(): void {
    if (this.idleTimer) clearTimeout(this.idleTimer);
    this.idleTimer = setTimeout(() => {
      this.idleTimer = null;
      if (this.handlers.size === 0) this.disconnect();
    }, this.o.idleDisconnectMs);
  }

  private update(patch: Partial<LiveSnapshot>): void {
    this.snapshot = { ...this.snapshot, ...patch };
    this.notifyNow();
  }
  private notifyNow(): void {
    if (this.notifyTimer) {
      clearTimeout(this.notifyTimer);
      this.notifyTimer = null;
    }
    for (const l of [...this.listeners]) l();
  }
  private scheduleNotify(): void {
    if (this.notifyTimer) return;
    this.notifyTimer = setTimeout(() => {
      this.notifyTimer = null;
      for (const l of [...this.listeners]) l();
    }, this.o.notifyIntervalMs);
  }
}
