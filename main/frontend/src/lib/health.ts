import axios from 'axios';
import { API_BASE } from './config';

export interface HealthResult {
  /** Which URL answered. */
  path: string;
  latencyMs: number;
  body: Record<string, unknown>;
  status: string;
  version?: string;
  serverTime?: string;
  /** Optional extras the platform reports (absent on other backends): database reachability, optional DB features, WS hub stats. */
  db?: boolean;
  features?: Record<string, boolean>;
  ws?: { clients?: number; published?: number; subscriptions?: number; dropped?: number };
}

/**
 * Probe the backend health endpoint. The platform exposes `/health` (and possibly `/api/v1/health`); both are tried.
 * A non-JSON answer (e.g. the SPA's index.html when the proxy target is down) counts as a failure, not as "ok".
 */
export async function fetchHealth(): Promise<HealthResult> {
  const candidates = ['/health', `${API_BASE}/health`];
  let last: unknown;
  for (const path of candidates) {
    const t0 = performance.now();
    try {
      const r = await axios.get(path, { baseURL: '', timeout: 8000, headers: { Accept: 'application/json' } });
      if (typeof r.data !== 'object' || r.data === null) throw new Error(`${path} did not return JSON`);
      const body = r.data as Record<string, unknown>;
      return {
        path,
        latencyMs: Math.round(performance.now() - t0),
        body,
        status: String(body.status ?? 'unknown'),
        version: body.version != null ? String(body.version) : undefined,
        db: typeof body.db === 'boolean' ? body.db : undefined,
        features: body.features && typeof body.features === 'object' ? (body.features as Record<string, boolean>) : undefined,
        ws: body.ws && typeof body.ws === 'object' ? (body.ws as HealthResult['ws']) : undefined,
        serverTime: (body.time ?? body.timestamp ?? body.server_time) != null ? String(body.time ?? body.timestamp ?? body.server_time) : undefined,
      };
    } catch (e) {
      last = e;
    }
  }
  throw last instanceof Error ? last : new Error('Backend unreachable');
}
