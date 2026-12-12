/**
 * DEV-ONLY mock of the platform backend (just enough for the UI shell). NOT part of the product and never shipped
 * (not copied into the Docker image). Port 8010 by default so it cannot collide with the real backend on :8000.
 *
 *   npm run dev:mock        -> this server + Vite dev server proxying to it
 *
 * Everything returned here is labelled "[MOCK]" where it could be mistaken for real grid data.
 * Dev helpers:  POST /__mock/alert   fire a fake alert on the `alerts` channel
 *               POST /__mock/drop-ws?code=1006|4401   force-close all sockets (reconnect / auth-refresh testing)
 */
import http from 'node:http';
import { WebSocketServer } from 'ws';

const PORT = Number(process.env.MOCK_PORT || 8010);
const ACCESS_TTL_S = Number(process.env.MOCK_ACCESS_TTL_S || 3600);
const PASSWORD = 'Demo@12345';

// ---- RBAC matrix, copied from docs/05 §2 --------------------------------------------------------------------------
const ALL = 'dashboard:read gis:read assets:read assets:write assets:delete assets:connectivity sld:read sld:edit sld:approve loadflow:read loadflow:run whatif:run telemetry:read alerts:read alerts:ack alerts:assign alerts:resolve alerts:configure outages:read outages:manage integration:read integration:manage integration:publish ai:copilot ai:nlq ai:agents:read ai:agents:run ai:agents:manage ai:approve ops:switch reports:read reports:generate knowledge:read knowledge:manage admin:users admin:roles admin:config audit:read'.split(' ');
const s = (str) => str.split(' ');
const operator = s('dashboard:read gis:read assets:read sld:read loadflow:read telemetry:read alerts:read alerts:ack alerts:assign alerts:resolve outages:read outages:manage integration:read ai:copilot ai:nlq ai:agents:read ai:agents:run ai:approve ops:switch reports:read reports:generate knowledge:read');
const ROLE_PERMS = {
  system_admin: ALL,
  discom_admin: ALL.filter((p) => p !== 'admin:roles'),
  control_room_operator: operator,
  electrical_engineer: [...operator.filter((p) => p !== 'ops:switch'), ...s('sld:edit loadflow:run whatif:run assets:write alerts:configure ai:agents:manage')],
  gis_engineer: s('dashboard:read gis:read assets:read assets:write assets:connectivity sld:read sld:edit telemetry:read integration:read reports:read ai:copilot'),
  asset_manager: s('dashboard:read gis:read assets:read assets:write assets:delete assets:connectivity sld:read sld:approve outages:read reports:read reports:generate ai:copilot ai:nlq'),
  management_viewer: s('dashboard:read gis:read assets:read alerts:read outages:read reports:read reports:generate ai:copilot ai:nlq knowledge:read'),
  ai_analyst: s('dashboard:read gis:read assets:read loadflow:read telemetry:read ai:copilot ai:nlq ai:agents:read ai:agents:run ai:agents:manage reports:read reports:generate knowledge:read knowledge:manage'),
};
const USERS = {
  sysadmin: ['system_admin', 'System Administrator'],
  discomadmin: ['discom_admin', 'DISCOM Administrator'],
  operator: ['control_room_operator', 'Control Room Operator'],
  engineer: ['electrical_engineer', 'Electrical Engineer'],
  gisengineer: ['gis_engineer', 'GIS Engineer'],
  assetmgr: ['asset_manager', 'Asset Manager'],
  viewer: ['management_viewer', 'Management Viewer'],
  analyst: ['ai_analyst', 'AI Analyst'],
};
const userObj = (username) => {
  const [role, full] = USERS[username];
  return { id: Object.keys(USERS).indexOf(username) + 1, username, full_name: full, email: `${username}@example.invalid`, roles: [role], permissions: ROLE_PERMS[role], scope: null };
};

