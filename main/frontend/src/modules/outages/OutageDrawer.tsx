import { Alert as MuiAlert, Box, Button, Chip, Drawer, IconButton, MenuItem, Skeleton, Stack, Table, TableBody, TableCell, TableHead, TableRow, TextField, Typography } from '@mui/material';
import CloseIcon from '@mui/icons-material/Close';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useEffect, useState } from 'react';
import { Link as RouterLink } from 'react-router-dom';
import { AssetLink } from '@/components/AssetLink';
import { DataClassBadge } from '@/components/DataClassBadge';
import { ErrorState } from '@/components/States';
import { StatusChip } from '@/components/StatusChip';
import { useApi, useApiQuery } from '@/hooks/useApi';
import { errorMessage } from '@/lib/http';
import { hasAnyPermission } from '@/lib/permissions';
import { NoteDialog, ago, fmtDuration, invalidateOutages, when, usePerms } from '../alerts/common';
import { CREW_STATUSES, FAULT_LABEL, type OutageDetail } from './types';

const stateLevel = (s: string) => (s === 'restored' ? 'normal' : s === 'partially_restored' ? 'high' : 'critical');

export function OutageDrawer({ outageId, onClose }: { outageId: number | null; onClose: () => void }) {
  const open = outageId !== null;
  const q = useApiQuery<OutageDetail>(`/outages/${outageId}`, undefined, { enabled: open, refetchInterval: 15_000 });
  const api = useApi();
  const qc = useQueryClient();
  const perms = usePerms();
  const canManage = hasAnyPermission(perms, 'outages:manage');
  const o = q.data;
  const [crew, setCrew] = useState('unassigned');
  const [crewNote, setCrewNote] = useState('');
  const [cause, setCause] = useState('');
  const [restoreOpen, setRestoreOpen] = useState(false);
  useEffect(() => { if (o) { setCrew(o.crew_status); setCrewNote(o.crew_note ?? ''); setCause(o.cause ?? ''); } }, [o?.id, o?.crew_status, o?.crew_note, o?.cause]); // eslint-disable-line react-hooks/exhaustive-deps

  const save = useMutation({
    mutationFn: () => api.patch(`/outages/${outageId}`, { crew_status: crew, crew_note: crewNote || undefined, cause: cause || undefined }),
    onSuccess: () => invalidateOutages(qc),
  });
  const dirty = o && (crew !== o.crew_status || crewNote !== (o.crew_note ?? '') || cause !== (o.cause ?? ''));

  return (
    <Drawer anchor="right" open={open} onClose={onClose} PaperProps={{ sx: { width: { xs: '100%', sm: 620 } } }}>
      <Box sx={{ p: 2, display: 'flex', alignItems: 'flex-start', gap: 1, borderBottom: 1, borderColor: 'divider' }}>
        <Box sx={{ flex: 1, minWidth: 0 }}>
          {o ? (
            <>
              <Stack direction="row" spacing={1} sx={{ mb: 0.5, flexWrap: 'wrap', rowGap: 0.5, alignItems: 'center' }}>
                <StatusChip level={stateLevel(o.state)} label={o.state.replace('_', ' ').toUpperCase()} />
                <Chip size="small" variant="outlined" label={o.kind} />
                <DataClassBadge dataClass={o.data_class} origin={o.source} />
              </Stack>
              <Typography variant="h6">{o.asset.name ?? o.root_asset_id}</Typography>
              <Typography variant="caption" color="text.secondary">{o.outage_no} · {FAULT_LABEL[o.fault_type ?? ''] ?? o.fault_type ?? 'outage'}</Typography>
            </>
          ) : <Skeleton width="60%" height={48} />}
        </Box>
        <IconButton onClick={onClose} aria-label="Close outage details"><CloseIcon /></IconButton>
      </Box>
      <Box sx={{ p: 2, display: 'flex', flexDirection: 'column', gap: 2, overflowY: 'auto' }}>
        {q.isError && !o && <ErrorState error={q.error} onRetry={() => q.refetch()} />}
        {o && (
          <>
            <Box sx={{ display: 'grid', gridTemplateColumns: { xs: '1fr 1fr', sm: 'repeat(3, 1fr)' }, gap: 1.5 }}>
              <Fact label="Root asset"><AssetLink asset={o.asset} /></Fact>
              <Fact label="Consumers affected">{o.customers_affected}</Fact>
              <Fact label="Transformers / meters">{o.dt_count} / {o.meter_count}</Fact>
              <Fact label="Started (telemetry time)"><span title={when(o.started_at)}>{ago(o.started_at)}</span></Fact>
              <Fact label={o.restored_at ? 'Restored' : 'Duration so far'}>{o.restored_at ? <span title={when(o.restored_at)}>{fmtDuration(o.duration_min)}</span> : fmtDuration(o.duration_min)}</Fact>
              <Fact label="Lost load (last measured)">{o.lost_load_kw != null ? `${Math.round(o.lost_load_kw)} kW` : '—'}</Fact>
            </Box>
            {o.cause && <MuiAlert severity={o.state === 'restored' ? 'success' : 'error'} icon={false}>{o.cause}</MuiAlert>}
            {o.restoration_method && <MuiAlert severity="success" icon={false}><b>Restored</b> by {o.restoration_method.replace('_', ' ')}{o.restoration_note ? ` — ${o.restoration_note}` : ''}</MuiAlert>}

            <Stack direction="row" spacing={1} sx={{ flexWrap: 'wrap', rowGap: 1 }}>
              <Button size="small" variant="outlined" component={RouterLink} to={o.links.gis} onClick={onClose}>Show on GIS</Button>
              <Button size="small" variant="outlined" component={RouterLink} to={o.links.sld} onClick={onClose}>Show in SLD</Button>
              {o.alert && <Button size="small" variant="outlined" component={RouterLink} to={`/alerts?alert=${o.alert.id}`} onClick={onClose}>Alert #{o.alert.id}</Button>}
              {canManage && o.state !== 'restored' && <Button size="small" variant="contained" color="success" onClick={() => setRestoreOpen(true)}>Record restoration</Button>}
            </Stack>

            {o.restoration_options.length > 0 && (
              <Box>
                <Typography variant="subtitle2" gutterBottom>Alternate supply (decision support)</Typography>
                {o.restoration_options.map((r) => (
                  <MuiAlert key={r.switch_id} severity="info" icon={false} sx={{ mb: 0.75 }}>
                    <b>{r.name}</b> ({r.switch_id}, currently {r.state ?? 'n/a'}) — {r.note}
                  </MuiAlert>
                ))}
                <Typography variant="caption" color="text.secondary">Switching is never executed from this screen: use the AI Agents workflow or the simulator after authorised approval.</Typography>
              </Box>
            )}

            <Box>
              <Typography variant="subtitle2" gutterBottom>Crew & cause</Typography>
              <Stack spacing={1.5}>
                <TextField select size="small" label="Crew status" value={crew} disabled={!canManage} onChange={(e) => setCrew(e.target.value)}>
                  {CREW_STATUSES.map((c) => <MenuItem key={c} value={c}>{c.replace('_', ' ')}</MenuItem>)}
                </TextField>
                <TextField size="small" label="Cause / fault finding" value={cause} disabled={!canManage} onChange={(e) => setCause(e.target.value)} />
                <TextField size="small" label="Crew note" value={crewNote} disabled={!canManage} onChange={(e) => setCrewNote(e.target.value)} multiline minRows={2} />
                {save.isError && <MuiAlert severity="error">{errorMessage(save.error)}</MuiAlert>}
                {canManage && <Box><Button variant="outlined" size="small" disabled={!dirty || save.isPending} onClick={() => save.mutate()}>Save</Button></Box>}
              </Stack>
            </Box>

            <Box>
              <Typography variant="subtitle2" gutterBottom>Affected assets ({o.affected.total}) · {o.affected.customers_restored} of {o.customers_affected} consumers restored</Typography>
              <Table size="small">
                <TableHead><TableRow><TableCell>Asset</TableCell><TableCell>Type</TableCell><TableCell align="right">Consumers</TableCell><TableCell>Supply</TableCell></TableRow></TableHead>
                <TableBody>
                  {o.affected.items.map((a) => (
                    <TableRow key={a.asset_id}>
                      <TableCell><AssetLink asset={{ asset_id: a.asset_id, asset_type: a.asset_type, name: a.name }} /></TableCell>
                      <TableCell>{(a.asset_type ?? '').replace(/_/g, ' ')}</TableCell>
                      <TableCell align="right">{a.consumers || '—'}</TableCell>
                      <TableCell>{a.restored ? <StatusChip level="normal" label={`restored ${ago(a.restored_at)}`} /> : <StatusChip level="critical" label="no supply" />}</TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </Box>
          </>
        )}
      </Box>
      <NoteDialog open={restoreOpen} title="Record restoration" label="Restoration note" submitLabel="Mark restored" helper="Use when supply was restored but telemetry has not yet confirmed it (e.g. a field report)."
        onSubmit={(note) => api.post(`/outages/${outageId}/restore`, { note: note || undefined }).then(() => invalidateOutages(qc))} onClose={() => setRestoreOpen(false)} />
    </Drawer>
  );
}

function Fact({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <Box>
      <Typography variant="caption" color="text.secondary" sx={{ display: 'block' }}>{label}</Typography>
      <Typography variant="body2" component="div">{children}</Typography>
    </Box>
  );
}
