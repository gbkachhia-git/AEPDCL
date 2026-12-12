import { AxiosError, type AxiosAdapter, type AxiosResponse, type InternalAxiosRequestConfig } from 'axios';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiError, api, setAuthBridge, toApiError } from './http';

type Reply = { status: number; data?: unknown };
const original = api.defaults.adapter;

function install(handler: (cfg: InternalAxiosRequestConfig, n: number) => Reply) {
  let n = 0;
  // Snapshot at request time: the interceptor mutates the original config object in place when it retries.
  const seen: { url?: string; auth: string | undefined }[] = [];
  const adapter: AxiosAdapter = async (config) => {
    seen.push({ url: config.url, auth: (config.headers as any).get('Authorization') });
    const r = handler(config, n++);
    const response: AxiosResponse = { data: r.data ?? {}, status: r.status, statusText: '', headers: {}, config, request: {} };
    if (r.status >= 200 && r.status < 300) return response;
    throw new AxiosError(`HTTP ${r.status}`, String(r.status), config, {}, response);
  };
  api.defaults.adapter = adapter;
  return seen;
}

afterEach(() => {
  api.defaults.adapter = original;
});

describe('api client', () => {
  let token = 'old';
  const refresh = vi.fn<() => Promise<string | null>>();
  const onAuthFailure = vi.fn();
  beforeEach(() => {
    token = 'old';
    refresh.mockReset();
    onAuthFailure.mockReset();
    setAuthBridge({ getAccessToken: () => token, refresh, onAuthFailure });
  });

  it('attaches the bearer token', async () => {
    const seen = install(() => ({ status: 200, data: { ok: true } }));
    await api.get('/x');
    expect(seen[0].auth).toBe('Bearer old');
  });

  it('on 401 refreshes once and retries the request with the new token', async () => {
    // like the real auth store: the new token is stored BEFORE refresh() resolves
    refresh.mockImplementation(async () => {
      token = 'new';
      return 'new';
    });
    const seen = install((_cfg, n) => (n === 0 ? { status: 401, data: { error: { code: 'unauthorized', message: 'expired' } } } : { status: 200, data: { ok: 1 } }));
    const r = await api.get('/protected');
    expect(r.data).toEqual({ ok: 1 });
    expect(refresh).toHaveBeenCalledTimes(1);
    expect(seen).toHaveLength(2);
    expect(seen[0].auth).toBe('Bearer old');
    expect(seen[1].auth).toBe('Bearer new');
    expect(onAuthFailure).not.toHaveBeenCalled();
  });

  it('when refresh fails: signals auth failure and rejects with a 401 ApiError', async () => {
    refresh.mockResolvedValue(null);
    install(() => ({ status: 401, data: { error: { code: 'unauthorized', message: 'Missing token' } } }));
    await expect(api.get('/protected')).rejects.toMatchObject({ name: 'ApiError', status: 401, code: 'unauthorized', message: 'Missing token' });
    expect(onAuthFailure).toHaveBeenCalledTimes(1);
  });

  it('never loops: a 401 after a successful refresh is surfaced, not retried again', async () => {
    refresh.mockResolvedValue('new');
    const seen = install(() => ({ status: 401, data: {} }));
    await expect(api.get('/protected')).rejects.toBeInstanceOf(ApiError);
    expect(seen).toHaveLength(2);
    expect(refresh).toHaveBeenCalledTimes(1);
  });

  it('non-401 errors are not refreshed', async () => {
    install(() => ({ status: 500, data: { error: { code: 'boom', message: 'Server exploded', details: { id: 1 } } } }));
    await expect(api.get('/x')).rejects.toMatchObject({ status: 500, code: 'boom', details: { id: 1 } });
    expect(refresh).not.toHaveBeenCalled();
  });
});

describe('toApiError', () => {
  const axiosErr = (status: number | null, data?: unknown) =>
    new AxiosError('msg', undefined, {} as InternalAxiosRequestConfig, {}, status ? ({ status, data, headers: {}, config: {}, statusText: '' } as AxiosResponse) : undefined);

  it('reads the platform envelope', () => {
    const e = toApiError(axiosErr(422, { error: { code: 'validation_error', message: 'Bad field', details: [1] } }));
    expect(e).toMatchObject({ status: 422, code: 'validation_error', message: 'Bad field', details: [1] });
  });
  it('reads FastAPI detail (string and structured)', () => {
    expect(toApiError(axiosErr(404, { detail: 'Not found' })).message).toBe('Not found');
    expect(toApiError(axiosErr(422, { detail: [{ loc: ['body', 'x'], msg: 'required' }] })).message).toContain('required');
  });
  it('network failure has a friendly message and status 0', () => {
    const e = toApiError(axiosErr(null));
    expect(e.status).toBe(0);
    expect(e.code).toBe('network_error');
    expect(e.message).toMatch(/Cannot reach the server/);
  });
  it('wraps plain errors and unknown values; passes ApiError through', () => {
    expect(toApiError(new Error('x')).message).toBe('x');
    expect(toApiError('weird').message).toBe('weird');
    const a = new ApiError(400, 'c', 'm');
    expect(toApiError(a)).toBe(a);
  });
});
