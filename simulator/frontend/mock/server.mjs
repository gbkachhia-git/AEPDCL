/**
 * DEV-ONLY MOCK of the Simulator API (docs/04) used to develop the portal UI without the real backend.
 * It is NOT the simulator: values are simple smooth functions, only meant to have the right *shapes*.
 *
 *   npm run mock                         -> http://localhost:8011  (ws://localhost:8011/ws/telemetry)
 *   SIM_API_TARGET=http://localhost:8011 npm run dev
 *
 * Never shipped in the Docker image.
 */
import http from 'node:http'
import crypto from 'node:crypto'
import { WebSocketServer } from 'ws'

const PORT = Number(process.env.PORT || 8011)
const nowIso = (t = Date.now()) => new Date(t).toISOString()
const uid = () => crypto.randomUUID()

/* ---------------------------------- network ---------------------------------- */
const C = { lat: 18.5204, lon: 73.8567 }
let net, seq = 1000
function buildNetwork() {
  const subs = [], ptrs = [], feeders = [], dts = [], meters = [], der = [], switches = []
  const mk = (a) => a
  for (let s = 1; s <= 4; s++) {
    const id = `SS${String(s).padStart(2, '0')}`
    const lat = C.lat + (s - 2.5) * 0.06, lon = C.lon + ((s % 2) - 0.5) * 0.12
    subs.push(mk({ asset_id: id, name: `Substation ${id}`, asset_type: 'substation', lat, lon, voltage_kv: 33, zone: s <= 2 ? 'Z1' : 'Z2' }))
    for (let p = 1; p <= 3; p++) ptrs.push(mk({ asset_id: `PTR-${id}-${p}`, name: `PTR ${id}-${p}`, asset_type: 'power_transformer', substation_id: id, rated_kva: 10000, lat: lat + 0.002 * p, lon: lon + 0.002 }))
    for (let f = 1; f <= 2; f++) {
      const fid = `FDR-${id}-${String(f).padStart(2, '0')}`
      const ang = (f === 1 ? 0.6 : 2.4) + s
      const line = [[lon, lat]]
      feeders.push(mk({ asset_id: fid, name: `Feeder ${fid}`, asset_type: 'feeder', substation_id: id, rated_a: 300, energised: true, line }))
      switches.push(mk({ asset_id: `CB-${fid}`, name: `Head breaker ${fid}`, asset_type: 'circuit_breaker', substation_id: id, feeder_id: fid, state: 'closed', lat: lat + 0.001, lon }))
      switches.push(mk({ asset_id: `ISO-${fid}`, name: `Isolator ${fid}`, asset_type: 'isolator', substation_id: id, feeder_id: fid, state: 'closed', lat: lat + 0.0012, lon }))
      for (let d = 1; d <= 3; d++) {
        const did = `DT-${String(dts.length + 1).padStart(4, '0')}`
        const dl = lat + Math.cos(ang) * 0.012 * d, dn = lon + Math.sin(ang) * 0.012 * d
        line.push([dn, dl])
        dts.push(mk({ asset_id: did, name: `DT ${did}`, asset_type: 'distribution_transformer', substation_id: id, feeder_id: fid, rated_kva: [200, 315, 500][d - 1], lat: dl, lon: dn, base: 0.55 + 0.3 * ((dts.length * 7) % 10) / 10 }))
        for (let m = 1; m <= 2; m++) meters.push(mk({ asset_id: `MTR-${String(meters.length + 1).padStart(6, '0')}`, name: `Meter ${meters.length + 1}`, asset_type: 'smart_meter', dt_id: did, feeder_id: fid, lat: dl + 0.0004 * m, lon: dn + 0.0004 }))
        if (d < 3) switches.push(mk({ asset_id: `SW-${fid}-${String(d).padStart(2, '0')}`, name: `Sectionaliser ${fid}-${d}`, asset_type: 'switch', substation_id: id, feeder_id: fid, state: 'closed', lat: dl + 0.0005, lon: dn }))
      }
    }
  }
  for (let i = 1; i <= 3; i++) der.push(mk({ asset_id: `SOL-${String(i).padStart(2, '0')}`, name: `Solar ${i}`, asset_type: 'solar_pv', lat: C.lat + i * 0.02 - 0.05, lon: C.lon + 0.05, rated_kw: 500 }))
  der.push(mk({ asset_id: 'BESS-01', name: 'BESS 1', asset_type: 'bess', lat: C.lat, lon: C.lon + 0.01, rated_kw: 1000 }))
  switches.push(mk({ asset_id: 'SW-TIE-001', name: 'Tie FDR-SS01-01 / FDR-SS01-02', asset_type: 'switch', normally_open: true, substation_id: 'SS01', feeder_id: 'FDR-SS01-01', state: 'open', lat: C.lat - 0.08, lon: C.lon - 0.05 }))
  switches.push(mk({ asset_id: 'SW-TIE-002', name: 'Tie FDR-SS03-01 / FDR-SS03-02', asset_type: 'switch', normally_open: true, substation_id: 'SS03', feeder_id: 'FDR-SS03-01', state: 'open', lat: C.lat + 0.04, lon: C.lon + 0.05 }))
  return { subs, ptrs, feeders, dts, meters, der, switches }
}
net = buildNetwork()
const all = () => [...net.subs, ...net.ptrs, ...net.feeders, ...net.dts, ...net.meters, ...net.der, ...net.switches]
let config = { regions: 1, zones: 2, circles: 4, divisions: 8, subdivisions_per_division: 2, substations: 4, power_transformers_per_substation: 3, feeders: 8, distribution_transformers: 24, meters: 48, consumers: 48, solar: 3, bess: 1, category_mix: { residential: 0.5, commercial: 0.2, industrial: 0.2, agricultural: 0.1 }, centre_lat: 18.5204, centre_lon: 73.8567, radius_km: 25, seed: 42 }

