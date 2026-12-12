import type { CellValue, ColumnMeta } from './types';

const ISO = /^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}/;

/** Human-friendly cell text: numbers with grouping, ISO timestamps shortened, null as an en dash. */
export function formatCell(v: CellValue, _col?: ColumnMeta): string {
  if (v === null || v === undefined) return '–';
  if (typeof v === 'boolean') return v ? 'yes' : 'no';
  if (typeof v === 'number') {
    const abs = Math.abs(v);
    return Number.isInteger(v) ? v.toLocaleString('en-IN') : abs >= 1000 ? v.toLocaleString('en-IN', { maximumFractionDigits: 0 }) : String(+v.toFixed(3));
  }
  if (typeof v === 'string' && ISO.test(v)) return v.replace('T', ' ').replace(/(\.\d+)?(\+00:00|Z)?$/, (_m, _f, z) => (z ? ' UTC' : ''));
  return String(v);
}

export function columnHeader(c: ColumnMeta): string {
  return c.unit ? `${c.label} (${c.unit})` : c.label;
}

/** Short relative duration like "12.4 ms" / "1.3 s". */
export function formatMs(ms: number | null | undefined): string {
  if (ms === null || ms === undefined) return '–';
  return ms >= 1000 ? `${(ms / 1000).toFixed(1)} s` : `${ms.toFixed(ms < 10 ? 1 : 0)} ms`;
}

/** Local display of the data clock, e.g. "10 Nov 2026, 12:00 IST". */
export function formatAsOf(iso?: string | null, tz = 'Asia/Kolkata'): string {
  if (!iso) return '';
  try {
    return new Intl.DateTimeFormat('en-GB', { dateStyle: 'medium', timeStyle: 'short', timeZone: tz }).format(new Date(iso)) + (tz === 'Asia/Kolkata' ? ' IST' : '');
  } catch {
    return iso;
  }
}

export function downloadBlob(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 2000);
}
