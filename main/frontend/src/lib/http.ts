/**
 * Axios clients. `rawApi` has no interceptors (used for auth calls); `api` attaches the bearer token and
 * transparently refreshes it once on a 401. The auth store registers itself through `setAuthBridge`
 * (avoids a circular import between the store and the HTTP layer).
 */
import axios, { AxiosError, type AxiosRequestConfig } from 'axios';
import { API_BASE } from './config';

export interface AuthBridge {
  getAccessToken: () => string | null;
  /** Resolve with a fresh access token, or null when the session can no longer be refreshed. */
  refresh: () => Promise<string | null>;
  onAuthFailure: () => void;
}

let bridge: AuthBridge | null = null;
export function setAuthBridge(b: AuthBridge): void {
  bridge = b;
}

export class ApiError extends Error {
  status: number;
  code: string;
  details?: unknown;
  constructor(status: number, code: string, message: string, details?: unknown) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.code = code;
    this.details = details;
  }
}

/** Normalise the platform error envelope `{"error":{"code","message","details"}}` (and FastAPI `detail`). */
export function toApiError(e: unknown): ApiError {
  if (e instanceof ApiError) return e;
  if (axios.isAxiosError(e)) {
    const ax = e as AxiosError<any>;
    const status = ax.response?.status ?? 0;
    const body = ax.response?.data;
    if (body?.error) return new ApiError(status, body.error.code ?? 'error', body.error.message ?? ax.message, body.error.details);
    if (body?.detail) {
      const msg = typeof body.detail === 'string' ? body.detail : JSON.stringify(body.detail);
      return new ApiError(status, 'error', msg, body.detail);
    }
    if (!ax.response) return new ApiError(0, 'network_error', 'Cannot reach the server. Check your connection and try again.');
    return new ApiError(status, 'http_error', ax.message);
  }
  if (e instanceof Error) return new ApiError(0, 'error', e.message);
  return new ApiError(0, 'error', String(e));
}

export const errorMessage = (e: unknown): string => toApiError(e).message;

export const rawApi = axios.create({ baseURL: API_BASE, timeout: 20000 });
export const api = axios.create({ baseURL: API_BASE, timeout: 30000 });

api.interceptors.request.use((config) => {
  const token = bridge?.getAccessToken();
  if (token) config.headers.set('Authorization', `Bearer ${token}`);
  return config;
});

type Retriable = AxiosRequestConfig & { _retried?: boolean };

api.interceptors.response.use(
  (r) => r,
  async (error: AxiosError) => {
    const cfg = error.config as Retriable | undefined;
    if (error.response?.status === 401 && cfg && !cfg._retried && bridge) {
      cfg._retried = true;
      const token = await bridge.refresh();
      if (token) {
        cfg.headers = { ...(cfg.headers as Record<string, unknown>), Authorization: `Bearer ${token}` } as never;
        return api.request(cfg);
      }
      bridge.onAuthFailure();
    }
    return Promise.reject(toApiError(error));
  },
);

/** Paged list envelope (docs/02 §6). */
export interface Paged<T> {
  items: T[];
  total: number;
  page: number;
  page_size: number;
}
