import {
  Alert, Box, Button, Chip, Divider, Drawer, IconButton, List, ListItem, ListItemText, MenuItem, Tab, Tabs, TextField, Tooltip, Typography,
} from '@mui/material';
import CloseIcon from '@mui/icons-material/Close';
import LinkOffIcon from '@mui/icons-material/LinkOff';
import { useState } from 'react';
import { Link as RouterLink } from 'react-router-dom';
import { AssetLink, ConfirmDialog, EmptyState, ErrorState, LoadingState, StatusChip } from '@/components';
import { api, errorMessage, toApiError } from '@/lib/http';
import { useApiQuery } from '@/hooks/useApi';
import { useAuth } from '@/stores/auth';
import { useThresholds } from '@/hooks/useThresholds';
import { fmtAge } from '../dashboard/helpers';
import { useAssetDetail, useAssetMutations, type Maintenance, type Neighbour } from './api';
import { AssetFormDialog } from './AssetFormDialog';
import { DeleteAssetFlow } from './DeleteAssetFlow';
import { AssetPicker, type PickedAsset } from './AssetPicker';
import { CONNECTION_TYPES, SWITCH_TYPES } from './assetFields';
import { MaintenanceDialog } from './MaintenanceDialog';

const row = (k: string, v: React.ReactNode) => (
  <Box key={k} sx={{ display: 'flex', gap: 1, py: 0.4, fontSize: '0.85rem' }}>
    <Box sx={{ color: 'text.secondary', minWidth: 150 }}>{k}</Box>
    <Box sx={{ wordBreak: 'break-word' }}>{v ?? '—'}</Box>
  </Box>
);

function Details({ id }: { id: string }) {
  const q = useAssetDetail(id);
  const { classify } = useThresholds();
  if (q.isLoading) return <LoadingState />;
  if (q.isError || !q.data) return <ErrorState error={q.error} onRetry={() => q.refetch()} />;
  const a = q.data;
  const t = a.latest_telemetry;
  const v = t?.values ?? {};
  const fmt = (n: unknown, d = 2, u = '') => (typeof n === 'number' ? `${n.toFixed(d)}${u}` : '—');
  return (
    <Box>
      <Box sx={{ display: 'flex', gap: 1, flexWrap: 'wrap', mb: 1.5 }}>
        <StatusChip level={a.status === 'in_service' ? 'normal' : 'nocomms'} label={a.status.replace('_', ' ')} />
        <StatusChip level={a.health_status === 'good' ? 'normal' : a.health_status === 'fair' ? 'warning' : a.health_status === 'unknown' ? 'nocomms' : 'critical'} label={`health: ${a.health_status}${a.health_score != null ? ` (${a.health_score.toFixed(0)})` : ''}`} />
        {t && <StatusChip level={t.stale ? 'nocomms' : 'normal'} label={t.stale ? `no comms ${fmtAge(t.age_s)}` : `live ${fmtAge(t.age_s)} ago`} />}
        <Chip size="small" variant="outlined" label={`${a.consumer_count} consumers`} />
        {a.open_maintenance > 0 && <Chip size="small" color="warning" variant="outlined" label={`${a.open_maintenance} open maintenance`} />}
      </Box>
      {row('Hierarchy', a.org_path.map((o) => o.name).join(' › ') || '—')}
      {row('Substation', a.substation_id ? <AssetLink asset={{ asset_id: a.substation_id, asset_type: 'substation' }} /> : null)}
      {row('Feeder', a.feeder_id ? <AssetLink asset={{ asset_id: a.feeder_id, asset_type: 'feeder' }} /> : null)}
      {row('Voltage level', a.voltage_kv != null ? `${a.voltage_kv} kV` : null)}
      {row('Rated capacity', [a.rated_kva != null && `${a.rated_kva} kVA`, a.rated_kw != null && `${a.rated_kw} kW`, a.rated_a != null && `${a.rated_a} A`].filter(Boolean).join(' · ') || null)}
      {row('Location', a.lat != null ? `${a.lat.toFixed(5)}, ${a.lon?.toFixed(5)}` : null)}
      {row('Source system', a.source_system)}
      {row('Commissioned', a.commissioned_on)}
      {a.switch_state && row('Switch state', a.switch_state)}
      {Object.keys(a.contained_counts).length > 0 && row('Contains', Object.entries(a.contained_counts).map(([k, n]) => `${n} ${k.replace(/_/g, ' ')}`).join(', '))}
      <Divider sx={{ my: 1.5 }} />
      <Typography variant="overline" color="text.secondary">Latest telemetry (measured)</Typography>
      {t ? (
        <>
          {row('Loading', <Box component="span" className="mono">{fmt(v.loading_pct, 1, ' %')} {v.loading_pct != null && <StatusChip level={classify.loading(v.loading_pct)} />}</Box>)}
          {row('Voltage', <Box component="span" className="mono">{fmt(v.v_pu, 4, ' pu')} {v.v_pu != null && <StatusChip level={classify.voltage(v.v_pu)} />}</Box>)}
          {row('Active / reactive power', `${fmt(v.p_kw, 1, ' kW')} / ${fmt(v.q_kvar, 1, ' kVAr')}`)}
          {row('Power factor', fmt(v.pf, 3))}
          {row('Current', v.i_avg_a != null ? fmt(v.i_avg_a, 1, ' A') : null)}
          {v.temp_c != null && row('Temperature', fmt(v.temp_c, 1, ' °C'))}
          {v.energy_kwh != null && row('Energy register', `${v.energy_kwh.toLocaleString(undefined, { maximumFractionDigits: 0 })} kWh`)}
        </>
      ) : (
        <Typography variant="body2" color="text.secondary">This asset does not report telemetry.</Typography>
      )}
      <Box sx={{ mt: 1.5, display: 'flex', gap: 1, flexWrap: 'wrap' }}>
        <Button size="small" variant="outlined" component={RouterLink} to={`/assets/${encodeURIComponent(id)}`}>Open full detail page</Button>
      </Box>
    </Box>
  );
}

