import { Autocomplete, Box, Button, Divider, FormControlLabel, MenuItem, Paper, Stack, Switch, TextField, ToggleButton, ToggleButtonGroup, Typography } from '@mui/material';
import DeleteIcon from '@mui/icons-material/DeleteOutline';
import RotateRightIcon from '@mui/icons-material/RotateRight';
import AccountTreeIcon from '@mui/icons-material/AccountTree';
import OpenWithIcon from '@mui/icons-material/OpenWith';
import { useEffect, useMemo, useState } from 'react';
import { searchAssets, getAsset, type AssetHit } from './api';
import { TYPE_LABEL } from './patch';
import { useSld } from './store';
import { SWITCHING, type SldEdge, type SldNode, type SldType } from './types';

const num = (v: string): number | null => (v.trim() === '' || Number.isNaN(Number(v)) ? null : Number(v));
const STATUSES = ['in_service', 'out_of_service', 'standby', 'proposed', 'existing'];
const INSERTABLE: SldType[] = ['circuit_breaker', 'isolator', 'switch', 'meter', 'capacitor_bank'];

function NumField({ label, value, onChange, disabled, unit }: { label: string; value: number | null | undefined; onChange: (v: number | null) => void; disabled?: boolean; unit?: string }) {
  const [txt, setTxt] = useState(value == null ? '' : String(value));
  useEffect(() => setTxt(value == null ? '' : String(value)), [value]);
  return (
    <TextField size="small" label={label} value={txt} disabled={disabled} InputProps={{ endAdornment: unit ? <Typography variant="caption" color="text.secondary">{unit}</Typography> : undefined }}
      onChange={(e) => { setTxt(e.target.value); const n = num(e.target.value); if (e.target.value.trim() === '' || n != null) onChange(n); }} />
  );
}

function AssetPicker({ node, disabled }: { node: SldNode; disabled: boolean }) {
  const edit = useSld((s) => s.editNode);
  const [opts, setOpts] = useState<AssetHit[]>([]);
  const [q, setQ] = useState('');
  useEffect(() => {
    if (q.trim().length < 2) return setOpts([]);
    const h = setTimeout(() => searchAssets(q).then(setOpts).catch(() => setOpts([])), 250);
    return () => clearTimeout(h);
  }, [q]);
  const link = async (a: AssetHit | string | null) => {
    if (!a) return;
    const id = typeof a === 'string' ? a : a.asset_id;
    if (typeof a === 'string') return edit(node.id, { asset_id: id }, `Set asset id ${id}`);
    try {
      const d = await getAsset(id);
      const at = (d.attrs ?? {}) as Record<string, number>;
      const patch: Partial<SldNode['data']> = { asset_id: id, label: a.name || id };
      if (node.type === 'power_transformer' || node.type === 'distribution_transformer') {
        patch.hv_kv = at.hv_kv ?? d.voltage_kv ?? node.data.hv_kv;
        patch.lv_kv = at.lv_kv ?? node.data.lv_kv;
      } else if (d.voltage_kv != null) patch.voltage_kv = d.voltage_kv;
      if (d.rated_kva) Object.assign(patch, { rating: d.rated_kva, rating_unit: 'kVA' });
      edit(node.id, patch, `Link ${node.id} to ${id}`);
    } catch {
      edit(node.id, { asset_id: id, label: a.name || id }, `Link ${node.id} to ${id}`);
    }
  };
  return (
    <Autocomplete<AssetHit, false, false, true>
      freeSolo size="small" disabled={disabled} options={opts} filterOptions={(x) => x} inputValue={q || (node.data.asset_id ?? '')}
      onInputChange={(_, v, reason) => reason === 'input' && setQ(v)}
      getOptionLabel={(o) => (typeof o === 'string' ? o : `${o.asset_id} — ${o.name}`)}
      onChange={(_, v) => void link(v as AssetHit | string | null)}
      renderOption={(props, o) => <li {...props} key={o.asset_id}><Box><b>{o.asset_id}</b> <Typography component="span" variant="caption" color="text.secondary">{o.asset_type.replace(/_/g, ' ')} · {o.name}</Typography></Box></li>}
      renderInput={(p) => <TextField {...p} label="Asset ID (link to registry)" helperText="Type to search the asset registry, or enter a new id" />}
    />
  );
}