// Same nested shape as the real MAIN-PLAT /settings/thresholds (verified 2026-11-11).
const THRESHOLDS = {
  voltage: { normal_low: 0.95, normal_high: 1.05, warning_low: 0.9, warning_high: 1.1 },
  loading: { normal_max: 80, warning_max: 90, high_max: 100 },
  frequency: { low: 49.5, high: 50.5, critical_low: 49.0, critical_high: 51.0 },
  power_factor: { min: 0.9 },
  loss: { feeder_warn_pct: 10, feeder_critical_pct: 15 },
  temperature: { dt_warn_c: 85, dt_critical_c: 95 },
  telemetry: { stale_after_s: 120 },
  colors: { normal: '#2e9e5b', warning: '#e6c229', high: '#f08a24', critical: '#d64545', no_comms: '#8b95a1', de_energised: '#4b5563' },
  data_class: 'configuration',
};

const ASSETS = [
  ['SS01', 'substation', 'Mock Substation 01'], ['FDR-SS01-01', 'feeder', 'Mock Feeder 01'], ['FDR-SS01-02', 'feeder', 'Mock Feeder 02'],
  ['DT-0001', 'distribution_transformer', 'Mock DT 0001'], ['DT-0042', 'distribution_transformer', 'Mock DT 0042'], ['MTR-000001', 'smart_meter', 'Mock Meter 000001'],
  ['SOL-01', 'solar_pv', 'Mock Solar 01'], ['BESS-01', 'bess', 'Mock BESS 01'],
].map(([asset_id, asset_type, name]) => ({ asset_id, asset_type, name: `[MOCK] ${name}` }));

// ---- tokens ----------------------------------------------------------------------------------------------------------
const mkAccess = (u) => `mock.a.${u}.${Date.now() + ACCESS_TTL_S * 1000}`;
const mkRefresh = (u) => `mock.r.${u}`;
function userFromAccess(tok) {
  const m = /^mock\.a\.([a-z]+)\.(\d+)$/.exec(tok || '');
  if (!m || !USERS[m[1]] || Date.now() > Number(m[2])) return null;
  return m[1];
}

// ---- http helpers ------------------------------------------------------------------------------------------------------
const json = (res, status, body) => {
  res.writeHead(status, { 'Content-Type': 'application/json' });
  res.end(JSON.stringify(body));
};
const err = (res, status, code, message) => json(res, status, { error: { code, message } });
const readBody = (req) => new Promise((resolve) => {
  let d = '';
  req.on('data', (c) => (d += c));
  req.on('end', () => {
    try { resolve(d ? JSON.parse(d) : {}); } catch { resolve({}); }
  });
});
const bearer = (req) => (req.headers.authorization || '').replace(/^Bearer\s+/i, '');

// ---- websocket --------------------------------------------------------------------------------------------------------
const wss = new WebSocketServer({ noServer: true });
const subs = new Map(); // ws -> Set(channels)
let alertSeq = 1000;
const pushAlert = (severity = 'high') => {
  const id = ++alertSeq;
  const frame = JSON.stringify({ channel: 'alerts', type: 'alert_new', alert: { id, severity, title: `[MOCK] Transformer loading ${severity}`, asset_id: 'DT-0042', raised_at: new Date().toISOString() } });
  for (const [ws, ch] of subs) if (ch.has('alerts') && ws.readyState === 1) ws.send(frame);
  return id;
};

wss.on('connection', (ws, req, username) => {
  subs.set(ws, new Set());
  // Same control frames as the real platform: hello on connect, subscribed/unsubscribed replies, pong.
  ws.send(JSON.stringify({ type: 'hello', user: username, throttle_hz: 2.0, channels: ['agents', 'alerts', 'events', 'integration', 'sim', 'telemetry', 'topology'] }));
  ws.on('message', (raw) => {
    let m;
    try { m = JSON.parse(String(raw)); } catch { return; }
    const set = subs.get(ws);
    if (m.action === 'subscribe') {
      (m.channels || []).forEach((c) => set?.add(c));
      ws.send(JSON.stringify({ type: 'subscribed', channels: m.channels || [], denied: [], subscriptions: [...(set || [])] }));
    } else if (m.action === 'unsubscribe') {
      (m.channels || []).forEach((c) => set?.delete(c));
      ws.send(JSON.stringify({ type: 'unsubscribed', channels: m.channels || [], denied: [], subscriptions: [...(set || [])] }));
    } else if (m.action === 'ping') ws.send(JSON.stringify({ type: 'pong', ts: Date.now() / 1000 }));
  });
  ws.on('close', () => subs.delete(ws));
});