/* ---------------------------------- state ---------------------------------- */
const sim = { state: 'running', speed: 1, tick_s: 5, meter_interval_s: 60, t0: Date.now(), simBase: Date.now(), mqtt: 0 }
const simTime = () => sim.state === 'running' ? sim.simBase + (Date.now() - sim.t0) * sim.speed : sim.simBase
const freeze = () => { sim.simBase = simTime(); sim.t0 = Date.now() }
let scenarios = [], events = [], alarms = [], switchLog = [], received = [], jobs = {}, playback = false, receiverMode = { mode: 'normal' }
let eventId = 0, alarmId = 0, scnId = 0, rcpId = 100
let lastMainCall = 0
const users = [{ id: 1, username: 'simadmin', role: 'sim_admin', is_active: true, created_at: nowIso() }, { id: 2, username: 'simoperator', role: 'sim_operator', is_active: true, created_at: nowIso() }, { id: 3, username: 'simviewer', role: 'sim_viewer', is_active: true, created_at: nowIso() }]
let apiKeys = [{ id: 1, name: 'default-main-app', prefix: 'sim-demo-…', scopes: ['read', 'publish', 'control'], created_at: nowIso(), last_used_at: null }]
const ev = (type, severity, asset_id, title, details = {}) => { const e = { event_id: ++eventId, ts: nowIso(simTime()), type, severity, asset_id, title, details }; events.push(e); broadcast({ type: 'event', event: e }); return e }
const addAlarm = (asset_id, type, severity, value, threshold, unit, message) => {
  if (alarms.some((a) => a.asset_id === asset_id && a.type === type && a.state === 'active')) return
  const a = { alarm_id: ++alarmId, raised_at: nowIso(simTime()), cleared_at: null, state: 'active', asset_id, type, severity, value, threshold, unit, message, acked: false }
  alarms.push(a); broadcast({ type: 'alarm', alarm: a })
}
received.push({ receipt_id: 'RCP-20261111-000001', message_id: uid(), target_system: 'SCADA', kind: 'overload_prediction', severity: 'high', asset_id: 'DT-0007', title: 'Predicted overload in 40 min (mock sample)', received_at: nowIso(Date.now() - 600000), latency_ms: 4, checksum: 'sha256:' + crypto.randomBytes(32).toString('hex'), body: { schema_version: '1.0', note: 'mock sample' } })

