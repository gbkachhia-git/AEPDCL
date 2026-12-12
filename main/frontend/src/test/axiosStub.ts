import { AxiosError, type AxiosAdapter, type AxiosResponse, type InternalAxiosRequestConfig } from 'axios';
import { api } from '@/lib/http';

export interface StubReply {
  status: number;
  data?: unknown;
}
export interface SeenRequest {
  method: string;
  url: string;
  params?: Record<string, unknown>;
}

/** Replace the shared `api` axios adapter with an in-memory router. Returns the request log and a restore function. */
export function stubApi(handler: (req: SeenRequest, cfg: InternalAxiosRequestConfig) => StubReply) {
  const original = api.defaults.adapter;
  const seen: SeenRequest[] = [];
  const adapter: AxiosAdapter = async (config) => {
    const req: SeenRequest = { method: (config.method ?? 'get').toUpperCase(), url: config.url ?? '', params: config.params };
    seen.push(req);
    const r = handler(req, config);
    const response: AxiosResponse = { data: r.data ?? {}, status: r.status, statusText: '', headers: {}, config, request: {} };
    if (r.status >= 200 && r.status < 300) return response;
    throw new AxiosError(`HTTP ${r.status}`, String(r.status), config, {}, response);
  };
  api.defaults.adapter = adapter;
  return { seen, restore: () => (api.defaults.adapter = original) };
}