// ---- server -------------------------------------------------------------------------------------------------------------
const server = http.createServer(async (req, res) => {
  const url = new URL(req.url, 'http://x');
  const p = url.pathname;

  if (p === '/health' || p === '/api/v1/health') return json(res, 200, { status: 'ok', version: 'mock-0.1', time: new Date().toISOString(), db: true, features: { postgis: false, timescaledb: false }, ws: { clients: subs.size, published: alertSeq - 1000, subscriptions: 0, dropped: 0 }, mock: true });

  if (p === '/__mock/alert' && req.method === 'POST') return json(res, 200, { id: pushAlert(url.searchParams.get('severity') || 'high'), sockets: subs.size });
  if (p === '/__mock/drop-ws' && req.method === 'POST') {
    const code = Number(url.searchParams.get('code') || 1006);
    for (const ws of subs.keys()) ws.close(code === 1006 ? 1011 : code, 'mock drop');
    return json(res, 200, { dropped: subs.size, code });
  }

  if (p === '/api/v1/auth/login' && req.method === 'POST') {
    const b = await readBody(req);
    if (!USERS[b.username] || b.password !== PASSWORD) return err(res, 401, 'invalid_credentials', 'Invalid username or password.');
    return json(res, 200, { access_token: mkAccess(b.username), refresh_token: mkRefresh(b.username), token_type: 'bearer', expires_in: ACCESS_TTL_S, user: userObj(b.username) });
  }
  if (p === '/api/v1/auth/refresh' && req.method === 'POST') {
    const b = await readBody(req);
    const m = /^mock\.r\.([a-z]+)$/.exec(b.refresh_token || '');
    if (!m || !USERS[m[1]]) return err(res, 401, 'invalid_token', 'Refresh token is invalid.');
    return json(res, 200, { access_token: mkAccess(m[1]), refresh_token: mkRefresh(m[1]), token_type: 'bearer', expires_in: ACCESS_TTL_S });
  }
  if (p === '/api/v1/auth/logout' && req.method === 'POST') { res.writeHead(204); return res.end(); }

  // everything below needs a valid access token
  const user = userFromAccess(bearer(req));
  if (p.startsWith('/api/v1/') && !user) return err(res, 401, 'unauthorized', 'Missing, invalid or expired access token.');

  if (p === '/api/v1/auth/me') return json(res, 200, userObj(user));
  if (p === '/api/v1/settings/thresholds') return json(res, 200, THRESHOLDS);
  if (p === '/api/v1/assets/search') {
    const q = (url.searchParams.get('q') || '').toLowerCase();
    const limit = Number(url.searchParams.get('limit') || 20);
    const items = ASSETS.filter((a) => q && (a.asset_id.toLowerCase().includes(q) || a.name.toLowerCase().includes(q))).slice(0, limit).map((a) => ({ kind: 'asset', id: a.asset_id, ...a, feeder_id: null, substation_id: null, lat: null, lon: null }));
    return json(res, 200, { items, query: url.searchParams.get('q') || '' });
  }
  if (p === '/api/v1/assets') {
    const q = (url.searchParams.get('q') || '').toLowerCase();
    const size = Number(url.searchParams.get('page_size') || 25);
    const page = Number(url.searchParams.get('page') || 1);
    const hits = ASSETS.filter((a) => !q || a.asset_id.toLowerCase().includes(q) || a.name.toLowerCase().includes(q));
    return json(res, 200, { items: hits.slice((page - 1) * size, page * size), total: hits.length, page, page_size: size });
  }
  return err(res, 404, 'not_found', `No mock for ${req.method} ${p}`);
});

server.on('upgrade', (req, socket, head) => {
  const url = new URL(req.url, 'http://x');
  if (url.pathname !== '/ws/live') return socket.destroy();
  wss.handleUpgrade(req, socket, head, (ws) => {
    const u = userFromAccess(url.searchParams.get('token'));
    if (!u) { ws.close(4401, 'invalid token'); return; }
    wss.emit('connection', ws, req, u);
  });
});

server.listen(PORT, '127.0.0.1', () => console.log(`[mock] DEV-ONLY mock backend on http://127.0.0.1:${PORT} (users: ${Object.keys(USERS).join(', ')}; password ${PASSWORD})`));
export { server };
