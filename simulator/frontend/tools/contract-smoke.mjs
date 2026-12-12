/**
 * Contract smoke test: checks that a running Simulator API returns the shapes the portal UI depends on
 * (docs/04_SIMULATOR_API_CONTRACT.md). Read-only except login. No dependencies (Node >= 22).
 *
 *   node tools/contract-smoke.mjs                     # http://localhost:8001  as simadmin
 *   BASE=http://localhost:8011 node tools/contract-smoke.mjs   # against the dev mock
 *
 * Prints one line per check: PASS | MISMATCH (contract says X, backend gave Y). Exit code 1 if any MISMATCH.
 */
const BASE = process.env.BASE || 'http://localhost:8001'
const USER = process.env.SIM_USER || 'simadmin'
const PASS = process.env.SIM_PASS || 'Sim@12345'
const api = (p) => `${BASE}/api/v1${p}`
let token = null
let bad = 0

const items = (d) => (Array.isArray(d) ? d : d?.items ?? d?.results ?? [])
const has = (o, ...keys) => keys.filter((k) => o == null || !(k in Object(o)))
function report(name, missing, note = '') {
  if (!missing.length) console.log(`PASS      ${name}${note ? '  — ' + note : ''}`)
  else {
    bad++
    console.log(`MISMATCH  ${name}: missing/invalid ${missing.join(', ')}`)
  }
}
async function call(method, path, body) {
  try {
    const r = await fetch(api(path), { method, headers: { 'content-type': 'application/json', ...(token ? { authorization: `Bearer ${token}` } : {}) }, body: body ? JSON.stringify(body) : undefined })
    const text = await r.text()
    let data
    try { data = text ? JSON.parse(text) : null } catch { data = text }
    return { status: r.status, data }
  } catch (e) {
    return { status: 0, data: String(e.cause?.code || e.message) }
  }
}
async function check(name, method, path, assertFn, body) {
  const { status, data } = await call(method, path, body)
  if (status < 200 || status >= 300) {
    bad++
    return console.log(`MISMATCH  ${name}: HTTP ${status} ${typeof data === 'string' ? data : JSON.stringify(data).slice(0, 120)}`)
  }
  let miss
  try { miss = assertFn(data) } catch (e) { miss = ['(assertion threw: ' + e.message + ')'] }
  report(name, miss)
  return data
}

const h = await call('GET', '/health')
if (h.status !== 200) { console.log(`Backend not reachable at ${BASE} (${h.status} ${h.data})`); process.exit(2) }
report('GET /health', has(h.data, 'status'))

const login = await call('POST', '/auth/login', { username: USER, password: PASS })
report('POST /auth/login', login.status === 200 ? has(login.data, 'access_token').concat(has(login.data?.user, 'username', 'role')) : [`HTTP ${login.status}`])
token = login.data?.access_token
if (!token) process.exit(2)

await check('GET /auth/me', 'GET', '/auth/me', (d) => (d && (d.username || d.name) ? has(d, 'role') : ['username|name', ...has(d, 'role')]))
const st = await check('GET /sim/status', 'GET', '/sim/status', (d) => [
  ...has(d, 'state', 'sim_time', 'speed', 'tick_s', 'meter_interval_s', 'mqtt', 'counts', 'totals', 'main_app'),
  ...has(d?.mqtt, 'connected', 'published_total'), ...has(d?.counts, 'substations', 'feeders', 'power_transformers', 'distribution_transformers', 'meters', 'consumers', 'solar', 'bess', 'switches'),
  ...has(d?.totals, 'demand_kw', 'generation_kw', 'active_alarms', 'active_outages', 'active_scenarios'), ...has(d?.main_app, 'connected'),
])
// backend answers { config, defaults, counts } (docs/04 section 12); the UI unwraps .config
await check('GET /network/config', 'GET', '/network/config', (d) => { const c = d?.config ?? d; return [...has(c, 'substations', 'feeders', 'distribution_transformers', 'meters', 'category_mix'), ...(d?.config ? has(d, 'defaults', 'counts') : [])] })
await check('GET /network/hierarchy', 'GET', '/network/hierarchy', (d) => (d && (d.children || Array.isArray(d)) ? [] : ['children[]']))

