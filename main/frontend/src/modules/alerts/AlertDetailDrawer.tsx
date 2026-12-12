import { Alert as MuiAlert, Box, Button, Chip, Divider, Drawer, IconButton, List, ListItem, ListItemText, MenuItem, Skeleton, Stack, TextField, Tooltip, Typography } from '@mui/material';
import CloseIcon from '@mui/icons-material/Close';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useMemo, useState } from 'react';
import { Link as RouterLink } from 'react-router-dom';
import { AssetLink } from '@/components/AssetLink';
import { DataClassBadge } from '@/components/DataClassBadge';
import { EChart } from '@/components/EChart';
import { JsonViewer } from '@/components/JsonViewer';
import { StatusChip } from '@/components/StatusChip';
import { ErrorState } from '@/components/States';
import { useApi, useApiQuery } from '@/hooks/useApi';
import { errorMessage } from '@/lib/http';
import { hasAnyPermission } from '@/lib/permissions';
import { STATUS_COLORS } from '@/lib/status';
import { AlertDetail, NoteDialog, SeverityChip, ago, fmtNum, invalidateAlerts, sevLevel, when, usePerms } from './common';

const LINK_LABELS: Record<string, string> = { gis: 'Open in GIS', sld: 'Open in SLD', loadflow: 'Run load flow', asset: 'Asset page', rms: 'Live RMS', feeder: 'Feeder', substation: 'Substation' };
const ACTION_LABEL: Record<string, string> = {
  raised: 'Raised', updated: 'Updated', severity_changed: 'Severity changed', acknowledged: 'Acknowledged', assigned: 'Assigned', resolved: 'Resolved', closed: 'Closed',
  reopened: 'Reopened', comment: 'Comment added', escalated: 'Escalated', reminder: 'Reminder sent', cleared: 'Condition cleared', recurred: 'Condition recurred',
  published: 'Published to external systems', publish_failed: 'Publication failed', publish_skipped: 'Publication skipped', scada_alarm: 'SCADA alarm linked', scada_cleared: 'SCADA alarm cleared',
};

function detailText(a: string, d: Record<string, any> | null): string {
  if (!d) return '';
  if (a === 'assigned') return `to ${d.assignee}${d.note ? ` — ${d.note}` : ''}`;
  if (a === 'severity_changed') return `${d.from} → ${d.to}`;
  if (a === 'resolved' || a === 'acknowledged' || a === 'closed' || a === 'reopened') return d.note ?? '';
  if (a === 'escalated') return `level ${d.level}${d.manual ? ' (manual)' : ` after ${d.after_min} min`}${d.note ? ` — ${d.note}` : ''}`;
  if (a === 'reminder') return `#${d.n} after ${d.age_min ?? d.after_min} min unacknowledged`;
  if (a === 'cleared') return d.reason ?? '';
  if (a === 'published' || a === 'publish_failed') return (d.targets ?? []).map((t: any) => `${t.target_system}/${t.protocol}: ${t.status}${t.receipt_id ? ` (${t.receipt_id})` : ''}`).join(' · ');
  if (a === 'raised') return d.value != null ? `value ${fmtNum(d.value)}${d.threshold != null ? ` · limit ${fmtNum(d.threshold)}` : ''} · ${d.source}` : d.source ?? '';
  return '';
}

