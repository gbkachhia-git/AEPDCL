import { Alert, Box, Chip, Stack, Table, TableBody, TableCell, TableHead, TableRow, Typography } from '@mui/material';
import Grid from '@mui/material/Grid2';
import { Background, Controls, ReactFlow, ReactFlowProvider, type Edge, type Node } from '@xyflow/react';
import '@xyflow/react/dist/style.css';
import ArrowDownwardIcon from '@mui/icons-material/ArrowDownward';
import ArrowUpwardIcon from '@mui/icons-material/ArrowUpward';
import { useMemo } from 'react';
import { DataClassBadge } from '@/components/DataClassBadge';
import { EChart } from '@/components/EChart';
import { ClientGrid } from '../../loadflow/components/ClientGrid';
import { Pane } from '../../loadflow/components/ResultTabs';
import { fmt, levelColor } from '../../loadflow/helpers';
import { STATUS_COLORS } from '@/lib/status';
import { useUi } from '@/stores/ui';
import type { PreviewDto } from '../api';
import { layoutGraph } from '../helpers';

function Delta({ a, b, digits = 3, goodWhen = 'down', unit = '' }: { a: number | null | undefined; b: number | null | undefined; digits?: number; goodWhen?: 'up' | 'down'; unit?: string }) {
  if (a === null || a === undefined || b === null || b === undefined) return <span>–</span>;
  const d = b - a;
  const same = Math.abs(d) < 10 ** -(digits + 1);
  const good = goodWhen === 'down' ? d < 0 : d > 0;
  return (
    <Stack direction="row" spacing={0.5} alignItems="baseline" justifyContent="flex-end">
      <span className="mono">{fmt(b, digits)}{unit}</span>
      {!same && <Box component="span" sx={{ color: good ? STATUS_COLORS.normal : STATUS_COLORS.critical, display: 'inline-flex', alignItems: 'center', fontSize: '0.75rem' }}>
        {d > 0 ? <ArrowUpwardIcon sx={{ fontSize: 14 }} /> : <ArrowDownwardIcon sx={{ fontSize: 14 }} />}{fmt(Math.abs(d), digits)}
      </Box>}
    </Stack>
  );
}

function ScenarioGraph({ data }: { data: PreviewDto }) {
  const mode = useUi((s) => s.mode);
  const { nodes, edges } = useMemo(() => {
    const pos = new Map(layoutGraph(data.graph).map((p) => [p.id, p]));
    const nodes: Node[] = data.graph.nodes.map((n) => ({
      id: n.id, position: { x: pos.get(n.id)?.x ?? 0, y: pos.get(n.id)?.y ?? 0 }, draggable: true,
      data: { label: `${n.name.length > 26 ? n.name.slice(0, 25) + '…' : n.name}${n.vm_pu ? `\n${n.vm_pu.toFixed(3)} pu${n.vm_pu_base ? ` (was ${n.vm_pu_base.toFixed(3)})` : ''}` : ''}` },
      style: { fontSize: 11, whiteSpace: 'pre-line', width: 190, padding: 6, borderRadius: 6, border: `2px ${n.proposed ? 'dashed' : 'solid'} ${n.proposed ? '#3b9dff' : levelColor(n.level)}`, background: n.changed ? (mode === 'dark' ? '#1d3557' : '#e3f0ff') : undefined },
    }));
    const edges: Edge[] = data.graph.edges.map((e) => ({
      id: e.id, source: e.from, target: e.to, label: e.kind === 'trafo' ? 'trafo' : '', style: { strokeDasharray: e.proposed ? '6 4' : e.closed ? undefined : '2 5', stroke: e.proposed ? '#3b9dff' : e.closed ? undefined : STATUS_COLORS.deenergised, strokeWidth: 2 },
    }));
    return { nodes, edges };
  }, [data, mode]);
  if (!nodes.length) return <Typography variant="body2" color="text.secondary">The edits do not touch individual buses (e.g. global load scaling), so there is no local graph.</Typography>;
  return (
    <Box sx={{ height: 360, border: 1, borderColor: 'divider', borderRadius: 1 }}>
      <ReactFlowProvider>
        <ReactFlow nodes={nodes} edges={edges} fitView colorMode={mode} nodesConnectable={false} proOptions={{ hideAttribution: true }} minZoom={0.2}>
          <Background gap={20} /><Controls showInteractive={false} />
        </ReactFlow>
      </ReactFlowProvider>
    </Box>
  );
}