/* ---------------------------------- physics (toy) ---------------------------------- */
let tOverride = null // used by the history route to evaluate the toy model at past instants
const hour = () => { const d = new Date((tOverride ?? simTime()) + 5.5 * 3600e3); return d.getUTCHours() + d.getUTCMinutes() / 60 }
const dayShape = (h) => 0.55 + 0.25 * Math.exp(-((h - 20) ** 2) / 6) + 0.15 * Math.exp(-((h - 9) ** 2) / 8)
const scnFor = (id) => scenarios.filter((s) => s.state === 'running' && (s.target_asset_id === id || !s.target_asset_id))
function dtLoad(dt) {
  let mult = 1
  for (const s of scnFor(dt.asset_id)) if (s.code === 'transformer_overload' || s.code === 'sudden_load_increase') mult *= (s.params?.target_loading_pct || 130) / 100 / Math.max(0.3, dayShape(hour()) * dt.base * 1.4)
  const fd = net.feeders.find((f) => f.asset_id === dt.feeder_id)
  if (fd && !fd.energised) return 0
  return dt.rated_kva * dayShape(hour()) * dt.base * 1.25 * mult
}
function envelope(a) {
  const base = { msg_id: uid(), seq: ++seq, ts: nowIso(simTime()), emitted_at: nowIso(), source: 'SIM-SCADA', asset_id: a.asset_id, asset_type: a.asset_type, quality: 'good' }
  const h = hour(); const n = Math.sin(Date.now() / 7000 + a.asset_id.length) * 0.004
  let v = {}
  if (a.asset_type === 'distribution_transformer') {
    const s = dtLoad(a), p = s * 0.95
    const vpu = s === 0 ? 0 : 1.0 - 0.04 * (s / a.rated_kva) + n
    v = { v_r: vpu * 230, v_y: vpu * 229, v_b: vpu * 231, v_pu: vpu, i_r: s / 0.4 / 1.732 * 1.02, i_y: s / 0.4 / 1.732, i_b: s / 0.4 / 1.732 * 0.97, i_unbalance_pct: 3.1, p_kw: p, q_kvar: s * 0.31, s_kva: s, pf: s ? 0.95 : 0, loading_pct: (s / a.rated_kva) * 100, temp_c: 35 + 55 * (s / a.rated_kva) ** 2, energy_kwh: (simTime() / 3.6e6) * p / 1000 }
  } else if (a.asset_type === 'feeder') {
    const dts = net.dts.filter((d) => d.feeder_id === a.asset_id); const s = dts.reduce((x, d) => x + dtLoad(d), 0) * 1.03
    const vpu = a.energised === false ? 0 : 1.0 - 0.05 * (s / 3000) + n
    v = { v_ll_kv: vpu * 11, v_pu: vpu, i_avg_a: s / 11 / 1.732, p_kw: s * 0.95, q_kvar: s * 0.31, s_kva: s, pf: s ? 0.95 : 0, loading_pct: (s / 11 / 1.732 / a.rated_a) * 100, energy_kwh: (simTime() / 3.6e6) * s }
  } else if (a.asset_type === 'substation') {
    const s = net.feeders.filter((f) => f.substation_id === a.asset_id).reduce((x, f) => x + (envelope_cache(f).s_kva || 0), 0)
    v = { v_ll_kv: 11.02, v_pu: 1.002, freq_hz: 50 + n * 5, p_kw: s * 0.95, q_kvar: s * 0.31, s_kva: s, pf: 0.95, loading_pct: (s / 30000) * 100, energy_kwh: (simTime() / 3.6e6) * s }
  } else if (a.asset_type === 'power_transformer') {
    const s = net.feeders.filter((f) => f.substation_id === a.substation_id).reduce((x, f) => x + (envelope_cache(f).s_kva || 0), 0) / 3
    v = { v_ll_kv: 11.0, v_pu: 1.0, i_r: s / 11 / 1.732, i_y: s / 11 / 1.732, i_b: s / 11 / 1.732, p_kw: s * 0.95, q_kvar: s * 0.31, s_kva: s, pf: 0.95, loading_pct: (s / a.rated_kva) * 100, temp_c: 40 + 40 * (s / a.rated_kva) ** 2, tap_pos: 0 }
  } else if (a.asset_type === 'smart_meter') {
    const d = net.dts.find((x) => x.asset_id === a.dt_id); const p = dtLoad(d) * 0.9 / 10
    v = { v_r: 228 + n * 100, p_kw: p, q_kvar: p * 0.3, pf: 0.96, energy_kwh: (simTime() / 3.6e6) * p, supply_ok: p > 0, comm_ok: true }
  } else if (a.asset_type === 'solar_pv') {
    const irr = Math.max(0, Math.sin(((h - 6) / 12) * Math.PI)) * 900
    v = { p_kw: a.rated_kw * (irr / 1000) * 0.85, q_kvar: 0, irradiance_wm2: irr, module_temp_c: 25 + irr / 30, ambient_temp_c: 30, availability_pct: 100, energy_kwh: (simTime() / 3.6e6) * 100 }
  } else if (a.asset_type === 'bess') {
    const p = h > 18 && h < 22 ? 400 : h > 10 && h < 14 ? -300 : 0
    v = { p_kw: p, q_kvar: 0, soc_pct: 55 + 20 * Math.sin(h / 4), mode: p > 0 ? 'discharging' : p < 0 ? 'charging' : 'idle', energy_kwh: 1200 }
  }
  return { ...base, values: v }
}
const cache = new Map(); let cacheAt = 0
function envelope_cache(a) { if (Date.now() - cacheAt > 500) { cache.clear(); cacheAt = Date.now() } if (!cache.has(a.asset_id)) cache.set(a.asset_id, envelope(a).values); return cache.get(a.asset_id) }
const telemetryAssets = () => [...net.subs, ...net.ptrs, ...net.feeders, ...net.dts, ...net.meters, ...net.der]
const meterOk = (a) => !scenarios.some((s) => s.state === 'running' && s.code === 'communication_failure' && (s.target_asset_id === a.asset_id || s.target_asset_id === a.substation_id))