const subs = await check('GET /network/assets?type=substation', 'GET', '/network/assets?type=substation&limit=5', (d) => (items(d).length && has(items(d)[0], 'asset_id', 'asset_type').length === 0 ? [] : ['items[] with asset_id,asset_type']))
const sid = items(subs)[0]?.asset_id
if (sid) await check(`GET /network/assets/${sid}`, 'GET', `/network/assets/${sid}`, (d) => has(d, 'asset_id', 'asset_type'))
await check('GET /gis/features', 'GET', '/gis/features', (d) => (d?.type === 'FeatureCollection' && d.features?.length && has(d.features[0], 'geometry', 'properties').length === 0 && has(d.features[0].properties, 'asset_id', 'asset_type').length === 0 ? [] : ['FeatureCollection with properties.asset_id/asset_type']))
const lat = await check('GET /telemetry/latest?asset_type=feeder', 'GET', '/telemetry/latest?asset_type=feeder&limit=3', (d) => (items(d).length ? has(items(d)[0], 'asset_id', 'asset_type', 'ts', 'values', 'seq') : ['no telemetry (is the simulator running?)']))
const fid = items(lat)[0]?.asset_id
if (fid) {
  const to = st?.sim_time ?? new Date().toISOString()
  const from = new Date(new Date(to).getTime() - 6 * 3600e3).toISOString()
  await check('GET /telemetry/history', 'GET', `/telemetry/history?asset_id=${fid}&from=${from}&to=${to}&resolution=15m&fields=p_kw`, (d) => (Array.isArray(d?.points) ? (d.points.length ? has(d.points[0], 'ts') : []) : ['points[]']))
}
await check('GET /events', 'GET', '/events?limit=5', (d) => (Array.isArray(items(d)) ? [] : ['items[]']))
await check('GET /alarms', 'GET', '/alarms?state=all&limit=5', (d) => (Array.isArray(items(d)) ? [] : ['items[]']))
const cat = await check('GET /scenarios/catalog', 'GET', '/scenarios/catalog', (d) => (Array.isArray(items(d)) && items(d).length >= 14 ? items(d).flatMap((c) => has(c, 'code', 'name', 'target_types', 'requires_target', 'params')) : [`expected >= 14 scenarios, got ${items(d).length}`]))
console.log(`          scenario codes: ${items(cat).map((c) => c.code).join(', ')}`)
await check('GET /scenarios?state=active', 'GET', '/scenarios?state=active', (d) => (Array.isArray(items(d)) ? [] : ['items[]']))
const sw = await check('GET /switching/switches', 'GET', '/switching/switches?limit=5', (d) => (items(d).length ? has(items(d)[0], 'asset_id', 'state', 'asset_type') : ['no switches']))
await check('GET /switching/log', 'GET', '/switching/log?limit=5', (d) => (Array.isArray(items(d)) ? [] : ['items[]']))
const sfeed = items(sw)[0]?.feeder_id
if (sfeed) await check('GET /switching/alternate-paths', 'GET', `/switching/alternate-paths?feeder_id=${sfeed}`, (d) => (Array.isArray(d?.paths) ? (d.paths.length ? has(d.paths[0], 'tie_switch_id', 'tie_state', 'neighbour_feeder_id', 'feasible') : []) : ['paths[]']))
await check('GET /history/coverage', 'GET', '/history/coverage', (d) => has(d, 'from', 'to', 'rows'))
await check('GET /integration/stats', 'GET', '/integration/stats', (d) => has(d, 'total_received', 'per_system'))
await check('GET /integration/received', 'GET', '/integration/received?limit=5', (d) => (Array.isArray(items(d)) ? [] : ['items[]']))
await check('GET /admin/api-keys', 'GET', '/admin/api-keys', (d) => (Array.isArray(items(d)) ? [] : ['items[]']))
await check('GET /admin/users', 'GET', '/admin/users', (d) => (Array.isArray(items(d)) ? [] : ['items[]']))

// WebSocket stream (global WebSocket in Node >= 22)
await new Promise((resolve) => {
  const u = BASE.replace(/^http/, 'ws') + `/ws/telemetry?token=${encodeURIComponent(token)}`
  let got = 0, sample = null
  const ws = new WebSocket(u)
  let helloSeen = false
  const done = (note) => { try { ws.close() } catch {} ; report('WS /ws/telemetry', got > 0 ? has(sample, 'asset_id', 'values') : [note || 'no frames within 15 s (simulator stopped?)']); resolve() }
  ws.onmessage = (e) => { let m; try { m = JSON.parse(e.data) } catch { return } ; if (m?.type === 'hello') { helloSeen = true; return } ; if (!m?.asset_id) return ; got++; if (!sample) sample = m ; if (got >= 3) done() }
  ws.onerror = () => done('connection error')
  setTimeout(() => done(), 15000)
})

console.log(bad ? `\n${bad} MISMATCH(es) — record them under docs/04 §12 (contract wins).` : '\nAll contract checks passed.')
process.exit(bad ? 1 : 0)