function ConnRow({ n, dir, canEdit, onDisconnect }: { n: Neighbour; dir: 'up' | 'down'; canEdit: boolean; onDisconnect: (n: Neighbour) => void }) {
  return (
    <ListItem
      divider
      secondaryAction={canEdit ? (
        <Tooltip title="Disconnect"><IconButton edge="end" size="small" aria-label={`Disconnect ${n.asset_id}`} onClick={() => onDisconnect(n)}><LinkOffIcon fontSize="small" /></IconButton></Tooltip>
      ) : undefined}
    >
      <ListItemText
        primary={<AssetLink asset={n} showName />}
        secondary={`${dir === 'up' ? 'supplied by' : 'supplies'} · ${n.connection_type}${n.normally_open ? ' · normally open' : ''} · ${n.state}`}
      />
    </ListItem>
  );
}

function Connectivity({ id, type }: { id: string; type: string }) {
  const q = useAssetDetail(id);
  const m = useAssetMutations();
  const can = useAuth((s) => s.can);
  const canConn = can('assets:connectivity');
  const canSwitch = can(['assets:connectivity', 'ops:switch']);
  const [dir, setDir] = useState<'down' | 'up'>('down');
  const [other, setOther] = useState<PickedAsset | null>(null);
  const [ctype, setCtype] = useState('feeds');
  const [check, setCheck] = useState<any>(null);
  const [msg, setMsg] = useState<{ sev: 'success' | 'error' | 'info'; text: string } | null>(null);
  const [toDisconnect, setToDisconnect] = useState<Neighbour | null>(null);
  const [reason, setReason] = useState('');
  const impact = useApiQuery<any>(`/assets/${encodeURIComponent(id)}/impact`, undefined, { enabled: false });

  const body = () => (dir === 'down' ? { from_asset_id: id, to_asset_id: other!.asset_id, connection_type: ctype } : { from_asset_id: other!.asset_id, to_asset_id: id, connection_type: ctype });
  const validate = async () => {
    setMsg(null);
    try {
      setCheck((await api.post('/connections/validate', body())).data);
    } catch (e) {
      setCheck(null);
      setMsg({ sev: 'error', text: errorMessage(e) });
    }
  };
  const connect = async () => {
    try {
      await m.connect.mutateAsync(body());
      setMsg({ sev: 'success', text: `Connected ${other!.asset_id}.` });
      setOther(null);
      setCheck(null);
    } catch (e) {
      const err = toApiError(e);
      setMsg({ sev: 'error', text: err.message });
      if ((err as any).details?.checks) setCheck({ ok: false, errors: (err as any).details.checks.filter((c: any) => !c.passed), checks: (err as any).details.checks });
    }
  };
  const doSwitch = async (action: 'open' | 'close') => {
    try {
      const r = await m.switchAsset.mutateAsync({ id, action, reason: reason || undefined });
      setMsg({ sev: 'success', text: `Switch ${action === 'open' ? 'opened' : 'closed'} in the network model.${r?.impact?.consumers ? ` ${r.impact.consumers.length ?? r.impact.consumers} consumers affected.` : ''}` });
      setReason('');
    } catch (e) {
      setMsg({ sev: 'error', text: errorMessage(e) });
    }
  };

  if (q.isLoading) return <LoadingState />;
  if (q.isError || !q.data) return <ErrorState error={q.error} onRetry={() => q.refetch()} />;
  const a = q.data;
  return (
    <Box sx={{ display: 'grid', gap: 2 }}>
      <Alert severity="info">Actual network mode: connectivity edits change the registered topology and are audited. SLD edits go through version approval.</Alert>
      {msg && <Alert severity={msg.sev} onClose={() => setMsg(null)}>{msg.text}</Alert>}
      {SWITCH_TYPES.includes(type) && (
        <Box sx={{ p: 1.5, border: 1, borderColor: 'divider', borderRadius: 1.5 }}>
          <Typography variant="subtitle2">Switch state: <b>{a.switch_state ?? 'unknown'}</b></Typography>
          {canSwitch ? (
            <Box sx={{ display: 'flex', gap: 1, mt: 1, flexWrap: 'wrap', alignItems: 'center' }}>
              <TextField size="small" label="Reason (audit note)" value={reason} onChange={(e) => setReason(e.target.value)} sx={{ flex: 1, minWidth: 200 }} />
              <Button size="small" variant="outlined" color="warning" disabled={a.switch_state === 'open' || m.switchAsset.isPending} onClick={() => doSwitch('open')}>Open</Button>
              <Button size="small" variant="outlined" disabled={a.switch_state === 'closed' || m.switchAsset.isPending} onClick={() => doSwitch('close')}>Close</Button>
            </Box>
          ) : <Typography variant="caption" color="text.secondary">You do not have permission to operate switches.</Typography>}
          <Typography variant="caption" color="text.secondary" sx={{ display: 'block', mt: 0.5 }}>Updates the network model; field switching is performed through the simulator only after approval.</Typography>
        </Box>
      )}
      <Box>
        <Typography variant="overline" color="text.secondary">Upstream ({a.upstream.length})</Typography>
        <List dense disablePadding>{a.upstream.length ? a.upstream.map((n) => <ConnRow key={n.connection_id} n={n} dir="up" canEdit={canConn} onDisconnect={setToDisconnect} />) : <EmptyState title="No upstream connection" />}</List>
      </Box>
      <Box>
        <Typography variant="overline" color="text.secondary">Downstream ({a.downstream.length})</Typography>
        <List dense disablePadding>{a.downstream.length ? a.downstream.map((n) => <ConnRow key={n.connection_id} n={n} dir="down" canEdit={canConn} onDisconnect={setToDisconnect} />) : <EmptyState title="No downstream connection" />}</List>
      </Box>
      <Box>
        <Button size="small" onClick={() => impact.refetch()} disabled={impact.isFetching}>Show outage impact</Button>
        {impact.data && (
          <Typography variant="body2" sx={{ mt: 0.5 }}>
            Losing this asset de-energises {Math.max((impact.data.nodes?.length ?? 1) - 1, 0)} downstream assets
            {impact.data.consumers != null ? ` and ${Array.isArray(impact.data.consumers) ? impact.data.consumers.length : impact.data.consumers} consumers` : ''}.
          </Typography>
        )}
      </Box>
      {canConn && (
        <Box sx={{ p: 1.5, border: 1, borderColor: 'divider', borderRadius: 1.5, display: 'grid', gap: 1.5 }}>
          <Typography variant="subtitle2">Add connection</Typography>
          <Box sx={{ display: 'grid', gap: 1.5, gridTemplateColumns: '1fr 1fr' }}>
            <TextField size="small" select label="This asset…" value={dir} onChange={(e) => { setDir(e.target.value as any); setCheck(null); }}>
              <MenuItem value="down">supplies (this → other)</MenuItem>
              <MenuItem value="up">is supplied by (other → this)</MenuItem>
            </TextField>
            <TextField size="small" select label="Connection type" value={ctype} onChange={(e) => { setCtype(e.target.value); setCheck(null); }}>
              {CONNECTION_TYPES.map((c) => <MenuItem key={c} value={c}>{c}</MenuItem>)}
            </TextField>
          </Box>
          <AssetPicker label="Other asset" value={other} onChange={(v) => { setOther(v); setCheck(null); }} excludeId={id} />
          {check && (
            <Alert severity={check.ok ? 'success' : 'error'}>
              {check.ok ? 'All connectivity rules pass.' : 'Rejected by the connectivity rules:'}
              <ul style={{ margin: '4px 0 0', paddingLeft: 18 }}>
                {(check.ok ? (check.warnings ?? []) : (check.errors ?? [])).map((c: any, i: number) => <li key={i}>{c.message}</li>)}
              </ul>
            </Alert>
          )}
          <Box sx={{ display: 'flex', gap: 1 }}>
            <Button size="small" variant="outlined" disabled={!other} onClick={validate}>Check rules</Button>
            <Button size="small" variant="contained" disabled={!other || m.connect.isPending} onClick={connect}>{m.connect.isPending ? 'Connecting…' : 'Connect'}</Button>
          </Box>
        </Box>
      )}
      <ConfirmDialog
        open={!!toDisconnect}
        danger
        title="Disconnect assets?"
        message={toDisconnect && <>Remove the <b>{toDisconnect.connection_type}</b> connection between <b>{id}</b> and <b>{toDisconnect.asset_id}</b>. Downstream assets may lose their supply path in the model.</>}
        confirmLabel="Disconnect"
        onClose={() => setToDisconnect(null)}
        onConfirm={async () => {
          await m.disconnect.mutateAsync(toDisconnect!.connection_id);
          setMsg({ sev: 'success', text: `Disconnected ${toDisconnect!.asset_id}.` });
          setToDisconnect(null);
        }}
      />
    </Box>
  );
}