/* ---------------------------------- catalog ---------------------------------- */
const sev = ['low', 'medium', 'high', 'critical']
const mkc = (code, name, description, target_types, params = [], dur = 600) => ({ code, name, description, target_types, requires_target: target_types.length > 0, default_duration_s: dur, severity_levels: sev, params })
const catalog = [
  mkc('normal', 'Normal Grid Operation', 'Baseline operation: stops all scenarios and restores the baseline.', [], [], null),
  mkc('transformer_overload', 'Transformer Overloading', 'Drive a transformer above its rating; temperature rises through the thermal model.', ['distribution_transformer', 'power_transformer'], [{ key: 'target_loading_pct', label: 'Target loading', type: 'number', default: 125, min: 90, max: 200, unit: '%' }, { key: 'ramp_s', label: 'Ramp time', type: 'number', default: 60, min: 0, max: 3600, unit: 's' }]),
  mkc('feeder_overload', 'Feeder Overloading', 'Raise feeder current beyond conductor rating.', ['feeder'], [{ key: 'target_loading_pct', label: 'Target loading', type: 'number', default: 115, min: 90, max: 200, unit: '%' }]),
  mkc('low_voltage', 'Low Voltage', 'Depress voltage along a feeder (high load / OLTC stuck).', ['feeder', 'substation'], [{ key: 'voltage_pu', label: 'Target voltage', type: 'number', default: 0.91, min: 0.8, max: 0.97, unit: 'pu' }]),
  mkc('high_voltage', 'High Voltage', 'Raise voltage (light load with solar back-feed).', ['feeder', 'substation'], [{ key: 'voltage_pu', label: 'Target voltage', type: 'number', default: 1.08, min: 1.03, max: 1.2, unit: 'pu' }]),
  mkc('feeder_outage', 'Feeder Outage', 'Trip the head breaker; downstream DTs and meters lose supply.', ['feeder'], [{ key: 'fault_type', label: 'Fault type', type: 'select', default: 'earth_fault', options: ['earth_fault', 'phase_fault', 'conductor_break'] }]),
  mkc('transformer_failure', 'Transformer Failure', 'Fail a transformer (internal fault).', ['distribution_transformer', 'power_transformer'], [], 900),
  mkc('communication_failure', 'Communication Failure', 'Stop publishing telemetry for the target assets.', ['substation', 'feeder', 'distribution_transformer'], [{ key: 'include_downstream', label: 'Include downstream assets', type: 'boolean', default: true }]),
  mkc('high_technical_losses', 'High Technical Losses', 'Increase I²R losses (poor conductor / joints).', ['feeder'], [{ key: 'loss_factor', label: 'Loss multiplier', type: 'number', default: 2.5, min: 1, max: 8 }]),
  mkc('abnormal_power_factor', 'Abnormal Power Factor', 'Lagging reactive load drives power factor down.', ['feeder', 'distribution_transformer'], [{ key: 'pf', label: 'Target PF', type: 'number', default: 0.72, min: 0.4, max: 0.89 }]),
  mkc('solar_fluctuation', 'Solar Generation Fluctuation', 'Cloud transients on solar output.', ['solar_pv'], [{ key: 'depth_pct', label: 'Dip depth', type: 'number', default: 60, min: 10, max: 100, unit: '%' }]),
  mkc('sudden_load_increase', 'Sudden Load Increase', 'Step increase in demand on a feeder.', ['feeder', 'distribution_transformer'], [{ key: 'increase_pct', label: 'Increase', type: 'number', default: 40, min: 5, max: 200, unit: '%' }]),
  mkc('frequency_deviation', 'Frequency Deviation', 'System-wide frequency excursion.', [], [{ key: 'frequency_hz', label: 'Target frequency', type: 'number', default: 49.4, min: 47, max: 52, unit: 'Hz' }], 300),
  mkc('multi_event', 'Multiple Simultaneous Grid Events', 'Combination of overload, voltage and communication events.', [], [{ key: 'events', label: 'Number of events', type: 'number', default: 3, min: 2, max: 6 }], 900),
]

/* ---------------------------------- http ---------------------------------- */
const send = (res, code, body) => { res.writeHead(code, { 'content-type': 'application/json' }); res.end(JSON.stringify(body)) }
const readBody = (req) => new Promise((r) => { let b = ''; req.on('data', (c) => (b += c)); req.on('end', () => { try { r(b ? JSON.parse(b) : {}) } catch { r({}) } }) })
const roleOf = (req) => { const a = req.headers.authorization || ''; if (a.startsWith('Bearer mock.')) return users.find((u) => u.username === a.slice(12))?.role; if (req.headers['x-api-key']) return 'sim_admin'; return null }
const checksum = (o) => 'sha256:' + crypto.createHash('sha256').update(JSON.stringify(o)).digest('hex')
const q = (url) => Object.fromEntries(url.searchParams)
const page = (arr, p) => arr.slice(Number(p.offset || 0), Number(p.offset || 0) + Number(p.limit || 100))

