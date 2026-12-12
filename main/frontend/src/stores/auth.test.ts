import { AxiosError, type AxiosAdapter, type AxiosResponse, type InternalAxiosRequestConfig } from 'axios';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { api, rawApi } from '@/lib/http';
import { useAuth } from './auth';

type Route = (cfg: InternalAxiosRequestConfig, body: any) => { status: number; data?: unknown } | Promise<{ status: number; data?: unknown }>;

const origRaw = rawApi.defaults.adapter;
const origApi = api.defaults.adapter;
const calls: { method: string; url: string; body: any; auth?: string }[] = [];

function serve(routes: Record<string, Route>) {
  const adapter: AxiosAdapter = async (config) => {
    const url = config.url ?? '';
    const method = (config.method ?? 'get').toUpperCase();
    const body = typeof config.data === 'string' ? JSON.parse(config.data) : config.data;
    calls.push({ method, url, body, auth: (config.headers as any)?.get?.('Authorization') });
    const route = routes[`${method} ${url}`];
    const r = route ? await route(config, body) : { status: 404, data: { error: { code: 'not_found', message: 'nope' } } };
    const response: AxiosResponse = { data: r.data ?? {}, status: r.status, statusText: '', headers: {}, config, request: {} };
    if (r.status >= 200 && r.status < 300) return response;
    throw new AxiosError(`HTTP ${r.status}`, String(r.status), config, {}, response);
  };
  rawApi.defaults.adapter = adapter;
  api.defaults.adapter = adapter;
}

const ME = { id: 7, username: 'operator', full_name: 'Op', email: 'o@x.invalid', roles: ['control_room_operator'], permissions: ['alerts:read', 'ops:switch'], scope: null };

beforeEach(() => {
  calls.length = 0;
  localStorage.clear();
  useAuth.setState({ accessToken: null, refreshToken: null, user: null, status: 'idle' });
});
afterEach(() => {
  rawApi.defaults.adapter = origRaw;
  api.defaults.adapter = origApi;
});

