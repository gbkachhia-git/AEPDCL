/** Pure formatting helpers (no React). */

const isNum = (v: unknown): v is number => typeof v === 'number' && Number.isFinite(v)

/** ISO string | epoch seconds | epoch milliseconds → epoch ms (NaN if unusable). The simulator mixes ISO and epoch-second fields. */
export function toMs(v: string | number | null | undefined): number {
  if (v === null || v === undefined || v === '') return NaN
  if (typeof v === 'number') return v < 1e11 ? v * 1000 : v
  return new Date(v).getTime()
}

export function fmtNum(v: unknown, digits = 1, unit = ''): string {
  if (!isNum(v)) return '—'
  return `${v.toLocaleString('en-IN', { minimumFractionDigits: digits, maximumFractionDigits: digits })}${unit ? ' ' + unit : ''}`
}

/** kW → "850 kW" / "12.40 MW". */
export function fmtPower(kw: unknown, unit: 'kW' | 'kVAr' | 'kVA' = 'kW'): string {
  if (!isNum(kw)) return '—'
  const abs = Math.abs(kw)
  const big = unit === 'kW' ? 'MW' : unit === 'kVAr' ? 'MVAr' : 'MVA'
  if (abs >= 1000) return `${(kw / 1000).toFixed(2)} ${big}`
  return `${kw.toFixed(abs >= 100 ? 0 : 1)} ${unit}`
}

export function fmtEnergy(kwh: unknown): string {
  if (!isNum(kwh)) return '—'
  const abs = Math.abs(kwh)
  if (abs >= 1e6) return `${(kwh / 1e6).toFixed(2)} GWh`
  if (abs >= 1e3) return `${(kwh / 1e3).toFixed(2)} MWh`
  return `${kwh.toFixed(1)} kWh`
}

export function fmtPct(v: unknown, digits = 1): string {
  return isNum(v) ? `${v.toFixed(digits)} %` : '—'
}

export function fmtPu(v: unknown): string {
  return isNum(v) ? `${v.toFixed(3)} pu` : '—'
}

export function fmtInt(v: unknown): string {
  return isNum(v) ? Math.round(v).toLocaleString('en-IN') : '—'
}

/** ISO → "11 Nov 2026, 14:35:05" in the browser's locale/time zone. */
export function fmtTime(iso: string | number | null | undefined, withSeconds = true): string {
  const ms = toMs(iso)
  if (Number.isNaN(ms)) return '—'
  const d = new Date(ms)
  return d.toLocaleString('en-GB', {
    day: '2-digit',
    month: 'short',
    year: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
    second: withSeconds ? '2-digit' : undefined,
  })
}

export function fmtClock(iso: string | number | null | undefined): string {
  const ms = toMs(iso)
  if (Number.isNaN(ms)) return '—'
  const d = new Date(ms)
  return d.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit', second: '2-digit' })
}

/** Seconds → "2h 05m", "3m 10s", "45s". */
export function fmtDuration(totalSeconds: unknown): string {
  if (!isNum(totalSeconds)) return '—'
  let s = Math.max(0, Math.round(totalSeconds))
  const d = Math.floor(s / 86400)
  s -= d * 86400
  const h = Math.floor(s / 3600)
  s -= h * 3600
  const m = Math.floor(s / 60)
  s -= m * 60
  if (d > 0) return `${d}d ${h}h`
  if (h > 0) return `${h}h ${String(m).padStart(2, '0')}m`
  if (m > 0) return `${m}m ${String(s).padStart(2, '0')}s`
  return `${s}s`
}

/** Age of an ISO timestamp relative to `now` (ms) → "12s ago". */
export function fmtAgo(iso: string | number | null | undefined, now: number = Date.now()): string {
  const t = toMs(iso)
  if (Number.isNaN(t)) return 'never'
  const diff = Math.max(0, Math.round((now - t) / 1000))
  if (diff < 5) return 'just now'
  return `${fmtDuration(diff)} ago`
}

/** "centre_lat" → "Centre lat"; "subdivisions_per_division" → "Subdivisions per division". */
export function prettyKey(key: string): string {
  const s = key.replace(/[_-]+/g, ' ').trim()
  return s.charAt(0).toUpperCase() + s.slice(1)
}

export function shortId(id: string | null | undefined, n = 12): string {
  if (!id) return '—'
  return id.length > n ? `${id.slice(0, n)}…` : id
}

/** Tolerant list extractor: array | {items} | {results} | {data}. */
export function asItems<T = any>(data: unknown): T[] {
  if (Array.isArray(data)) return data as T[]
  if (data && typeof data === 'object') {
    const d = data as Record<string, unknown>
    for (const k of ['items', 'results', 'data', 'rows']) {
      if (Array.isArray(d[k])) return d[k] as T[]
    }
  }
  return []
}

/** datetime-local input value ("2026-11-11T14:35") from ISO. */
export function toLocalInput(iso: string | null | undefined): string {
  if (!iso) return ''
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return ''
  const p = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}T${p(d.getHours())}:${p(d.getMinutes())}`
}

export function fromLocalInput(v: string): string | null {
  if (!v) return null
  const d = new Date(v)
  return Number.isNaN(d.getTime()) ? null : d.toISOString()
}