function switchCmd(b) {
  const a = net.switches.find((s) => s.asset_id === b.asset_id)
  const validation = []; const reasons = []
  if (!a) return { status: 'rejected', asset_id: b.asset_id, reasons: ['Asset not found or not switchable'], validation: [{ rule: 'asset_exists', passed: false, message: 'Unknown asset' }] }
  validation.push({ rule: 'asset_switchable', passed: true, message: `${a.asset_type} is switchable` })
  const target = b.action === 'open' ? 'open' : 'closed'
  if (a.state === target) { reasons.push(`${a.asset_id} is already ${a.state}`); validation.push({ rule: 'idempotent', passed: false, message: reasons[0] }) } else validation.push({ rule: 'idempotent', passed: true, message: 'State change required' })
  if (a.asset_type === 'isolator' && b.action === 'open') { const cb = net.switches.find((s) => s.asset_id === 'CB-' + a.feeder_id); const ok = cb?.state === 'open'; validation.push({ rule: 'isolator_no_load', passed: ok, message: ok ? 'Breaker is open' : `Open ${cb?.asset_id} first (isolators are no-load devices)` }); if (!ok) reasons.push('Isolator may only be operated with its breaker open') }
  if (a.normally_open && b.action === 'close') { validation.push({ rule: 'radial_rule', passed: true, message: 'One side de-energised or loop approved', level: 'warning' }) }
  const failed = validation.some((v) => !v.passed)
  const res = { command_id: b.command_id || uid(), asset_id: a.asset_id, status: failed ? 'rejected' : b.dry_run ? 'simulated' : 'executed', new_state: failed ? a.state : target, reasons, validation, affected_assets: net.dts.filter((d) => d.feeder_id === a.feeder_id).map((d) => d.asset_id), restored_assets: [], de_energized_assets: [], executed_at: nowIso(simTime()), requested_by: b.requested_by, reason: b.reason, action: b.action }
  if (!failed && !b.dry_run) {
    a.state = target
    const fd = net.feeders.find((f) => f.asset_id === a.feeder_id)
    if (a.asset_type === 'circuit_breaker' && fd) { fd.energised = target === 'closed'; if (target === 'open') res.de_energized_assets = res.affected_assets; else res.restored_assets = res.affected_assets }
    ev('switching', 'info', a.asset_id, `${a.asset_id} ${target}`, { by: b.requested_by })
  }
  if (!b.dry_run || failed) switchLog.unshift(res)
  return res
}