function NodeProps({ node }: { node: SldNode }) {
  const s = useSld();
  const ro = s.readOnly;
  const d = node.data;
  const t = node.type;
  const isTr = t === 'power_transformer' || t === 'distribution_transformer';
  const [dx, setDx] = useState('0');
  const [dy, setDy] = useState('0');
  const [deg, setDeg] = useState('90');
  const set = (p: Partial<SldNode['data']>) => s.editNode(node.id, p);
  return (
    <Stack spacing={1.25}>
      <Typography variant="subtitle2">{TYPE_LABEL[t]} {d.virtual && <Typography component="span" variant="caption" color="text.secondary">(aggregated helper)</Typography>}</Typography>
      <TextField size="small" label="Label" value={d.label ?? ''} disabled={ro} onChange={(e) => set({ label: e.target.value })} />
      {!d.virtual && <AssetPicker node={node} disabled={ro} />}
      {isTr ? (
        <Stack direction="row" spacing={1}>
          <NumField label="HV" unit="kV" value={d.hv_kv} disabled={ro} onChange={(v) => set({ hv_kv: v })} />
          <NumField label="LV" unit="kV" value={d.lv_kv} disabled={ro} onChange={(v) => set({ lv_kv: v })} />
        </Stack>
      ) : (
        <NumField label="Nominal voltage" unit="kV" value={d.voltage_kv} disabled={ro} onChange={(v) => set({ voltage_kv: v })} />
      )}
      {(isTr || t === 'feeder' || t === 'capacitor_bank' || t === 'generator' || t === 'solar_pv' || t === 'battery' || t === 'load') && (
        <Stack direction="row" spacing={1}>
          <NumField label="Rating" value={d.rating} disabled={ro} onChange={(v) => set({ rating: v })} />
          <TextField select size="small" label="Unit" value={d.rating_unit ?? 'kVA'} disabled={ro} sx={{ minWidth: 88 }} onChange={(e) => set({ rating_unit: e.target.value })}>
            {['kVA', 'MVA', 'A', 'kW'].map((u) => <MenuItem key={u} value={u}>{u}</MenuItem>)}
          </TextField>
        </Stack>
      )}
      {SWITCHING.includes(t) && (
        <>
          <TextField select size="small" label="State" value={d.state ?? 'closed'} disabled={ro} onChange={(e) => set({ state: e.target.value as 'open' | 'closed' })}
            helperText="Planned state in the diagram. Operating a real device is a controlled, approved action.">
            <MenuItem value="closed">Closed</MenuItem>
            <MenuItem value="open">Open</MenuItem>
          </TextField>
          {t === 'switch' && <FormControlLabel control={<Switch size="small" checked={!!d.normally_open} disabled={ro} onChange={(e) => set({ normally_open: e.target.checked })} />} label="Normally open (tie point)" />}
        </>
      )}
      {!d.virtual && (
        <TextField select size="small" label="Status" value={d.status ?? 'in_service'} disabled={ro} onChange={(e) => set({ status: e.target.value })}>
          {STATUSES.map((x) => <MenuItem key={x} value={x}>{x.replace(/_/g, ' ')}</MenuItem>)}
        </TextField>
      )}
      <Divider />
      <Typography variant="overline" color="text.secondary" sx={{ lineHeight: 1 }}>Orientation</Typography>
      <Stack direction="row" spacing={1} alignItems="center">
        <ToggleButtonGroup size="small" exclusive value={null} disabled={ro || t === 'busbar'}>
          <ToggleButton value="l" onClick={() => s.rotateSelected(-90)} aria-label="Rotate 90° left">↺ 90°</ToggleButton>
          <ToggleButton value="r" onClick={() => s.rotateSelected(90)} aria-label="Rotate 90° right"><RotateRightIcon fontSize="small" /> 90°</ToggleButton>
        </ToggleButtonGroup>
        <Typography variant="caption" color="text.secondary">Rotation {Math.round((node as unknown as { rotation?: number }).rotation ?? 0)}°</Typography>
      </Stack>
      <Divider />
      <Typography variant="overline" color="text.secondary" sx={{ lineHeight: 1 }}>Circuit tools</Typography>
      <Button size="small" startIcon={<AccountTreeIcon />} onClick={() => s.selectDownstream(node.id)}>Select downstream circuit</Button>
      <Stack direction="row" spacing={1} alignItems="center">
        <TextField size="small" label="dx" value={dx} onChange={(e) => setDx(e.target.value)} sx={{ width: 72 }} />
        <TextField size="small" label="dy" value={dy} onChange={(e) => setDy(e.target.value)} sx={{ width: 72 }} />
        <Button size="small" disabled={ro} startIcon={<OpenWithIcon />} onClick={() => void s.moveCircuit(node.id, num(dx) ?? 0, num(dy) ?? 0)}>Move circuit</Button>
      </Stack>
      <Stack direction="row" spacing={1} alignItems="center">
        <TextField size="small" label="Angle °" value={deg} onChange={(e) => setDeg(e.target.value)} sx={{ width: 96 }} />
        <Button size="small" disabled={ro} startIcon={<RotateRightIcon />} onClick={() => void s.rotateCircuit(node.id, num(deg) ?? 0, false)}>Rotate circuit</Button>
      </Stack>
      <Typography variant="caption" color="text.secondary">Moves/rotates everything fed from this element about it, as one undoable step.</Typography>
      <Button size="small" color="error" startIcon={<DeleteIcon />} disabled={ro || !!d.stub} onClick={() => s.deleteSelection()}>Delete element</Button>
    </Stack>
  );
}

