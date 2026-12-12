import { Box, Button, Dialog, DialogActions, DialogContent, DialogTitle, MenuItem, TextField, Alert as MuiAlert } from '@mui/material';
import type { QueryClient } from '@tanstack/react-query';
import { useState, type ReactNode } from 'react';
import { StatusChip } from '@/components/StatusChip';
import { errorMessage } from '@/lib/http';
import { severityToLevel } from '@/lib/status';
import { useAuth } from '@/stores/auth';

const NO_PERMS: string[] = [];

/** Granted permissions of the signed-in user. The fallback is a module-level constant: a selector that returns a fresh `[]` on every
 *  call never stabilises under zustand v5 (`getSnapshot should be cached` / "Maximum update depth exceeded"). */
export function usePerms(): string[] {
  return useAuth((s) => s.user?.permissions ?? NO_PERMS);
}

export type Severity = 'critical' | 'high' | 'medium' | 'low';
export const SEVERITIES: Severity[] = ['critical', 'high', 'medium', 'low'];
export const STATES = ['open', 'acknowledged', 'assigned', 'resolved', 'closed'] as const;

export interface AlertRow {
  id: number;
  alert_no: string;
  category: string;
  category_label: string;
  severity: Severity;
  peak_severity: Severity;
  title: string;
  message: string | null;
  source: string;
  data_class: 'measured' | 'calculated' | 'forecast' | 'ai_inferred' | 'simulator';
  rule_code: string | null;
  asset: { asset_id: string; asset_type: string | null; name: string | null };
  asset_id: string;
  feeder_id: string | null;
  substation_id: string | null;
  state: (typeof STATES)[number];
  condition_active: boolean;
  active: boolean;
  metric: string | null;
  value: number | null;
  threshold: number | null;
  unit: string | null;
  occurrences: number;
  raised_at: string;
  last_seen_at: string | null;
  acknowledged_at: string | null;
  acknowledged_by: string | null;
  assigned_to: string | null;
  assigned_at: string | null;
  resolved_at: string | null;
  resolved_by: string | null;
  resolution_note: string | null;
  cleared_at: string | null;
  escalation_level: number;
  reminders_sent: number;
  published_at: string | null;
  publish_status: string | null;
  links: Record<string, string>;
  mitigation: string[];
}

export interface AlertDetail extends AlertRow {
  evidence: Record<string, any>;
  timeline: { id: number; ts: string; actor: string | null; action: string; detail: Record<string, any> | null }[];
  comments: { id: number; author: string; body: string; ts: string }[];
  trend: {
    field: string;
    unit: string | null;
    bucket: string;
    points: { ts: string; value: number | null }[];
    limits: { severity: Severity; op: string; value: number }[];
    data_class: string;
  } | null;
  related: { id: number; category: string; severity: Severity; title: string; state: string }[];
}

export interface Summary {
  as_of: string;
  totals: { all: number; active: number; unacknowledged: number; critical_active: number; escalated_active: number; raised_in_range: number };
  by_severity: Record<Severity, number>;
  by_category: Record<string, number>;
  by_state: Record<string, number>;
  oldest_unacknowledged_min: number | null;
  top_assets: { asset_id: string; name: string | null; active_alerts: number; worst_severity: Severity }[];
}

export const sevLevel = (s: string | null | undefined) => severityToLevel(s);

export function SeverityChip({ severity }: { severity: string }) {
  return <StatusChip severity={severity} label={severity.toUpperCase()} />;
}

export function ago(iso: string | null | undefined): string {
  if (!iso) return '—';
  const s = Math.round((Date.now() - new Date(iso).getTime()) / 1000);
  if (!Number.isFinite(s)) return '—';
  if (s < 0) return 'just now';
  if (s < 60) return `${s}s ago`;
  if (s < 3600) return `${Math.floor(s / 60)}m ago`;
  if (s < 86400) return `${Math.floor(s / 3600)}h ${Math.floor((s % 3600) / 60)}m ago`;
  return `${Math.floor(s / 86400)}d ago`;
}