const routes = []
const R = (m, p, h) => routes.push([m, new RegExp('^/api/v1' + p + '$'), h])
R('GET', '/health', () => [200, { status: 'ok', version: 'mock', time: nowIso() }])
R('POST', '/auth/login', ({ body }) => { const u = users.find((x) => x.username === body.username); return u && body.password === 'Sim@12345' && u.is_active ? [200, { access_token: 'mock.' + u.username, token_type: 'bearer', expires_in: 28800, user: { id: u.id, username: u.username, role: u.role } }] : [401, { detail: 'Invalid username or password' }] })
R('GET', '/auth/me', ({ role, req }) => [200, users.find((u) => 'Bearer mock.' + u.username === req.headers.authorization) ?? { username: 'api', role }])
R('GET', '/sim/status', () => {
  const t = telemetryAssets(); const subs = net.subs.map((s) => envelope_cache(s))
  const dem = subs.reduce((x, v) => x + (v.p_kw || 0), 0); const gen = net.der.reduce((x, a) => x + Math.max(0, envelope_cache(a).p_kw || 0), 0)
  return [200, { state: sim.state, sim_time: nowIso(simTime()), wall_time: nowIso(), speed: sim.speed, tick_s: sim.tick_s, meter_interval_s: sim.meter_interval_s, mqtt: { connected: true, host: 'localhost:1883 (mock)', published_total: sim.mqtt, last_publish_at: nowIso() }, ws_clients: wss.clients.size, counts: { substations: net.subs.length, feeders: net.feeders.length, power_transformers: net.ptrs.length, distribution_transformers: net.dts.length, meters: net.meters.length, consumers: net.meters.length, solar: net.der.filter((d) => d.asset_type === 'solar_pv').length, bess: net.der.filter((d) => d.asset_type === 'bess').length, switches: net.switches.length }, totals: { demand_kw: dem, demand_kvar: dem * 0.33, generation_kw: gen, active_alarms: alarms.filter((a) => a.state === 'active').length, active_outages: net.feeders.filter((f) => !f.energised).length, active_scenarios: scenarios.filter((s) => ['running', 'paused'].includes(s.state)).length }, main_app: { last_api_call_at: lastMainCall ? nowIso(lastMainCall) : null, last_ingest_seen_at: lastMainCall ? nowIso(lastMainCall) : null, connected: Date.now() - lastMainCall < 60000 } }]
})
for (const [op, st] of [['start', 'running'], ['resume', 'running'], ['pause', 'paused'], ['stop', 'stopped']]) R('POST', '/sim/' + op, () => { freeze(); sim.state = st; ev('sim_state', 'info', null, `Simulator ${st}`); return [200, { state: st }] })
R('POST', '/sim/speed', ({ body }) => { freeze(); sim.speed = Math.max(0.1, Math.min(3600, Number(body.factor) || 1)); return [200, { speed: sim.speed }] })
R('GET', '/sim/config', () => [200, { tick_s: sim.tick_s, meter_interval_s: sim.meter_interval_s, timezone: 'Asia/Kolkata', noise_level: 0.02 }])
R('GET', '/network/config', () => [200, config])
R('PUT', '/network/config', ({ body }) => { config = body; return [200, config] })
R('POST', '/network/generate', ({ body }) => { if (!body.confirm) return [400, { detail: 'confirm=true required' }]; if (body.config) config = body.config; scenarios = []; net = buildNetwork(); ev('sim_state', 'info', null, 'Network regenerated'); return [200, { counts: { substations: net.subs.length, feeders: net.feeders.length, distribution_transformers: net.dts.length } }] })
R('GET', '/network/hierarchy', () => [200, { unit_id: 'DISCOM-01', name: 'Synthetic DISCOM', level: 'discom', level_labels: { region: 'Region', zone: 'Zone', circle: 'Circle', division: 'Division', subdivision: 'Sub-division', substation: 'Substation' }, children: [{ unit_id: 'R1', name: 'Region 1', level: 'region', children: ['Z1', 'Z2'].map((z) => ({ unit_id: z, name: `Zone ${z.slice(1)}`, level: 'zone', counts: { substations: net.subs.filter((s) => s.zone === z).length }, children: net.subs.filter((s) => s.zone === z).map((s) => ({ asset_id: s.asset_id, name: s.name, level: 'substation', counts: { feeders: net.feeders.filter((f) => f.substation_id === s.asset_id).length, dts: net.dts.filter((d) => d.substation_id === s.asset_id).length }, children: net.feeders.filter((f) => f.substation_id === s.asset_id).map((f) => ({ asset_id: f.asset_id, name: f.name, level: 'feeder', counts: { dts: net.dts.filter((d) => d.feeder_id === f.asset_id).length }, children: [] })) })) })) }] }])
R('GET', '/network/assets', ({ p }) => { let r = all(); if (p.type) r = r.filter((a) => a.asset_type === p.type); if (p.substation_id) r = r.filter((a) => a.substation_id === p.substation_id); if (p.q) r = r.filter((a) => (a.asset_id + a.name).toLowerCase().includes(p.q.toLowerCase())); return [200, { items: page(r.map(({ line, base, ...a }) => a), p), total: r.length }] })
R('GET', '/network/assets/([^/]+)', ({ m }) => { const a = all().find((x) => x.asset_id === decodeURIComponent(m[1])); if (!a) return [404, { detail: 'not found' }]; const { line, base, ...r } = a; return [200, { ...r, synthetic: true }] })
R('GET', '/gis/features', () => [200, { type: 'FeatureCollection', features: all().map((a) => a.line ? { type: 'Feature', properties: { asset_id: a.asset_id, name: a.name, asset_type: a.asset_type, energised: a.energised }, geometry: { type: 'LineString', coordinates: a.line } } : { type: 'Feature', properties: { asset_id: a.asset_id, name: a.name, asset_type: a.asset_type, state: a.state, normally_open: a.normally_open }, geometry: { type: 'Point', coordinates: [a.lon, a.lat] } }) }])
R('GET', '/telemetry/latest', ({ p }) => { let r = telemetryAssets(); if (p.asset_type) r = r.filter((a) => a.asset_type === p.asset_type); if (p.asset_id) r = r.filter((a) => a.asset_id === p.asset_id); r = r.filter(meterOk); return [200, { items: page(r.map(envelope), p), as_of_seq: seq }] })
R('GET', '/telemetry/history', ({ p }) => { const a = all().find((x) => x.asset_id === p.asset_id); if (!a) return [404, { detail: 'not found' }]; const to = new Date(p.to || simTime()).getTime(), from = new Date(p.from || to - 3600e3).getTime(); const step = { '5m': 300e3, '15m': 900e3, '1h': 3600e3 }[p.resolution] || 300e3; const pts = []; const f = p.fields || 'p_kw'; for (let t = from; t <= to; t += step) { tOverride = t; pts.push({ ts: nowIso(t), [f]: envelope(a).values[f] ?? null }) } tOverride = null; return [200, { asset_id: a.asset_id, resolution: p.resolution || '5m', points: pts }] })
R('GET', '/events', ({ p }) => { const r = events.filter((e) => e.event_id > Number(p.since_id || 0)); const items = r.slice(0, Number(p.limit || 100)); return [200, { items, next_since_id: items.length ? items[items.length - 1].event_id : Number(p.since_id || 0) }] })
R('GET', '/alarms', ({ p }) => { let r = alarms; if (p.state && p.state !== 'all') r = r.filter((a) => a.state === p.state); return [200, { items: [...r].reverse().slice(0, Number(p.limit || 100)) }] })
R('POST', '/alarms/(\\d+)/ack', ({ m }) => { const a = alarms.find((x) => x.alarm_id === Number(m[1])); if (a) a.acked = true; return [200, a ?? {}] })
R('GET', '/scenarios/catalog', () => [200, catalog])
R('POST', '/scenarios/start', ({ body }) => {
  const c = catalog.find((x) => x.code === body.code); if (!c) return [422, { detail: 'unknown scenario' }]
  if (c.requires_target && !body.target_asset_id) return [422, { detail: [{ loc: ['body', 'target_asset_id'], msg: 'target required' }] }]
  if (c.code === 'normal') { scenarios.forEach((s) => (s.state = 'stopped')); net.feeders.forEach((f) => (f.energised = true)); return [200, { scenario_id: 'SCN-0', state: 'stopped', effect_summary: 'baseline restored' }] }
  const s = { scenario_id: 'SCN-' + String(++scnId).padStart(4, '0'), code: c.code, name: c.name, target_asset_id: body.target_asset_id, severity: body.severity, state: 'running', started_at: nowIso(simTime()), duration_s: body.duration_s, params: body.params || {}, effect_summary: `${c.name} on ${body.target_asset_id ?? 'network'} (${body.severity})` }
  scenarios.push(s); ev('scenario_started', 'warning', s.target_asset_id, `${c.name} started`)
  if (c.code === 'feeder_outage') { const f = net.feeders.find((x) => x.asset_id === s.target_asset_id); if (f) { f.energised = false; const cb = net.switches.find((x) => x.asset_id === 'CB-' + f.asset_id); if (cb) cb.state = 'open'; ev('outage_started', 'critical', f.asset_id, `Outage on ${f.asset_id}`); addAlarm(f.asset_id, 'feeder_outage', 'critical', 0, 1, 'pu', `Feeder ${f.asset_id} tripped`) } }
  return [200, s]
})
const stopScn = (s) => { s.state = 'stopped'; ev('scenario_stopped', 'info', s.target_asset_id, `${s.name} stopped`) }
R('POST', '/scenarios/stop', ({ body }) => { scenarios.filter((s) => (body.all || s.scenario_id === body.scenario_id) && ['running', 'paused'].includes(s.state)).forEach(stopScn); return [200, { ok: true }] })
R('POST', '/scenarios/([^/]+)/(pause|resume|stop)', ({ m }) => { const s = scenarios.find((x) => x.scenario_id === m[1]); if (!s) return [404, { detail: 'not found' }]; if (m[2] === 'stop') stopScn(s); else s.state = m[2] === 'pause' ? 'paused' : 'running'; return [200, s] })
R('GET', '/scenarios', ({ p }) => [200, { items: scenarios.filter((s) => p.state === 'all' || ['running', 'paused'].includes(s.state)) }])
R('GET', '/scenarios/([^/]+)', ({ m }) => { const s = scenarios.find((x) => x.scenario_id === m[1]); return s ? [200, { ...s, effect_metrics: { target_loading_pct: s.target_asset_id ? Math.round(envelope(all().find((a) => a.asset_id === s.target_asset_id) || net.dts[0]).values.loading_pct ?? 0) : null, note: 'mock' } }] : [404, { detail: 'not found' }] })
R('GET', '/switching/switches', ({ p }) => { let r = net.switches; if (p.feeder_id) r = r.filter((s) => s.feeder_id === p.feeder_id); if (p.substation_id) r = r.filter((s) => s.substation_id === p.substation_id); return [200, { items: page(r, p) }] })
R('POST', '/switching/command', ({ body }) => { const r = switchCmd(body); return [r.status === 'rejected' ? 409 : 200, r] })
R('GET', '/switching/log', ({ p }) => [200, { items: switchLog.slice(0, Number(p.limit || 50)) }])
R('GET', '/switching/alternate-paths', ({ p }) => { const ties = net.switches.filter((s) => s.normally_open && s.feeder_id === p.feeder_id); return [200, { items: ties.map((t) => ({ tie_switch_id: t.asset_id, alternate_feeder_id: t.feeder_id.replace('-01', '-02'), spare_capacity_a: 118.4, spare_capacity_pct: 39.5, state: t.state })) }] })
R('POST', '/history/generate', ({ body }) => { const id = 'JOB-' + uid().slice(0, 6); jobs[id] = { t0: Date.now(), days: body.days }; return [202, { job_id: id }] })
R('GET', '/history/jobs/([^/]+)', ({ m }) => { const j = jobs[m[1]]; if (!j) return [404, { detail: 'no such job' }]; const pct = Math.min(100, ((Date.now() - j.t0) / 6000) * 100); return [200, { job_id: m[1], state: pct >= 100 ? 'done' : 'running', progress_pct: pct, rows_written: Math.round(pct * j.days * 2000) }] })
R('GET', '/history/coverage', () => [200, { from: nowIso(simTime() - 7 * 86400e3), to: nowIso(simTime()), rows: 1234567 }])
R('POST', '/history/playback', () => { playback = true; return [200, { state: 'running' }] })
R('POST', '/history/playback/stop', () => { playback = false; return [200, { state: 'stopped', was_running: playback }] })
const receive = (system) => ({ body, role }) => {
  if (receiverMode.mode === 'offline') return [503, { detail: 'receiver offline (fault injection)' }]
  if (receiverMode.mode === 'reject_next_n' && receiverMode.n > 0) { receiverMode.n--; return [500, { detail: 'rejected (fault injection)' }] }
  const dup = received.find((r) => r.message_id === body.message_id); if (dup) return [200, { ack: true, receipt_id: dup.receipt_id, duplicate: true, stored: true }]
  const r = { receipt_id: `RCP-${new Date().toISOString().slice(0, 10).replace(/-/g, '')}-${String(++rcpId).padStart(6, '0')}`, message_id: body.message_id || uid(), target_system: system || body.target_system, kind: body.kind, severity: body.severity, asset_id: body.asset_id, title: body.title, received_at: nowIso(), latency_ms: 3, checksum: checksum(body), body }
  received.unshift(r); return [200, { ack: true, receipt_id: r.receipt_id, message_id: r.message_id, target_system: r.target_system, stored: true, duplicate: false, received_at: r.received_at, checksum: r.checksum, latency_ms: 3 }]
}
R('POST', '/integration/receive-insight', receive())
for (const s of ['scada', 'oms', 'gis', 'ami', 'erp', 'assetmgmt', 'billing']) R('POST', `/${s}/inbox`, receive({ ami: 'MDMS', assetmgmt: 'ASSET' }[s] || s.toUpperCase()))
R('GET', '/integration/received', ({ p }) => [200, { items: received.filter((r) => !p.target_system || r.target_system === p.target_system).slice(0, Number(p.limit || 100)).map(({ body, ...r }) => r) }])
R('GET', '/integration/received/([^/]+)', ({ m }) => { const r = received.find((x) => x.receipt_id === m[1]); return r ? [200, r] : [404, { detail: 'not found' }] })
R('GET', '/integration/stats', () => { const by = {}; received.forEach((r) => (by[r.target_system] = (by[r.target_system] || 0) + 1)); return [200, { total_received: received.length, by_system: by, last_received_at: received[0]?.received_at ?? null, rejected: 0, avg_latency_ms: 3 }] })
R('PUT', '/integration/receiver-config', ({ body }) => { receiverMode = { ...body }; return [200, receiverMode] })
R('GET', '/admin/api-keys', () => [200, { items: apiKeys }])
R('POST', '/admin/api-keys', ({ body }) => { const k = { id: Date.now(), name: body.name, prefix: 'sim-' + crypto.randomBytes(2).toString('hex') + '…', scopes: body.scopes, created_at: nowIso(), last_used_at: null }; apiKeys.push(k); return [201, { ...k, key: 'sim-' + crypto.randomBytes(24).toString('hex') }] })
R('DELETE', '/admin/api-keys/([^/]+)', ({ m }) => { apiKeys = apiKeys.filter((k) => String(k.id) !== m[1]); return [200, { ok: true }] })
R('GET', '/admin/users', () => [200, { items: users }])
R('POST', '/admin/users', ({ body }) => { users.push({ id: Date.now(), username: body.username, role: body.role, is_active: true, created_at: nowIso() }); return [201, {}] })
R('PUT', '/admin/users/([^/]+)', ({ m, body }) => { const u = users.find((x) => String(x.id) === m[1]); if (u) Object.assign(u, body); return [200, u] })
R('DELETE', '/admin/users/([^/]+)', ({ m }) => { const i = users.findIndex((x) => String(x.id) === m[1]); if (i >= 0) users.splice(i, 1); return [200, {}] })