export function Results({ data }: { data: PreviewDto }) {
  const b = data.base.summary, s = data.scenario.summary;
  const imp = data.impact;
  const cost = data.cost;
  const rows: { m: string; a: number | null; b: number | null; d: number; g: 'up' | 'down'; unit?: string }[] = [
    { m: 'Minimum voltage [pu]', a: b.min_vm_pu, b: s.min_vm_pu, d: 4, g: 'up' }, { m: 'Maximum voltage [pu]', a: b.max_vm_pu, b: s.max_vm_pu, d: 4, g: 'down' },
    { m: 'Max line loading [%]', a: b.max_line_loading_pct, b: s.max_line_loading_pct, d: 1, g: 'down' }, { m: 'Max transformer loading [%]', a: b.max_trafo_loading_pct, b: s.max_trafo_loading_pct, d: 1, g: 'down' },
    { m: 'Active losses [kW]', a: b.losses_mw * 1000, b: s.losses_mw * 1000, d: 1, g: 'down' }, { m: 'Load served [MW]', a: b.total_load_mw, b: s.total_load_mw, d: 3, g: 'up' },
    { m: 'Violations', a: b.n_violations, b: s.n_violations, d: 0, g: 'down' }, { m: 'Critical violations', a: b.n_critical, b: s.n_critical, d: 0, g: 'down' }, { m: 'Unserved load [MW]', a: b.unserved_load_mw, b: s.unserved_load_mw, d: 3, g: 'down' },
  ];
  const viol = data.comparison?.violations;
  return (
    <Stack spacing={2}>
      {!data.scenario.converged && <Alert severity="error">The scenario did not converge — the edits probably isolate part of the network or overload it beyond a solution. Review the edits.</Alert>}
      {data.warnings.length > 0 && <Alert severity="warning">{data.warnings.slice(0, 4).join(' · ')}</Alert>}
      <Grid container spacing={2}>
        <Grid size={{ xs: 12, lg: 6 }}>
          <Pane title="Baseline vs scenario" sub="baseline = actual network at the snapshot; scenario = with your edits" action={<DataClassBadge dataClass="calculated" compact />}>
            <Table size="small">
              <TableHead><TableRow><TableCell /><TableCell align="right">Baseline</TableCell><TableCell align="right">Scenario</TableCell></TableRow></TableHead>
              <TableBody>{rows.map((r) => <TableRow key={r.m}><TableCell>{r.m}</TableCell><TableCell align="right" className="mono">{fmt(r.a, r.d)}</TableCell><TableCell align="right"><Delta a={r.a} b={r.b} digits={r.d} goodWhen={r.g} /></TableCell></TableRow>)}</TableBody>
            </Table>
          </Pane>
        </Grid>
        <Grid size={{ xs: 12, lg: 6 }}>
          <Pane title="Planning impact" sub="annualised from the load-flow loss change (indicative economics)">
            {imp ? (
              <Table size="small"><TableBody>
                {[['Loss change', `${fmt(imp.loss_delta_mw * 1000, 1)} kW (${fmt(imp.loss_delta_pct, 1)} %)`], ['Annual loss energy change', `${fmt(imp.annual_loss_energy_delta_mwh, 1)} MWh`],
                  ['Annual value of loss change', `₹ ${fmt(imp.annual_loss_value_change_inr, 0)}`], ['Violations resolved / created', `${imp.violations_resolved} / ${imp.violations_created}`],
                  ['Indicative capex', cost ? `₹ ${fmt(cost.capex_inr, 0)}` : '–'], ['Simple payback', cost?.simple_payback_years ? `${fmt(cost.simple_payback_years, 1)} years` : '–']].map(([k, v]) => (
                  <TableRow key={k}><TableCell>{k}</TableCell><TableCell align="right" className="mono">{v}</TableCell></TableRow>
                ))}
              </TableBody></Table>
            ) : <Typography variant="body2" color="text.secondary">Impact is available once both runs converge.</Typography>}
            <Typography variant="caption" color="text.secondary" sx={{ display: 'block', mt: 1 }}>Rates: ₹{imp?.assumptions.energy_price_inr_per_kwh}/kWh, loss load factor {imp?.assumptions.loss_load_factor}; capex uses placeholder unit costs — replace with DISCOM rates before decisions.</Typography>
          </Pane>
        </Grid>
        <Grid size={{ xs: 12, lg: 6 }}>
          <Pane title="Effect on key indicators">
            <EChart height={280} ariaLabel="Baseline vs scenario" option={{
              grid: { left: 54, right: 20, top: 30, bottom: 40 }, legend: { top: 0 }, tooltip: { trigger: 'axis', axisPointer: { type: 'shadow' } },
              xAxis: { type: 'category', data: ['Max trafo %', 'Max line %', 'Losses ×10 kW'] }, yAxis: { type: 'value' },
              series: [
                { name: 'Baseline', type: 'bar', data: [b.max_trafo_loading_pct, b.max_line_loading_pct, b.losses_mw * 1e4], itemStyle: { color: '#8b95a1' } },
                { name: 'Scenario', type: 'bar', data: [s.max_trafo_loading_pct, s.max_line_loading_pct, s.losses_mw * 1e4], itemStyle: { color: '#3b9dff' } },
              ],
            }} />
          </Pane>
        </Grid>
        <Grid size={{ xs: 12, lg: 6 }}>
          <Pane title="Changed region" sub="dashed = proposed (new) elements; dotted grey = open / out of service">
            <ScenarioGraph data={data} />
          </Pane>
        </Grid>
        <Grid size={12}>
          <Pane title={`What changed (${data.diff.length})`} sub="every edit with its before and after values">
            <ClientGrid rows={data.diff.map((d, i) => ({ id: i, ...d }))} getRowId={(x) => x.id} height={Math.min(420, 120 + data.diff.length * 36)} columns={[
              { field: 'op', headerName: 'Operation', width: 160 }, { field: 'kind', headerName: 'Kind', width: 90 }, { field: 'id', headerName: 'Element', width: 200 },
              { field: 'proposed', headerName: 'New', width: 80, type: 'boolean' },
              { field: 'before', headerName: 'Before', flex: 1, minWidth: 200, valueFormatter: (v: unknown) => (v ? JSON.stringify(v) : '–') },
              { field: 'after', headerName: 'After', flex: 1, minWidth: 200, valueFormatter: (v: unknown) => (v ? JSON.stringify(v) : '–') },
            ]} />
          </Pane>
        </Grid>
        {viol && (viol.new.length > 0 || viol.resolved.length > 0) && (
          <Grid size={12}>
            <Pane title="Violations: created and resolved by the scenario">
              <Stack direction="row" spacing={0.75} useFlexGap flexWrap="wrap">
                {viol.new.map((v, i) => <Chip key={`n${i}`} size="small" color="error" label={`+ ${v.element}${v.type ? ` ${v.type}` : ''}`} />)}
                {viol.resolved.map((v, i) => <Chip key={`r${i}`} size="small" color="success" label={`− ${v.element}${v.type ? ` ${v.type}` : ''}`} />)}
              </Stack>
            </Pane>
          </Grid>
        )}
      </Grid>
      <Alert severity="info" variant="outlined">{data.note}</Alert>
    </Stack>
  );
}