export const when = (iso: string | null | undefined): string => (iso ? new Date(iso).toLocaleString() : '—');

export function fmtNum(v: number | null | undefined, unit?: string | null, digits = 2): string {
  if (v === null || v === undefined || !Number.isFinite(v)) return '—';
  const s = Math.abs(v) >= 100 ? v.toFixed(0) : v.toFixed(digits).replace(/\.?0+$/, '');
  return unit ? `${s} ${unit}` : s;
}

export function fmtDuration(min: number | null | undefined): string {
  if (min === null || min === undefined || !Number.isFinite(min)) return '—';
  if (min < 1) return `${Math.round(min * 60)} s`;
  if (min < 60) return `${min.toFixed(min < 10 ? 1 : 0)} min`;
  const h = Math.floor(min / 60);
  return `${h} h ${Math.round(min % 60)} min`;
}

/** Refetch everything alert-related (lists, summary, detail, notifications). */
export function invalidateAlerts(qc: QueryClient): void {
  void qc.invalidateQueries({ predicate: (q) => typeof q.queryKey[0] === 'string' && (q.queryKey[0] as string).startsWith('/alerts') });
}

export function invalidateOutages(qc: QueryClient): void {
  void qc.invalidateQueries({ predicate: (q) => typeof q.queryKey[0] === 'string' && (q.queryKey[0] as string).startsWith('/outages') });
}

interface NoteDialogProps {
  open: boolean;
  title: string;
  label: string;
  required?: boolean;
  minLength?: number;
  submitLabel: string;
  helper?: ReactNode;
  extra?: ReactNode;
  disabledSubmit?: boolean;
  onSubmit: (note: string) => Promise<void>;
  onClose: () => void;
}

/** Small reusable "type a note and confirm" dialog (resolution notes, escalation reasons, ...). */
export function NoteDialog({ open, title, label, required, minLength = 0, submitLabel, helper, extra, disabledSubmit, onSubmit, onClose }: NoteDialogProps) {
  const [text, setText] = useState('');
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const tooShort = (required || text.length > 0) && text.trim().length < minLength;
  const go = async () => {
    setBusy(true);
    setErr(null);
    try {
      await onSubmit(text.trim());
      setText('');
      onClose();
    } catch (e) {
      setErr(errorMessage(e));
    } finally {
      setBusy(false);
    }
  };
  return (
    <Dialog open={open} onClose={busy ? undefined : onClose} fullWidth maxWidth="sm">
      <DialogTitle>{title}</DialogTitle>
      <DialogContent>
        <Box sx={{ display: 'flex', flexDirection: 'column', gap: 2, pt: 1 }}>
          {extra}
          <TextField label={label} value={text} onChange={(e) => setText(e.target.value)} multiline minRows={3} autoFocus required={required} error={tooShort}
            helperText={tooShort ? `At least ${minLength} characters` : helper} />
          {err && <MuiAlert severity="error">{err}</MuiAlert>}
        </Box>
      </DialogContent>
      <DialogActions>
        <Button onClick={onClose} disabled={busy}>Cancel</Button>
        <Button variant="contained" onClick={go} disabled={busy || disabledSubmit || (required && text.trim().length < Math.max(1, minLength))}>{submitLabel}</Button>
      </DialogActions>
    </Dialog>
  );
}

export function SelectField({ label, value, onChange, options, minWidth = 150 }: { label: string; value: string; onChange: (v: string) => void; options: { value: string; label: string }[]; minWidth?: number }) {
  return (
    <TextField select size="small" label={label} value={value} onChange={(e) => onChange(e.target.value)} sx={{ minWidth }}>
      {options.map((o) => (
        <MenuItem key={o.value} value={o.value}>{o.label}</MenuItem>
      ))}
    </TextField>
  );
}