const server = http.createServer(async (req, res) => {
  const url = new URL(req.url, 'http://x'); const body = ['POST', 'PUT', 'PATCH'].includes(req.method) ? await readBody(req) : {}
  if (req.headers['x-api-key']) lastMainCall = Date.now()
  for (const [m, re, h] of routes) {
    if (m !== req.method) continue
    const mm = re.exec(url.pathname); if (!mm) continue
    const open = url.pathname.endsWith('/health') || url.pathname.endsWith('/auth/login')
    const role = roleOf(req)
    if (!open && !role) return send(res, 401, { detail: 'Not authenticated' })
    if (['POST', 'PUT', 'DELETE'].includes(req.method) && role === 'sim_viewer' && !open) return send(res, 403, { detail: 'Insufficient role' })
    if (url.pathname.includes('/admin/') && role !== 'sim_admin') return send(res, 403, { detail: 'Admin only' })
    const [code, out] = h({ req, body, p: q(url), m: mm, role })
    return send(res, code, out)
  }
  send(res, 404, { detail: 'Not found (mock)' })
})
const wss = new WebSocketServer({ noServer: true })
server.on('upgrade', (req, sock, head) => { const u = new URL(req.url, 'http://x'); if (u.pathname !== '/ws/telemetry') return sock.destroy(); wss.handleUpgrade(req, sock, head, (ws) => wss.emit('connection', ws)) })
const broadcast = (o) => { const s = JSON.stringify(o); for (const c of wss.clients) if (c.readyState === 1) c.send(s) }
setInterval(() => {
  if (sim.state !== 'running') return
  cache.clear()
  for (const a of telemetryAssets()) {
    if (a.asset_type === 'smart_meter' && Math.random() > 0.2) continue
    if (!meterOk(a)) continue
    const e = envelope(a); sim.mqtt++; broadcast(e)
    const l = e.values.loading_pct
    if (typeof l === 'number' && l > 100 && ['distribution_transformer', 'feeder', 'power_transformer'].includes(a.asset_type)) addAlarm(a.asset_id, 'overload', l > 120 ? 'critical' : 'major', +l.toFixed(1), 100, '%', `${a.asset_id} loading ${l.toFixed(0)} %`)
  }
  for (const a of alarms) if (a.state === 'active' && a.type === 'overload') { const t = all().find((x) => x.asset_id === a.asset_id); if (t && (envelope(t).values.loading_pct ?? 0) < 95) { a.state = 'cleared'; a.cleared_at = nowIso(simTime()) } }
  for (const s of scenarios) if (s.state === 'running' && s.duration_s && Date.parse(s.started_at) + s.duration_s * 1000 < simTime()) stopScn(s)
}, 2000)
ev('sim_state', 'info', null, 'Mock simulator started')
server.listen(PORT, () => console.log(`[mock] simulator API mock on http://localhost:${PORT}  (login: simadmin / Sim@12345)`))