function EdgeProps({ edge }: { edge: SldEdge }) {
  const s = useSld();
  const ro = s.readOnly;
  const d = edge.data ?? {};
  const [ins, setIns] = useState<SldType>('isolator');
  return (
    <Stack spacing={1.25}>
      <Typography variant="subtitle2">Link {edge.source} → {edge.target}</Typography>
      <TextField select size="small" label="Connection type" value={d.connection_type ?? 'line'} disabled={ro} onChange={(e) => s.editEdge(edge.id, { connection_type: e.target.value })}>
        {['line', 'feeds', 'switch', 'busbar', 'lt', 'der', 'tie'].map((x) => <MenuItem key={x} value={x}>{x}</MenuItem>)}
      </TextField>
      <FormControlLabel control={<Switch size="small" checked={!!d.normally_open} disabled={ro} onChange={(e) => s.editEdge(edge.id, { normally_open: e.target.checked })} />} label="Normally open (tie link)" />
      <TextField size="small" label="Conductor" value={d.conductor_type ?? ''} disabled={ro} onChange={(e) => s.editEdge(edge.id, { conductor_type: e.target.value || null })} />
      <NumField label="Length" unit="km" value={d.length_km} disabled={ro} onChange={(v) => s.editEdge(edge.id, { length_km: v })} />
      <Divider />
      <Typography variant="overline" color="text.secondary" sx={{ lineHeight: 1 }}>Insert a device on this link</Typography>
      <Stack direction="row" spacing={1}>
        <TextField select size="small" value={ins} disabled={ro} onChange={(e) => setIns(e.target.value as SldType)} sx={{ flex: 1 }}>
          {INSERTABLE.map((x) => <MenuItem key={x} value={x}>{TYPE_LABEL[x]}</MenuItem>)}
        </TextField>
        <Button size="small" variant="outlined" disabled={ro} onClick={() => void s.insertOnEdge(edge.id, ins)}>Insert</Button>
      </Stack>
      <Typography variant="caption" color="text.secondary">The new device is wired in series; the change is refused when it would break a grid rule.</Typography>
      <Button size="small" color="error" startIcon={<DeleteIcon />} disabled={ro} onClick={() => s.deleteSelection()}>Delete link</Button>
    </Stack>
  );
}

/** Right-hand properties panel for the selected element / link. */
export function PropertiesPanel() {
  const sel = useSld((s) => s.selection);
  const nodes = useSld((s) => s.nodes);
  const edges = useSld((s) => s.edges);
  const node = useMemo(() => (sel.nodes.length === 1 ? nodes.find((n) => n.id === sel.nodes[0]) : undefined), [sel, nodes]);
  const edge = useMemo(() => (!node && sel.edges.length === 1 ? edges.find((e) => e.id === sel.edges[0]) : undefined), [sel, node, edges]);
  return (
    <Paper variant="outlined" sx={{ p: 1.5, overflowY: 'auto', height: '100%' }} aria-label="Properties">
      <Typography variant="overline" color="text.secondary" sx={{ lineHeight: 1.4 }}>Properties</Typography>
      {node ? <NodeProps key={node.id} node={{ ...(node as unknown as SldNode), data: node.data as SldNode['data'] }} />
        : edge ? <EdgeProps key={edge.id} edge={edge as unknown as SldEdge} />
        : <Typography variant="body2" color="text.secondary" sx={{ mt: 1 }}>{sel.nodes.length > 1 ? `${sel.nodes.length} elements selected — drag to move them together, Delete to remove, ↺/↻ to rotate.` : 'Select an element or a link to edit its properties. Drag components from the palette onto the canvas; drag from a handle to a handle to connect.'}</Typography>}
    </Paper>
  );
}