function History({ id }: { id: string }) {
  const q = useApiQuery<{ items: any[]; total: number }>(`/assets/${encodeURIComponent(id)}/history`, { page_size: 50 });
  if (q.isLoading) return <LoadingState />;
  if (q.isError) return <ErrorState error={q.error} onRetry={() => q.refetch()} />;
  if (!q.data?.items.length) return <EmptyState title="No history yet" />;
  return (
    <List dense disablePadding>
      {q.data.items.map((h) => (
        <ListItem key={h.id} divider alignItems="flex-start">
          <ListItemText
            primary={<><b>{h.action.replace(/_/g, ' ')}</b> · {h.actor ?? 'system'}</>}
            secondary={<>{new Date(h.ts).toLocaleString()}{h.note ? ` · ${h.note}` : ''}{h.after ? <Box component="pre" className="mono" sx={{ m: 0, fontSize: '0.7rem', whiteSpace: 'pre-wrap' }}>{JSON.stringify(h.after, null, 1).slice(0, 400)}</Box> : null}</>}
          />
        </ListItem>
      ))}
    </List>
  );
}

function MaintenancePanel({ id }: { id: string }) {
  const q = useApiQuery<Maintenance[] | { items: Maintenance[] }>(`/assets/${encodeURIComponent(id)}/maintenance`);
  const can = useAuth((s) => s.can);
  const m = useAssetMutations();
  const [edit, setEdit] = useState<Maintenance | null | 'new'>(null);
  const [del, setDel] = useState<Maintenance | null>(null);
  const items = (Array.isArray(q.data) ? q.data : q.data?.items) ?? [];
  const today = new Date().toISOString().slice(0, 10);
  if (q.isLoading) return <LoadingState />;
  if (q.isError) return <ErrorState error={q.error} onRetry={() => q.refetch()} />;
  return (
    <Box>
      {can('assets:write') && <Button size="small" variant="contained" sx={{ mb: 1 }} onClick={() => setEdit('new')}>Add record</Button>}
      {!items.length ? <EmptyState title="No maintenance records" /> : (
        <List dense disablePadding>
          {items.map((r) => {
            const overdue = r.due_date && r.due_date < today && (r.status === 'planned' || r.status === 'in_progress');
            return (
              <ListItem key={r.id} divider>
                <ListItemText
                  primary={<>{r.kind} · <StatusChip level={r.status === 'completed' ? 'normal' : overdue ? 'critical' : r.status === 'cancelled' ? 'nocomms' : 'warning'} label={overdue ? 'overdue' : r.status.replace('_', ' ')} /></>}
                  secondary={`${r.description ?? ''}${r.due_date ? ` · due ${r.due_date}` : ''}${r.performed_by ? ` · ${r.performed_by}` : ''}`}
                />
                {can('assets:write') && (
                  <Box sx={{ display: 'flex', gap: 0.5 }}>
                    <Button size="small" onClick={() => setEdit(r)}>Edit</Button>
                    <Button size="small" color="error" onClick={() => setDel(r)}>Delete</Button>
                  </Box>
                )}
              </ListItem>
            );
          })}
        </List>
      )}
      <MaintenanceDialog open={edit !== null} onClose={() => setEdit(null)} assetId={id} record={edit === 'new' ? null : edit} />
      <ConfirmDialog open={!!del} danger title="Delete maintenance record?" message={`Record #${del?.id} (${del?.kind}) will be removed.`} confirmLabel="Delete" onClose={() => setDel(null)}
        onConfirm={async () => { await m.deleteMaintenance.mutateAsync(del!.id); setDel(null); }} />
    </Box>
  );
}