export function AlertDetailDrawer({ alertId, onClose }: { alertId: number | null; onClose: () => void }) {
  const open = alertId !== null;
  const q = useApiQuery<AlertDetail>(`/alerts/${alertId}`, undefined, { enabled: open, refetchInterval: 15_000 });
  const perms = usePerms();
  const can = (p: string | string[]) => hasAnyPermission(perms, p);
  const api = useApi();
  const qc = useQueryClient();
  const [dlg, setDlg] = useState<null | 'resolve' | 'assign' | 'escalate' | 'close' | 'reopen'>(null);
  const [assignee, setAssignee] = useState('');
  const [comment, setComment] = useState('');
  const assignees = useApiQuery<{ items: { username: string; full_name: string | null; roles: string[] }[] }>('/alerts/assignees', undefined, { enabled: dlg === 'assign' });
  const a = q.data;

  const act = useMutation({
    mutationFn: async (v: { path: string; body?: unknown }) => api.post(`/alerts/${alertId}/${v.path}`, v.body ?? {}),
    onSuccess: () => invalidateAlerts(qc),
  });
  const post = (path: string, body?: unknown) => act.mutateAsync({ path, body }).then(() => undefined);

  const option = useMemo(() => {
    if (!a?.trend || !a.trend.points.length) return null;
    const limits = a.trend.limits.map((l) => ({ yAxis: l.value, lineStyle: { color: STATUS_COLORS[sevLevel(l.severity)], type: 'dashed' as const }, label: { formatter: `${l.severity} ${l.op} ${l.value}`, position: 'insideEndTop' as const } }));
    return {
      grid: { left: 52, right: 28, top: 20, bottom: 30 },
      tooltip: { trigger: 'axis' as const },
      xAxis: { type: 'time' as const },
      yAxis: { type: 'value' as const, name: a.trend.unit ?? '', scale: true },
      series: [{ type: 'line' as const, showSymbol: false, smooth: false, data: a.trend.points.map((p) => [p.ts, p.value]), lineStyle: { width: 2 },
        markLine: { symbol: 'none', silent: true, data: [...limits, { xAxis: a.raised_at, lineStyle: { color: STATUS_COLORS.critical, type: 'solid' as const }, label: { formatter: 'raised', position: 'insideEndTop' as const } }] } }],
    };
  }, [a]);

  const live = a && ['open', 'acknowledged', 'assigned'].includes(a.state);
  return (
    <Drawer anchor="right" open={open} onClose={onClose} PaperProps={{ sx: { width: { xs: '100%', sm: 620 }, p: 0 } }}>
      <Box sx={{ p: 2, display: 'flex', alignItems: 'flex-start', gap: 1, borderBottom: 1, borderColor: 'divider' }}>
        <Box sx={{ flex: 1, minWidth: 0 }}>
          {a ? (
            <>
              <Stack direction="row" spacing={1} sx={{ alignItems: 'center', flexWrap: 'wrap', rowGap: 0.5, mb: 0.5 }}>
                <SeverityChip severity={a.severity} />
                <StatusChip level={a.state === 'resolved' || a.state === 'closed' ? 'normal' : a.state === 'open' ? 'high' : 'warning'} label={a.state.toUpperCase()} />
                {!a.condition_active && <Chip size="small" label="condition cleared" variant="outlined" />}
                {a.escalation_level > 0 && <Chip size="small" color="error" label={`escalated L${a.escalation_level}`} />}
                <DataClassBadge dataClass={a.data_class} origin={a.source} />
              </Stack>
              <Typography variant="h6" sx={{ lineHeight: 1.3 }}>{a.title}</Typography>
              <Typography variant="caption" color="text.secondary">{a.alert_no} · {a.category_label}{a.rule_code ? ` · rule ${a.rule_code}` : ''}</Typography>
            </>
          ) : (
            <Skeleton width="70%" height={48} />
          )}
        </Box>
        <IconButton onClick={onClose} aria-label="Close alert details"><CloseIcon /></IconButton>
      </Box>

      <Box sx={{ p: 2, overflowY: 'auto', display: 'flex', flexDirection: 'column', gap: 2 }}>
        {q.isError && !a && <ErrorState error={q.error} onRetry={() => q.refetch()} />}
        {a && (
          <>
            {a.message && <MuiAlert severity={a.severity === 'critical' ? 'error' : a.severity === 'high' ? 'warning' : 'info'} icon={false}>{a.message}</MuiAlert>}
            <Box sx={{ display: 'grid', gridTemplateColumns: { xs: '1fr 1fr', sm: 'repeat(3, 1fr)' }, gap: 1.5 }}>
              <Fact label="Asset"><AssetLink asset={a.asset} /></Fact>
              <Fact label="Measured / limit">{fmtNum(a.value, a.unit)}{a.threshold != null ? ` / ${fmtNum(a.threshold, a.unit)}` : ''}</Fact>
              <Fact label="Raised">{ago(a.raised_at)}</Fact>
              <Fact label="Last seen">{ago(a.last_seen_at)}</Fact>
              <Fact label="Occurrences">{a.occurrences}</Fact>
              <Fact label="Assigned to">{a.assigned_to ?? '—'}</Fact>
              <Fact label="Acknowledged">{a.acknowledged_by ? `${a.acknowledged_by} · ${ago(a.acknowledged_at)}` : '—'}</Fact>
              <Fact label="Reminders">{a.reminders_sent}</Fact>
              <Fact label="External publication">{a.publish_status ?? 'not published'}</Fact>
            </Box>
            {a.resolution_note && <MuiAlert severity="success" icon={false}><b>Resolution ({a.resolved_by}):</b> {a.resolution_note}</MuiAlert>}

            <Stack direction="row" spacing={1} sx={{ flexWrap: 'wrap', rowGap: 1 }}>
              {a.state === 'open' && can('alerts:ack') && <Button variant="contained" size="small" disabled={act.isPending} onClick={() => void post('ack')}>Acknowledge</Button>}
              {live && can('alerts:assign') && <Button variant="outlined" size="small" onClick={() => setDlg('assign')}>Assign</Button>}
              {live && can('alerts:resolve') && <Button variant="outlined" size="small" color="success" onClick={() => setDlg('resolve')}>Resolve</Button>}
              {live && can('alerts:assign') && <Button variant="outlined" size="small" color="warning" onClick={() => setDlg('escalate')}>Escalate</Button>}
              {a.state !== 'closed' && (a.state === 'resolved' || !a.condition_active) && can('alerts:resolve') && <Button variant="text" size="small" onClick={() => setDlg('close')}>Close</Button>}
              {(a.state === 'resolved' || a.state === 'closed') && can('alerts:resolve') && <Button variant="text" size="small" onClick={() => setDlg('reopen')}>Reopen</Button>}
            </Stack>
            {act.isError && <MuiAlert severity="error">{errorMessage(act.error)}</MuiAlert>}

            {a.trend && (
              <Box>
                <Stack direction="row" sx={{ alignItems: 'center', justifyContent: 'space-between', mb: 0.5 }}>
                  <Typography variant="subtitle2">Measured trend — {a.trend.field}{a.trend.unit ? ` (${a.trend.unit})` : ''}</Typography>
                  <DataClassBadge dataClass="measured" compact />
                </Stack>
                {option ? <EChart option={option} height={200} ariaLabel={`Trend of ${a.trend.field} around the alert`} /> : <Typography variant="body2" color="text.secondary">No telemetry points around this event.</Typography>}
              </Box>
            )}

            {a.mitigation?.length > 0 && (
              <Box>
                <Typography variant="subtitle2" gutterBottom>Mitigation options</Typography>
                <Box component="ul" sx={{ m: 0, pl: 2.5, '& li': { mb: 0.5 } }}>
                  {a.mitigation.map((m) => (<li key={m}><Typography variant="body2">{m}</Typography></li>))}
                </Box>
              </Box>
            )}

            <Stack direction="row" spacing={1} sx={{ flexWrap: 'wrap', rowGap: 1 }}>
              {Object.entries(a.links ?? {}).filter(([k]) => LINK_LABELS[k]).map(([k, to]) => (
                <Button key={k} size="small" variant="outlined" component={RouterLink} to={to} onClick={onClose}>{LINK_LABELS[k]}</Button>
              ))}
            </Stack>

            <Box>
              <Typography variant="subtitle2" gutterBottom>Evidence</Typography>
              <EvidenceSummary a={a} />
              <JsonViewer data={a.evidence} defaultExpandDepth={0} maxHeight={260} />
            </Box>

            <Divider />
            <Box>
              <Typography variant="subtitle2" gutterBottom>Timeline</Typography>
              <List dense disablePadding>
                {a.timeline.map((e) => (
                  <ListItem key={e.id} disableGutters sx={{ alignItems: 'flex-start' }}>
                    <ListItemText
                      primary={<><b>{ACTION_LABEL[e.action] ?? e.action}</b>{e.actor ? <Typography component="span" variant="caption" color="text.secondary"> · {e.actor}</Typography> : null}</>}
                      secondary={<>{detailText(e.action, e.detail)}<Tooltip title={when(e.ts)}><Typography component="span" variant="caption" color="text.secondary" sx={{ display: 'block' }}>{ago(e.ts)}</Typography></Tooltip></>}
                    />
                  </ListItem>
                ))}
              </List>
            </Box>

            <Box>
              <Typography variant="subtitle2" gutterBottom>Comments ({a.comments.length})</Typography>
              {a.comments.map((c) => (
                <Box key={c.id} sx={{ mb: 1, p: 1, borderRadius: 1, bgcolor: 'action.hover' }}>
                  <Typography variant="caption" color="text.secondary">{c.author} · {ago(c.ts)}</Typography>
                  <Typography variant="body2" sx={{ whiteSpace: 'pre-wrap' }}>{c.body}</Typography>
                </Box>
              ))}
              {can(['alerts:ack', 'alerts:assign', 'alerts:resolve']) && (
                <Stack direction="row" spacing={1}>
                  <TextField size="small" fullWidth placeholder="Add a comment…" value={comment} onChange={(e) => setComment(e.target.value)} />
                  <Button variant="outlined" disabled={!comment.trim() || act.isPending} onClick={() => void post('comments', { body: comment }).then(() => setComment(''))}>Post</Button>
                </Stack>
              )}
            </Box>

            {a.related.length > 0 && (
              <Box>
                <Typography variant="subtitle2" gutterBottom>Other active alerts on this asset</Typography>
                {a.related.map((r) => (<Typography key={r.id} variant="body2"><SeverityChip severity={r.severity} /> {r.title} <Typography component="span" variant="caption" color="text.secondary">({r.state})</Typography></Typography>))}
              </Box>
            )}
          </>
        )}
      </Box>

      <NoteDialog open={dlg === 'resolve'} title="Resolve alert" label="Resolution note" required minLength={3} submitLabel="Resolve" helper="Describe what was done — recorded in the audit trail."
        onSubmit={(note) => post('resolve', { note })} onClose={() => setDlg(null)} />
      <NoteDialog open={dlg === 'escalate'} title="Escalate to management" label="Reason (optional)" submitLabel="Escalate" helper="Notifies the escalation roles by in-app, e-mail and SMS."
        onSubmit={(note) => post('escalate', { note })} onClose={() => setDlg(null)} />
      <NoteDialog open={dlg === 'close'} title="Close alert" label="Note (optional)" submitLabel="Close alert" onSubmit={(note) => post('close', { note })} onClose={() => setDlg(null)} />
      <NoteDialog open={dlg === 'reopen'} title="Reopen alert" label="Reason (optional)" submitLabel="Reopen" onSubmit={(note) => post('reopen', { note })} onClose={() => setDlg(null)} />
      <NoteDialog open={dlg === 'assign'} title="Assign alert" label="Note (optional)" submitLabel="Assign" disabledSubmit={!assignee} onSubmit={(note) => post('assign', { assignee, note })} onClose={() => setDlg(null)}
        extra={
          <TextField select size="small" label="Assign to" value={assignee} onChange={(e) => setAssignee(e.target.value)} required>
            {(assignees.data?.items ?? []).map((u) => (<MenuItem key={u.username} value={u.username}>{u.full_name ?? u.username} ({u.roles.join(', ')})</MenuItem>))}
          </TextField>
        } />
    </Drawer>
  );
}

