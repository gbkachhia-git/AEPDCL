/**
 * Live data layer: one WebSocket to /ws/telemetry (docs/04 §7).
 *
 * Frames are buffered and flushed to React at ≤ 2 Hz via a `tick` counter so the UI never re-renders
 * per message (a default network emits several hundred messages per tick). Components read data through
 * the getter functions below after subscribing to `tick`.
 */
import { create } from 'zustand'
import { useAuth } from '../store/auth'
import type { Rec } from '../api/client'

export interface Envelope {
  msg_id?: string
  seq?: number
  ts: string
  emitted_at?: string
  source?: string
  asset_id: string
  asset_type: string
  quality?: string
  values: Rec
}

export interface SeriesPoint {
  t: number // epoch ms of sim `ts`
  v: Rec
}

const SERIES_CAP = 240
const FEED_CAP = 300

const latest = new Map<string, Envelope>()
const series = new Map<string, SeriesPoint[]>()
const events: Rec[] = []
const alarms: Rec[] = []
let lastStatus: Rec | null = null
let watched: string | null = null
let msgCount = 0
let lastMsgAt = 0

interface LiveState {
  tick: number
  connected: boolean
  /** bumped only when events/alarms arrive */
  feedTick: number
}

export const useLive = create<LiveState>(() => ({ tick: 0, connected: false, feedTick: 0 }))

export const getLatest = (id: string) => latest.get(id)
export const getLatestByType = (type: string): Envelope[] => {
  const out: Envelope[] = []
  latest.forEach((e) => {
    if (e.asset_type === type) out.push(e)
  })
  return out
}
export const getSeries = (id: string): SeriesPoint[] => series.get(id) ?? []
export const getLiveEvents = () => events
export const getLiveAlarms = () => alarms
export const getLiveStatus = () => lastStatus
export const liveStats = () => ({ msgCount, lastMsgAt, assets: latest.size })

/** Sum a field over the latest envelope of every asset of a type. */
export function sumLatest(type: string, key: string, pick?: (e: Envelope) => boolean): number | null {
  let s = 0
  let n = 0
  latest.forEach((e) => {
    if (e.asset_type !== type || (pick && !pick(e))) return
    const v = e.values?.[key]
    if (typeof v === 'number' && Number.isFinite(v)) {
      s += v
      n++
    }
  })
  return n ? s : null
}

/** Only the watched asset keeps a ring buffer (the Telemetry page sets this). */
export function watchAsset(id: string | null) {
  if (watched && watched !== id) series.delete(watched)
  watched = id
}

let buffer: Envelope[] = []
let feedDirty = false
let flushTimer: ReturnType<typeof setInterval> | null = null
let ws: WebSocket | null = null
let retry = 0
let retryTimer: ReturnType<typeof setTimeout> | null = null
let wantOpen = false

function pushFeed(list: Rec[], item: Rec) {
  list.unshift(item)
  if (list.length > FEED_CAP) list.length = FEED_CAP
  feedDirty = true
}

function handleFrame(raw: string) {
  let m: Rec
  try {
    m = JSON.parse(raw)
  } catch {
    return
  }
  const batch: Rec[] = Array.isArray(m) ? m : m.type === 'telemetry_batch' && Array.isArray(m.items) ? m.items : [m]
  for (const f of batch) {
    if (f.type === 'event') pushFeed(events, f.event ?? f)
    else if (f.type === 'alarm') pushFeed(alarms, f.alarm ?? f)
    else if (f.type === 'status') lastStatus = f.status ?? f
    else if (f.asset_id && f.values) {
      buffer.push(f as Envelope)
    }
  }
}

function flush() {
  const hadTelemetry = buffer.length > 0
  if (hadTelemetry) {
    for (const e of buffer) {
      const prev = latest.get(e.asset_id)
      // ignore out-of-order frames (seq is global & monotonic)
      if (prev && typeof prev.seq === 'number' && typeof e.seq === 'number' && e.seq < prev.seq) continue
      latest.set(e.asset_id, e)
      msgCount++
      lastMsgAt = Date.now()
      if (watched === e.asset_id) {
        const arr = series.get(e.asset_id) ?? []
        arr.push({ t: new Date(e.ts).getTime(), v: e.values })
        if (arr.length > SERIES_CAP) arr.shift()
        series.set(e.asset_id, arr)
      }
    }
    buffer = []
  }
  if (hadTelemetry || feedDirty) {
    useLive.setState((s) => ({ tick: s.tick + 1, feedTick: feedDirty ? s.feedTick + 1 : s.feedTick }))
    feedDirty = false
  }
}

function url(): string | null {
  const token = useAuth.getState().token
  if (!token) return null
  const proto = location.protocol === 'https:' ? 'wss' : 'ws'
  return `${proto}://${location.host}/ws/telemetry?token=${encodeURIComponent(token)}`
}

function open() {
  const u = url()
  if (!u || !wantOpen) return
  let sock: WebSocket
  try {
    sock = new WebSocket(u)
  } catch {
    scheduleRetry()
    return
  }
  ws = sock
  // every handler ignores events from a socket that has since been replaced (React StrictMode double-mounts)
  sock.onopen = () => {
    if (ws !== sock) return
    retry = 0
    useLive.setState({ connected: true })
  }
  sock.onmessage = (ev) => {
    if (ws !== sock) return
    if (typeof ev.data === 'string') handleFrame(ev.data)
  }
  sock.onclose = () => {
    if (ws !== sock) return
    useLive.setState({ connected: false })
    ws = null
    scheduleRetry()
  }
  sock.onerror = () => {
    try {
      sock.close()
    } catch {
      /* ignore */
    }
  }
}

function scheduleRetry() {
  if (!wantOpen) return
  if (retryTimer) clearTimeout(retryTimer)
  const delay = Math.min(15000, 1000 * 2 ** Math.min(retry++, 4))
  retryTimer = setTimeout(open, delay)
}

export function connectLive() {
  if (wantOpen) return
  wantOpen = true
  if (!flushTimer) flushTimer = setInterval(flush, 500)
  open()
}

export function disconnectLive() {
  wantOpen = false
  if (retryTimer) clearTimeout(retryTimer)
  if (flushTimer) clearInterval(flushTimer)
  flushTimer = null
  try {
    ws?.close()
  } catch {
    /* ignore */
  }
  ws = null
  latest.clear()
  series.clear()
  events.length = 0
  alarms.length = 0
  buffer = []
  useLive.setState({ connected: false, tick: 0, feedTick: 0 })
}
