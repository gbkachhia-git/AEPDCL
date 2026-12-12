import { useQuery } from '@tanstack/react-query'
import { get, type Rec } from './client'
import { asItems } from '../lib/format'

export interface SimStatus {
  state: 'stopped' | 'running' | 'paused' | string
  sim_time?: string
  wall_time?: string
  speed?: number
  tick_s?: number
  meter_interval_s?: number
  mqtt?: { enabled?: boolean; connected?: boolean; host?: string; port?: number; published_total?: number; dropped_total?: number; last_publish_at?: string | number; last_error?: string | null }
  ws_clients?: number
  counts?: Rec
  totals?: Rec
  main_app?: { last_api_call_at?: string; last_ingest_seen_at?: string; connected?: boolean; client?: string }
  /** present while state === 'playback' */
  playback?: { state?: string; from?: string; to?: string; steps_total?: number; steps_done?: number; current_ts?: string; speed_minutes_per_minute?: number } | null
  seq?: number
  tick_ms_avg?: number
}

/** Shared, polled simulator status (every consumer reuses one request). */
export function useSimStatus(intervalMs = 3000) {
  return useQuery<SimStatus>({
    queryKey: ['sim-status'],
    queryFn: () => get<SimStatus>('/sim/status'),
    refetchInterval: intervalMs,
    staleTime: 1000,
  })
}

export function useAssets(type?: string, q?: string, enabled = true, extra: Rec = {}) {
  return useQuery({
    queryKey: ['assets', type ?? '', q ?? '', extra],
    queryFn: async () => asItems<Rec>(await get('/network/assets', { type, q, limit: 200, ...extra })),
    enabled,
    staleTime: 15000,
  })
}