function Fact({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <Box>
      <Typography variant="caption" color="text.secondary" sx={{ display: 'block' }}>{label}</Typography>
      <Typography variant="body2" component="div" sx={{ wordBreak: 'break-word' }}>{children}</Typography>
    </Box>
  );
}

/** Human-readable highlights of the evidence (what the alert is based on), before the raw JSON. */
function EvidenceSummary({ a }: { a: AlertDetail }) {
  const ev = a.evidence ?? {};
  const rows: [string, string][] = [];
  if (ev.values) for (const [k, v] of Object.entries(ev.values)) rows.push([k, typeof v === 'number' ? fmtNum(v) : String(v)]);
  if (ev.forecast) rows.push(['forecast method', `${ev.forecast.method} (${ev.forecast.confidence ?? 'n/a'})`], ['predicted peak', `${fmtNum(ev.forecast.peak_forecast)} % at ${when(ev.forecast.peak_ts)}`]);
  if (ev.anomaly) rows.push(['anomaly', ev.anomaly.explanation]);
  if (ev.risk_class) rows.push(['health risk', `${ev.risk_class} · score ${fmtNum(ev.score)}`]);
  if (ev.loss_pct != null) rows.push(['loss', `${fmtNum(ev.loss_pct)} % (${fmtNum(ev.loss_kwh, 'kWh')} of ${fmtNum(ev.input_kwh, 'kWh')})`]);
  if (ev.financial_impact_estimate) rows.push(['est. value of reverse flow', `${fmtNum(ev.financial_impact_estimate.value_per_hour)} ${ev.financial_impact_estimate.currency}/h (estimate)`]);
  if (ev.scada_alarms?.length) rows.push(['SCADA alarms', ev.scada_alarms.map((s: any) => s.message ?? s.type).join(' · ')]);
  if (!rows.length) return null;
  return (
    <Box sx={{ display: 'grid', gridTemplateColumns: 'minmax(120px, 34%) 1fr', gap: 0.5, mb: 1, fontSize: '0.85rem' }}>
      {rows.map(([k, v]) => (
        <Box key={k} sx={{ display: 'contents' }}>
          <Typography variant="caption" color="text.secondary">{k}</Typography>
          <Typography variant="body2" sx={{ wordBreak: 'break-word' }}>{v}</Typography>
        </Box>
      ))}
    </Box>
  );
}