describe('auth store', () => {
  it('login stores tokens, loads /auth/me (roles + permissions) and becomes authenticated', async () => {
    serve({
      'POST /auth/login': () => ({ status: 200, data: { access_token: 'A1', refresh_token: 'R1', user: { username: 'operator' } } }),
      'GET /auth/me': () => ({ status: 200, data: ME }),
    });
    await useAuth.getState().login('operator', 'pw');
    const s = useAuth.getState();
    expect(s.status).toBe('authenticated');
    expect(s.accessToken).toBe('A1');
    expect(s.refreshToken).toBe('R1');
    expect(s.user?.roles).toEqual(['control_room_operator']);
    expect(s.can('ops:switch')).toBe(true);
    expect(s.can('admin:users')).toBe(false);
    expect(s.can(['admin:users', 'alerts:read'])).toBe(true);
    expect(calls.find((c) => c.url === '/auth/me')?.auth).toBe('Bearer A1');
    expect(JSON.parse(localStorage.getItem('discom.auth')!).state).toEqual({ accessToken: 'A1', refreshToken: 'R1' }); // only tokens persisted
  });

  it('a failed login throws a normalised ApiError and leaves the user anonymous', async () => {
    serve({ 'POST /auth/login': () => ({ status: 401, data: { error: { code: 'invalid_credentials', message: 'Invalid username or password.' } } }) });
    await expect(useAuth.getState().login('x', 'y')).rejects.toMatchObject({ status: 401, message: 'Invalid username or password.' });
    expect(useAuth.getState().accessToken).toBeNull();
    expect(useAuth.getState().user).toBeNull();
  });

  it('if /auth/me fails after a token was issued, the session is rolled back (no half-authenticated state)', async () => {
    serve({
      'POST /auth/login': () => ({ status: 200, data: { access_token: 'A1', refresh_token: 'R1' } }),
      'GET /auth/me': () => ({ status: 500, data: { error: { code: 'x', message: 'down' } } }),
    });
    await expect(useAuth.getState().login('a', 'b')).rejects.toBeTruthy();
    expect(useAuth.getState()).toMatchObject({ accessToken: null, refreshToken: null, user: null, status: 'anonymous' });
  });

  it('refresh is single-flight: concurrent callers share one request and all get the new token', async () => {
    useAuth.setState({ refreshToken: 'R1', accessToken: 'old' });
    let release!: () => void;
    const gate = new Promise<void>((r) => (release = r));
    serve({
      'POST /auth/refresh': async () => {
        await gate;
        return { status: 200, data: { access_token: 'A2', refresh_token: 'R2' } };
      },
    });
    const p = [useAuth.getState().refresh(), useAuth.getState().refresh(), useAuth.getState().refresh()];
    release();
    expect(await Promise.all(p)).toEqual(['A2', 'A2', 'A2']);
    expect(calls.filter((c) => c.url === '/auth/refresh')).toHaveLength(1);
    expect(calls[0].body).toEqual({ refresh_token: 'R1' });
    expect(useAuth.getState().refreshToken).toBe('R2');
  });

  it('refresh without a refresh token / with a rejected one resolves null (never throws)', async () => {
    expect(await useAuth.getState().refresh()).toBeNull();
    useAuth.setState({ refreshToken: 'bad' });
    serve({ 'POST /auth/refresh': () => ({ status: 401, data: {} }) });
    expect(await useAuth.getState().refresh()).toBeNull();
  });

  it('bootstrap: no tokens -> anonymous; valid token -> authenticated; invalid -> cleared', async () => {
    await useAuth.getState().bootstrap();
    expect(useAuth.getState().status).toBe('anonymous');

    serve({ 'GET /auth/me': () => ({ status: 200, data: ME }) });
    useAuth.setState({ accessToken: 'A', refreshToken: 'R', status: 'idle' });
    await useAuth.getState().bootstrap();
    expect(useAuth.getState().status).toBe('authenticated');
    expect(useAuth.getState().user?.username).toBe('operator');

    serve({ 'GET /auth/me': () => ({ status: 401, data: {} }), 'POST /auth/refresh': () => ({ status: 401, data: {} }) });
    useAuth.setState({ accessToken: 'A', refreshToken: 'R', user: null, status: 'idle' });
    await useAuth.getState().bootstrap();
    expect(useAuth.getState()).toMatchObject({ status: 'anonymous', accessToken: null, refreshToken: null });
  });

  it('bootstrap with only a refresh token first refreshes, then loads the profile', async () => {
    serve({
      'POST /auth/refresh': () => ({ status: 200, data: { access_token: 'NEW' } }),
      'GET /auth/me': () => ({ status: 200, data: ME }),
    });
    useAuth.setState({ accessToken: null, refreshToken: 'R', status: 'idle' });
    await useAuth.getState().bootstrap();
    expect(useAuth.getState().status).toBe('authenticated');
    expect(calls.map((c) => c.url)).toEqual(['/auth/refresh', '/auth/me']);
  });

  it('logout clears the session immediately and calls the backend best-effort', async () => {
    serve({ 'POST /auth/logout': () => ({ status: 204 }) });
    useAuth.setState({ accessToken: 'A', refreshToken: 'R', user: { ...ME } as any, status: 'authenticated' });
    await useAuth.getState().logout();
    expect(useAuth.getState()).toMatchObject({ accessToken: null, refreshToken: null, user: null, status: 'anonymous' });
    await Promise.resolve();
    expect(calls.some((c) => c.url === '/auth/logout' && c.auth === 'Bearer A')).toBe(true);
  });

  it('normalises sparse user payloads (missing roles/permissions)', async () => {
    serve({
      'POST /auth/login': () => ({ status: 200, data: { access_token: 'A' } }),
      'GET /auth/me': () => ({ status: 200, data: { username: 'bare' } }),
    });
    await useAuth.getState().login('bare', 'pw');
    expect(useAuth.getState().user).toMatchObject({ username: 'bare', roles: [], permissions: [], scope: null });
    expect(useAuth.getState().can('anything')).toBe(false);
    expect(useAuth.getState().can()).toBe(true); // no requirement
  });
});
