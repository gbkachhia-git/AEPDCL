import {
  Alert, Box, Button, Card, CardContent, Chip, Dialog, DialogActions, DialogContent, DialogTitle, FormControlLabel, IconButton, MenuItem, Stack, Switch, Table,
  TableBody, TableCell, TableContainer, TableHead, TableRow, TextField, Tooltip, Typography,
} from '@mui/material';
import AddIcon from '@mui/icons-material/Add';
import DeleteIcon from '@mui/icons-material/Delete';
import EditIcon from '@mui/icons-material/Edit';
import PlayArrowIcon from '@mui/icons-material/PlayArrow';
import { useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import { ConfirmDialog, ErrorState, JsonViewer, LoadingState } from '@/components';
import { useApi, useApiQuery } from '@/hooks/useApi';
import { errorMessage } from '@/lib/http';
import { useAuth } from '@/stores/auth';
import { SectionTitle, useToast } from './common';
import type { MappingRule, RouteRule } from './types';

interface Meta { transforms: string[]; unit_conversions: Record<string, string>; entities: string[]; telemetry_value_fields: string[] }

const EMPTY_MAP: Omit<MappingRule, 'id'> = { name: '', connector_key: null, entity: 'telemetry', source_field: '', target_field: '', transform: 'none', params: {}, required: false, enabled: true, position: 0 };

function paramsFor(transform: string): { key: string; label: string; type: 'number' | 'text' | 'unit' | 'cast' | 'json' }[] {
  switch (transform) {
    case 'scale': return [{ key: 'factor', label: 'Factor', type: 'number' }];
    case 'offset': return [{ key: 'offset', label: 'Offset', type: 'number' }];
    case 'unit': return [{ key: 'conversion', label: 'Conversion', type: 'unit' }];
    case 'default': return [{ key: 'value', label: 'Default value', type: 'text' }];
    case 'enum': return [{ key: 'map', label: 'Value map (JSON, e.g. {"ON":"closed"})', type: 'json' }];
    case 'cast': return [{ key: 'to', label: 'Cast to', type: 'cast' }];
    case 'round': return [{ key: 'digits', label: 'Decimal digits', type: 'number' }];
    case 'clamp': return [{ key: 'min', label: 'Min', type: 'number' }, { key: 'max', label: 'Max', type: 'number' }];
    case 'template': return [{ key: 'template', label: 'Template, e.g. {site}-{n}', type: 'text' }];
    default: return [];
  }
}

function MappingDialog({ initial, meta, connectors, onClose, onSaved }: { initial: Partial<MappingRule>; meta: Meta; connectors: string[]; onClose: () => void; onSaved: () => void }) {
  const api = useApi();
  const toast = useToast();
  const [m, setM] = useState<Omit<MappingRule, 'id'>>({ ...EMPTY_MAP, ...initial });
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const setP = (k: string, v: unknown) => setM((x) => ({ ...x, params: { ...x.params, [k]: v } }));
  const save = async () => {
    setBusy(true);
    setErr(null);
    try {
      const body = { ...m, connector_key: m.connector_key || null };
      if (initial.id) await api.put(`/integration/mappings/${initial.id}`, body);
      else await api.post('/integration/mappings', body);
      toast('Mapping saved');
      onSaved();
      onClose();
    } catch (e) {
      setErr(errorMessage(e));
    } finally {
      setBusy(false);
    }
  };
  return (
    <Dialog open onClose={onClose} maxWidth="sm" fullWidth>
      <DialogTitle>{initial.id ? 'Edit field mapping' : 'New field mapping'}</DialogTitle>
      <DialogContent>
        <Stack spacing={2} sx={{ mt: 1 }}>
          {err ? <Alert severity="error">{err}</Alert> : null}
          <TextField label="Name" size="small" value={m.name} onChange={(e) => setM({ ...m, name: e.target.value })} />
          <Stack direction="row" spacing={1.5}>
            <TextField select label="Entity" size="small" value={m.entity} onChange={(e) => setM({ ...m, entity: e.target.value })} sx={{ flex: 1 }}>
              {meta.entities.map((e) => <MenuItem key={e} value={e}>{e}</MenuItem>)}
            </TextField>
            <TextField select label="Applies to connector" size="small" value={m.connector_key ?? ''} onChange={(e) => setM({ ...m, connector_key: e.target.value || null })} sx={{ flex: 1 }}>
              <MenuItem value="">All connectors</MenuItem>
              {connectors.map((c) => <MenuItem key={c} value={c}>{c}</MenuItem>)}
            </TextField>
          </Stack>
          <Stack direction="row" spacing={1.5}>
            <TextField label="Source field (dotted path)" size="small" value={m.source_field} onChange={(e) => setM({ ...m, source_field: e.target.value })} sx={{ flex: 1 }} placeholder="demand_w" />
            <TextField label="Target field (dotted path)" size="small" value={m.target_field} onChange={(e) => setM({ ...m, target_field: e.target.value })} sx={{ flex: 1 }} placeholder="values.p_kw" inputProps={{ list: "tel-fields" }} />
            <datalist id="tel-fields">{meta.telemetry_value_fields.map((f) => <option key={f} value={`values.${f}`} />)}</datalist>
          </Stack>
          <TextField select label="Transform" size="small" value={m.transform} onChange={(e) => setM({ ...m, transform: e.target.value, params: {} })}>
            {meta.transforms.map((t) => <MenuItem key={t} value={t}>{t}</MenuItem>)}
          </TextField>
          {paramsFor(m.transform).map((p) => p.type === 'unit' ? (
            <TextField key={p.key} select label={p.label} size="small" value={(m.params[p.key] as string) ?? ''} onChange={(e) => setP(p.key, e.target.value)}>
              {Object.entries(meta.unit_conversions).map(([k, d]) => <MenuItem key={k} value={k}>{d} ({k})</MenuItem>)}
            </TextField>
          ) : p.type === 'cast' ? (
            <TextField key={p.key} select label={p.label} size="small" value={(m.params[p.key] as string) ?? ''} onChange={(e) => setP(p.key, e.target.value)}>
              {['int', 'float', 'str', 'bool', 'datetime', 'epoch'].map((k) => <MenuItem key={k} value={k}>{k}</MenuItem>)}
            </TextField>
          ) : p.type === 'json' ? (
            <TextField key={p.key} label={p.label} size="small" multiline minRows={2} value={typeof m.params[p.key] === 'string' ? (m.params[p.key] as string) : JSON.stringify(m.params[p.key] ?? {})}
              onChange={(e) => { try { setP(p.key, JSON.parse(e.target.value)); } catch { setP(p.key, e.target.value); } }} />
          ) : (
            <TextField key={p.key} label={p.label} size="small" type={p.type === 'number' ? 'number' : 'text'} value={(m.params[p.key] as string | number) ?? ''}
              onChange={(e) => setP(p.key, p.type === 'number' && e.target.value !== '' ? Number(e.target.value) : e.target.value)} />
          ))}
          <Stack direction="row" spacing={2}>
            <FormControlLabel control={<Switch checked={m.required} onChange={(e) => setM({ ...m, required: e.target.checked })} />} label="Source field required" />
            <FormControlLabel control={<Switch checked={m.enabled} onChange={(e) => setM({ ...m, enabled: e.target.checked })} />} label="Enabled" />
            <TextField label="Order" size="small" type="number" value={m.position} onChange={(e) => setM({ ...m, position: Number(e.target.value) })} sx={{ width: 90 }} />
          </Stack>
        </Stack>
      </DialogContent>
      <DialogActions>
        <Button onClick={onClose}>Cancel</Button>
        <Button variant="contained" onClick={save} disabled={busy || !m.name || !m.source_field || !m.target_field}>Save</Button>
      </DialogActions>
    </Dialog>
  );
}

function MappingTester({ connectors }: { connectors: string[] }) {
  const api = useApi();
  const [connector, setConnector] = useState('generic-ami');
  const [entity, setEntity] = useState('telemetry');
  const [sample, setSample] = useState('{\n  "meter_id": "MTR-000001",\n  "read_time": "2026-11-01T10:00:00+05:30",\n  "demand_w": 4200,\n  "volts_ll": 415,\n  "register_wh": 1250000,\n  "pf": 1.2\n}');
  const [res, setRes] = useState<Record<string, unknown> | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const run = async () => {
    setErr(null);
    try {
      setRes(await api.post<Record<string, unknown>>('/integration/mappings/test', { entity, connector_key: connector || null, sample: JSON.parse(sample) }));
    } catch (e) {
      setRes(null);
      setErr(e instanceof SyntaxError ? `Sample is not valid JSON: ${e.message}` : errorMessage(e));
    }
  };
  return (
    <Card variant="outlined">
      <CardContent>
        <SectionTitle hint="Paste a vendor payload, pick the connector whose rules apply, and see the normalised record and any validation errors — nothing is stored.">Test mapping on a sample payload</SectionTitle>
        <Stack direction={{ xs: 'column', md: 'row' }} spacing={2} alignItems="flex-start">
          <Stack spacing={1} sx={{ flex: 1, width: '100%' }}>
            <Stack direction="row" spacing={1}>
              <TextField select size="small" label="Connector" value={connector} onChange={(e) => setConnector(e.target.value)} sx={{ minWidth: 190 }}>
                <MenuItem value="">(global rules only)</MenuItem>
                {connectors.map((c) => <MenuItem key={c} value={c}>{c}</MenuItem>)}
              </TextField>
              <TextField select size="small" label="Entity" value={entity} onChange={(e) => setEntity(e.target.value)} sx={{ minWidth: 130 }}>
                {['telemetry', 'event', 'alarm', 'asset', 'consumer'].map((e) => <MenuItem key={e} value={e}>{e}</MenuItem>)}
              </TextField>
              <Button variant="contained" startIcon={<PlayArrowIcon />} onClick={run}>Run</Button>
            </Stack>
            <TextField multiline minRows={9} value={sample} onChange={(e) => setSample(e.target.value)} fullWidth inputProps={{ style: { fontFamily: 'monospace', fontSize: 12 }, 'aria-label': 'Sample JSON payload' }} />
          </Stack>
          <Box sx={{ flex: 1, width: '100%' }}>
            {err ? <Alert severity="error">{err}</Alert> : null}
            {res ? (
              <Stack spacing={1}>
                <Stack direction="row" spacing={1}>
                  <Chip size="small" label={`${res.rules_applied} rule(s) applied`} />
                  {res.valid === true ? <Chip size="small" color="success" label="valid telemetry record" /> : null}
                  {res.valid === false ? <Chip size="small" color="error" label="invalid" /> : null}
                </Stack>
                {(res.errors as string[] | undefined)?.length ? <Alert severity="warning">{(res.errors as string[]).join(' · ')}</Alert> : null}
                {res.validation_error ? <Alert severity="error">{String(res.validation_error)}</Alert> : null}
                <Typography variant="caption" color="text.secondary">Mapped output</Typography>
                <JsonViewer data={res.output} defaultExpandDepth={3} maxHeight={260} />
              </Stack>
            ) : <Typography variant="body2" color="text.secondary">Run the test to see the mapped record.</Typography>}
          </Box>
        </Stack>
      </CardContent>
    </Card>
  );
}

function RouteDialog({ initial, kinds, severities, systems, onClose, onSaved }: { initial: Partial<RouteRule>; kinds: string[]; severities: string[]; systems: string[]; onClose: () => void; onSaved: () => void }) {
  const api = useApi();
  const toast = useToast();
  const [r, setR] = useState<Omit<RouteRule, 'id'>>({ name: '', kind: 'alert', min_severity: 'info', target_system: 'SCADA', protocol: 'rest', enabled: true, ...initial });
  const [err, setErr] = useState<string | null>(null);
  const save = async () => {
    try {
      if (initial.id) await api.put(`/integration/routes/${initial.id}`, r);
      else await api.post('/integration/routes', r);
      toast('Route saved');
      onSaved();
      onClose();
    } catch (e) {
      setErr(errorMessage(e));
    }
  };
  return (
    <Dialog open onClose={onClose} maxWidth="xs" fullWidth>
      <DialogTitle>{initial.id ? 'Edit route' : 'New route'}</DialogTitle>
      <DialogContent>
        <Stack spacing={2} sx={{ mt: 1 }}>
          {err ? <Alert severity="error">{err}</Alert> : null}
          <TextField label="Name" size="small" value={r.name} onChange={(e) => setR({ ...r, name: e.target.value })} />
          <TextField select label="Insight kind" size="small" value={r.kind} onChange={(e) => setR({ ...r, kind: e.target.value })}>
            <MenuItem value="*">* (any kind)</MenuItem>
            {kinds.map((k) => <MenuItem key={k} value={k}>{k}</MenuItem>)}
          </TextField>
          <TextField select label="Minimum severity" size="small" value={r.min_severity} onChange={(e) => setR({ ...r, min_severity: e.target.value })}>
            {severities.map((k) => <MenuItem key={k} value={k}>{k}</MenuItem>)}
          </TextField>
          <TextField select label="Target system" size="small" value={r.target_system} onChange={(e) => setR({ ...r, target_system: e.target.value })}>
            {systems.map((k) => <MenuItem key={k} value={k}>{k}</MenuItem>)}
          </TextField>
          <TextField select label="Protocol" size="small" value={r.protocol} onChange={(e) => setR({ ...r, protocol: e.target.value })}>
            {['rest', 'mqtt', 'both'].map((k) => <MenuItem key={k} value={k}>{k}</MenuItem>)}
          </TextField>
          <FormControlLabel control={<Switch checked={r.enabled} onChange={(e) => setR({ ...r, enabled: e.target.checked })} />} label="Enabled" />
        </Stack>
      </DialogContent>
      <DialogActions>
        <Button onClick={onClose}>Cancel</Button>
        <Button variant="contained" onClick={save} disabled={!r.name}>Save</Button>
      </DialogActions>
    </Dialog>
  );
}

export default function MappingsTab() {
  const api = useApi();
  const qc = useQueryClient();
  const toast = useToast();
  const canManage = useAuth((s) => s.can('integration:manage'));
  const meta = useApiQuery<Meta>('/integration/mappings/meta');
  const maps = useApiQuery<{ items: MappingRule[] }>('/integration/mappings');
  const routes = useApiQuery<{ items: RouteRule[]; kinds: string[]; severities: string[]; target_systems: string[] }>('/integration/routes');
  const conns = useApiQuery<{ items: { key: string }[] }>('/integration/connectors');
  const [editMap, setEditMap] = useState<Partial<MappingRule> | null>(null);
  const [editRoute, setEditRoute] = useState<Partial<RouteRule> | null>(null);
  const [delMap, setDelMap] = useState<MappingRule | null>(null);
  const [delRoute, setDelRoute] = useState<RouteRule | null>(null);
  const refresh = () => { qc.invalidateQueries({ queryKey: ['/integration/mappings'] }); qc.invalidateQueries({ queryKey: ['/integration/routes'] }); };

  if (meta.isLoading || maps.isLoading || routes.isLoading) return <LoadingState />;
  if (meta.isError || maps.isError || routes.isError || !meta.data || !maps.data || !routes.data) return <ErrorState error={meta.error ?? maps.error ?? routes.error} onRetry={refresh} />;
  const connectorKeys = (conns.data?.items ?? []).map((c) => c.key);

  const toggleRoute = async (r: RouteRule) => {
    try {
      await api.put(`/integration/routes/${r.id}`, { name: r.name, kind: r.kind, min_severity: r.min_severity, target_system: r.target_system, protocol: r.protocol, enabled: !r.enabled });
      refresh();
    } catch (e) { toast(errorMessage(e), 'error'); }
  };

  return (
    <Stack spacing={2}>
      <Card variant="outlined">
        <CardContent>
          <Stack direction="row" justifyContent="space-between" alignItems="flex-start">
            <SectionTitle hint="Rename, unit-convert, scale, default, enum-map, cast, clamp and template fields as data enters the platform (telemetry, events, alarms, assets, consumers).">Field mappings &amp; transformations</SectionTitle>
            {canManage ? <Button size="small" variant="contained" startIcon={<AddIcon />} onClick={() => setEditMap({})}>Add mapping</Button> : null}
          </Stack>
          <TableContainer>
            <Table size="small" aria-label="Field mappings">
              <TableHead><TableRow><TableCell>Connector</TableCell><TableCell>Entity</TableCell><TableCell>Name</TableCell><TableCell>Source → target</TableCell><TableCell>Transform</TableCell><TableCell>Required</TableCell><TableCell>On</TableCell><TableCell align="right">Actions</TableCell></TableRow></TableHead>
              <TableBody>
                {maps.data.items.map((m) => (
                  <TableRow key={m.id} hover sx={{ opacity: m.enabled ? 1 : 0.55 }}>
                    <TableCell>{m.connector_key ?? <em>all</em>}</TableCell><TableCell>{m.entity}</TableCell><TableCell>{m.name}</TableCell>
                    <TableCell><code>{m.source_field}</code> → <code>{m.target_field}</code></TableCell>
                    <TableCell>{m.transform}{Object.keys(m.params ?? {}).length ? <Typography component="span" variant="caption" color="text.secondary"> {JSON.stringify(m.params)}</Typography> : null}</TableCell>
                    <TableCell>{m.required ? 'yes' : ''}</TableCell><TableCell>{m.enabled ? '✓' : '—'}</TableCell>
                    <TableCell align="right">
                      {canManage ? <>
                        <Tooltip title="Edit"><IconButton size="small" aria-label={`Edit mapping ${m.name}`} onClick={() => setEditMap(m)}><EditIcon fontSize="small" /></IconButton></Tooltip>
                        <Tooltip title="Delete"><IconButton size="small" aria-label={`Delete mapping ${m.name}`} onClick={() => setDelMap(m)}><DeleteIcon fontSize="small" /></IconButton></Tooltip>
                      </> : null}
                    </TableCell>
                  </TableRow>
                ))}
                {!maps.data.items.length ? <TableRow><TableCell colSpan={8}>No mappings defined — records are ingested as received.</TableCell></TableRow> : null}
              </TableBody>
            </Table>
          </TableContainer>
        </CardContent>
      </Card>

      <MappingTester connectors={connectorKeys} />

      <Card variant="outlined">
        <CardContent>
          <Stack direction="row" justifyContent="space-between" alignItems="flex-start">
            <SectionTitle hint="Which external systems receive which AI insights. An insight is delivered to every enabled route whose kind matches and whose minimum severity is met.">Outbound insight routing</SectionTitle>
            {canManage ? <Button size="small" variant="contained" startIcon={<AddIcon />} onClick={() => setEditRoute({})}>Add route</Button> : null}
          </Stack>
          <TableContainer>
            <Table size="small" aria-label="Insight routes">
              <TableHead><TableRow><TableCell>Insight kind</TableCell><TableCell>Min severity</TableCell><TableCell>Target system</TableCell><TableCell>Protocol</TableCell><TableCell>Enabled</TableCell><TableCell align="right">Actions</TableCell></TableRow></TableHead>
              <TableBody>
                {routes.data.items.map((r) => (
                  <TableRow key={r.id} hover sx={{ opacity: r.enabled ? 1 : 0.55 }}>
                    <TableCell>{r.kind}</TableCell><TableCell>{r.min_severity}</TableCell><TableCell><Chip size="small" label={r.target_system} /></TableCell><TableCell>{r.protocol}</TableCell>
                    <TableCell><Switch size="small" checked={r.enabled} disabled={!canManage} onChange={() => toggleRoute(r)} inputProps={{ 'aria-label': `${r.enabled ? 'Disable' : 'Enable'} route ${r.name}` }} /></TableCell>
                    <TableCell align="right">
                      {canManage ? <>
                        <Tooltip title="Edit"><IconButton size="small" aria-label={`Edit route ${r.name}`} onClick={() => setEditRoute(r)}><EditIcon fontSize="small" /></IconButton></Tooltip>
                        <Tooltip title="Delete"><IconButton size="small" aria-label={`Delete route ${r.name}`} onClick={() => setDelRoute(r)}><DeleteIcon fontSize="small" /></IconButton></Tooltip>
                      </> : null}
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </TableContainer>
        </CardContent>
      </Card>

      {editMap ? <MappingDialog initial={editMap} meta={meta.data} connectors={connectorKeys} onClose={() => setEditMap(null)} onSaved={refresh} /> : null}
      {editRoute ? <RouteDialog initial={editRoute} kinds={routes.data.kinds} severities={routes.data.severities} systems={routes.data.target_systems} onClose={() => setEditRoute(null)} onSaved={refresh} /> : null}
      <ConfirmDialog open={!!delMap} danger title="Delete mapping?" message={`“${delMap?.name}” will stop being applied to new records.`} confirmLabel="Delete"
        onClose={() => setDelMap(null)} onConfirm={async () => { await api.del(`/integration/mappings/${delMap!.id}`); toast('Mapping deleted'); refresh(); }} />
      <ConfirmDialog open={!!delRoute} danger title="Delete route?" message={`“${delRoute?.name}” will no longer receive insights.`} confirmLabel="Delete"
        onClose={() => setDelRoute(null)} onConfirm={async () => { await api.del(`/integration/routes/${delRoute!.id}`); toast('Route deleted'); refresh(); }} />
    </Stack>
  );
}
