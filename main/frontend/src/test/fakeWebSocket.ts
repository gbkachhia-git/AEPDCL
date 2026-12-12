/** Minimal controllable WebSocket double for unit tests. */
export class FakeWS {
  static instances: FakeWS[] = [];
  static reset(): void {
    FakeWS.instances = [];
  }
  static last(): FakeWS {
    return FakeWS.instances[FakeWS.instances.length - 1]!;
  }

  readyState = 0; // CONNECTING
  sent: any[] = [];
  closedWith: { code?: number; reason?: string } | null = null;
  onopen: (() => void) | null = null;
  onmessage: ((ev: MessageEvent) => void) | null = null;
  onclose: ((ev: CloseEvent) => void) | null = null;
  onerror: (() => void) | null = null;

  constructor(public url: string) {
    FakeWS.instances.push(this);
  }

  send(data: string): void {
    this.sent.push(JSON.parse(data));
  }

  close(code?: number, reason?: string): void {
    this.closedWith = { code, reason };
    this.readyState = 3;
    this.onclose?.({ code: code ?? 1000 } as CloseEvent);
  }

  // ---- test drivers ----
  open(): void {
    this.readyState = 1;
    this.onopen?.();
  }
  message(obj: unknown): void {
    this.onmessage?.({ data: typeof obj === 'string' ? obj : JSON.stringify(obj) } as MessageEvent);
  }
  drop(code = 1006): void {
    this.readyState = 3;
    this.onclose?.({ code } as CloseEvent);
  }
  /** All `{action}` frames of a kind that the client sent. */
  actions(action: string): any[] {
    return this.sent.filter((s) => s.action === action);
  }
}
