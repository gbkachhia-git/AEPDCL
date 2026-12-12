import type { TableColumn } from './types';

/** Format one table cell by the backend's mini format language: text | int | float:N | pct:N | datetime. */
export function formatCell(v: unknown, format = 'text'): string {
  if (v === null || v === undefined || v === '') return '—';
  const [kind, arg] = format.split(':');
  if (kind === 'int') {
    const n = Number(v);
    return Number.isFinite(n) ? Math.round(n).toLocaleString() : String(v);
  }
  if (kind === 'float' || kind === 'pct') {
    const n = Number(v);
    if (!Number.isFinite(n)) return String(v);
    const s = n.toFixed(arg ? Number(arg) : 2);
    return kind === 'pct' ? `${s} %` : s;
  }
  if (kind === 'datetime') {
    const d = new Date(String(v));
    return Number.isNaN(d.getTime()) ? String(v) : d.toLocaleString();
  }
  return String(v);
}

const csvCell = (v: unknown): string => {
  const s = v === null || v === undefined ? '' : String(v);
  return /[",\n\r]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
};

/** RFC-4180 CSV of a table card (raw values, not display-formatted, so it re-imports cleanly). */
export function toCsv(columns: TableColumn[], rows: Record<string, unknown>[]): string {
  const head = columns.map((c) => csvCell(c.label)).join(',');
  const body = rows.map((r) => columns.map((c) => csvCell(r[c.key])).join(','));
  return [head, ...body].join('\r\n');
}

export function saveBlob(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL?.(url), 1000);
}

export const fmtBytes = (n?: number | null): string => (n == null ? '' : n < 1024 ? `${n} B` : n < 1048576 ? `${(n / 1024).toFixed(0)} KB` : `${(n / 1048576).toFixed(1)} MB`);

/** Status string (normal/warning/high/critical or a severity) → shell status level. */
export function levelOf(status?: string | null): 'normal' | 'warning' | 'high' | 'critical' | undefined {
  return status === 'normal' || status === 'warning' || status === 'high' || status === 'critical' ? status : undefined;
}

export function filenameFromDisposition(h?: string | null, fallback = 'download'): string {
  const m = /filename="?([^";]+)"?/i.exec(h ?? '');
  return m ? m[1] : fallback;
}