interface Props {
  assetId: string | null;
  assetType?: string;
  onClose: () => void;
}

/** Right-hand drawer with the asset's details, connectivity management, history and maintenance. */
export function AssetDrawer({ assetId, onClose }: Props) {
  const [tab, setTab] = useState(0);
  const detail = useAssetDetail(assetId);
  const can = useAuth((s) => s.can);
  const [editing, setEditing] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const type = detail.data?.asset_type ?? '';
  return (
    <Drawer anchor="right" open={!!assetId} onClose={onClose} slotProps={{ paper: { sx: { width: { xs: '100%', sm: 560 }, maxWidth: '100vw' } } }}>
      {assetId && (
        <Box sx={{ p: 2, display: 'flex', flexDirection: 'column', gap: 1.5, height: '100%' }}>
          <Box sx={{ display: 'flex', alignItems: 'flex-start', gap: 1 }}>
            <Box sx={{ flex: 1, minWidth: 0 }}>
              <Typography variant="h6" className="mono">{assetId}</Typography>
              <Typography variant="body2" color="text.secondary" noWrap>{detail.data?.name ?? ' '}</Typography>
            </Box>
            {can('assets:write') && detail.data && <Button size="small" variant="outlined" onClick={() => setEditing(true)}>Edit</Button>}
            {can('assets:delete') && detail.data && <Button size="small" variant="outlined" color="error" onClick={() => setDeleting(true)}>Delete</Button>}
            <IconButton aria-label="Close" onClick={onClose}><CloseIcon /></IconButton>
          </Box>
          <Tabs value={tab} onChange={(_, v) => setTab(v)} variant="scrollable" scrollButtons="auto">
            <Tab label="Details" /><Tab label="Connectivity" /><Tab label="History" /><Tab label="Maintenance" />
          </Tabs>
          <Box sx={{ flex: 1, overflow: 'auto', pb: 2 }}>
            {tab === 0 && <Details id={assetId} />}
            {tab === 1 && <Connectivity id={assetId} type={type} />}
            {tab === 2 && <History id={assetId} />}
            {tab === 3 && <MaintenancePanel id={assetId} />}
          </Box>
          {detail.data && <AssetFormDialog open={editing} onClose={() => setEditing(false)} asset={detail.data as any} />}
          <DeleteAssetFlow asset={deleting ? { asset_id: assetId } : null} onClose={() => setDeleting(false)} onDeleted={() => onClose()} />
        </Box>
      )}
    </Drawer>
  );
}
