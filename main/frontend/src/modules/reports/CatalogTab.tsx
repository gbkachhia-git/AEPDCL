import { Alert, Box, Button, Card, CardActionArea, CardContent, Checkbox, Chip, CircularProgress, Divider, FormControlLabel, MenuItem, Stack, TextField, Tooltip, Typography } from '@mui/material';
import DescriptionIcon from '@mui/icons-material/Description';
import PictureAsPdfIcon from '@mui/icons-material/PictureAsPdf';
import SaveIcon from '@mui/icons-material/Save';
import ScheduleSendIcon from '@mui/icons-material/ScheduleSend';
import TableChartIcon from '@mui/icons-material/TableChart';
import VisibilityIcon from '@mui/icons-material/Visibility';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useEffect, useMemo, useState } from 'react';
import { EmptyState, ErrorState, LoadingState } from '@/components';
import { useApi, useApiQuery } from '@/hooks/useApi';
import { errorMessage } from '@/lib/http';
import { useAuth } from '@/stores/auth';
import { rangeLabel, useTimeRange } from '@/stores/timeRange';
import { useGenerate } from './api';
import { buildParams, defaultOptions, groupByDomain, paramsProblem, SCOPE_LABELS } from './helpers';
import { PreviewView } from './PreviewView';
import { ScopePicker } from './ScopePicker';
import type { CatalogItem, OptionSpec, Preview, ReportFormat, ReportParams } from './types';

export interface Preset {
  nonce: number;
  report_id: string;
  params: ReportParams;
  format?: ReportFormat;
}

function OptionField({ spec, value, onChange }: { spec: OptionSpec; value: unknown; onChange: (v: unknown) => void }) {
  if (spec.type === 'boolean')
    return <FormControlLabel control={<Checkbox size="small" checked={value === true || value === 'true'} onChange={(e) => onChange(e.target.checked)} />} label={spec.label} />;
  if (spec.type === 'select')
    return (
      <TextField select size="small" label={spec.label} value={(value as string) ?? ''} onChange={(e) => onChange(e.target.value)} sx={{ minWidth: 180 }}>
        {(spec.options ?? []).map((o) => <MenuItem key={o} value={o}>{o}</MenuItem>)}
      </TextField>
    );
  if (spec.type === 'number')
    return (
      <TextField size="small" type="number" label={spec.label} value={(value as number | string) ?? ''} onChange={(e) => onChange(e.target.value === '' ? '' : Number(e.target.value))}
        slotProps={{ htmlInput: { min: spec.min, max: spec.max } }} sx={{ width: 190 }} />
    );
  return <TextField size="small" label={spec.label} value={(value as string) ?? ''} onChange={(e) => onChange(e.target.value)} sx={{ minWidth: 220 }} />;
}

export function CatalogTab({ preset, onSchedule }: { preset: Preset | null; onSchedule: (reportId: string, params: ReportParams, format: ReportFormat) => void }) {
  const api = useApi();
  const qc = useQueryClient();
  const can = useAuth((s) => s.can);
  const tr = useTimeRange();
  const cat = useApiQuery<{ items: CatalogItem[]; disclaimer: string }>('/reports/catalog');
  const [selected, setSelected] = useState<string | null>(null);
  const [scopeType, setScopeType] = useState('network');
  const [scopeId, setScopeId] = useState<string | null>(null);
  const [options, setOptions] = useState<Record<string, unknown>>({});
  const [format, setFormat] = useState<ReportFormat>('pdf');
  const [saveName, setSaveName] = useState('');
  const [saveOpen, setSaveOpen] = useState(false);
  const [presetRange, setPresetRange] = useState<ReportParams | null>(null);
  const gen = useGenerate();

  const items = cat.data?.items ?? [];
  const groups = useMemo(() => groupByDomain(items), [items]);
  const current = items.find((i) => i.id === selected) ?? null;

  useEffect(() => {
    if (!selected && items.length) setSelected(items[0].id);
  }, [items, selected]);

  const choose = (item: CatalogItem) => {
    setSelected(item.id);
    setScopeType(item.scope_types.includes(scopeType) ? scopeType : 'network');
    setScopeId(null);
    setOptions(defaultOptions(item.options));
    setPresetRange(null);
    gen.reset();
  };

  // a saved configuration was opened from the Saved tab
  useEffect(() => {
    if (!preset || !items.length) return;
    const item = items.find((i) => i.id === preset.report_id);
    if (!item) return;
    setSelected(item.id);
    setScopeType(preset.params.scope_type || 'network');
    setScopeId(preset.params.scope_id ?? null);
    setOptions({ ...defaultOptions(item.options), ...(preset.params.options ?? {}) });
    setPresetRange(preset.params);
    if (preset.format) setFormat(preset.format);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [preset?.nonce, items.length]);

  // the window comes from the shell's global time-range picker unless a saved configuration pinned its own
  const params = useMemo(() => {
    const live = buildParams(tr, scopeType, scopeId, options);
    return presetRange ? { ...live, range: presetRange.range, from: presetRange.from, to: presetRange.to } : live;
  }, [tr, scopeType, scopeId, options, presetRange]);
  const problem = current ? paramsProblem(params, current.scope_types) : null;
  const canGenerate = can('reports:generate');

  const preview = useMutation<Preview, Error>({ mutationFn: () => api.post<Preview>('/reports/preview', { report_id: current!.id, params }) });
  const save = useMutation({
    mutationFn: () => api.post('/reports/saved', { name: saveName.trim(), report_id: current!.id, params, format, shared: false }),
    onSuccess: () => {
      setSaveOpen(false);
      setSaveName('');
      qc.invalidateQueries({ queryKey: ['/reports/saved'] });
    },
  });
  // switching report / parameters invalidates the shown preview
  useEffect(() => preview.reset(), [selected]); // eslint-disable-line react-hooks/exhaustive-deps

  if (cat.isLoading) return <LoadingState message="Loading report catalog…" />;
  if (cat.error) return <ErrorState error={cat.error} onRetry={() => cat.refetch()} />;
  if (!items.length) return <EmptyState title="No reports available" />;

  const run = (f: ReportFormat) => {
    setFormat(f);
    gen.generate(current!.id, params, f, current!.heavy);
  };

  return (
    <Box sx={{ display: 'grid', gap: 2, gridTemplateColumns: { xs: '1fr', md: '320px minmax(0, 1fr)' }, alignItems: 'start' }}>
      <Stack spacing={2} aria-label="Report catalog">
        {groups.map((g) => (
          <Box key={g.domain}>
            <Typography variant="overline" color="text.secondary">{g.domain}</Typography>
            <Stack spacing={1}>
              {g.items.map((i) => (
                <Card key={i.id} variant="outlined" sx={{ borderColor: i.id === selected ? 'primary.main' : undefined, borderWidth: i.id === selected ? 2 : 1 }}>
                  <CardActionArea onClick={() => choose(i)} aria-pressed={i.id === selected} data-testid={`report-card-${i.id}`}>
                    <CardContent sx={{ py: 1.25 }}>
                      <Stack direction="row" spacing={1} alignItems="center">
                        <DescriptionIcon fontSize="small" color={i.id === selected ? 'primary' : 'disabled'} />
                        <Typography variant="subtitle2">{i.title}</Typography>
                      </Stack>
                      <Typography variant="caption" color="text.secondary" sx={{ display: '-webkit-box', WebkitLineClamp: 3, WebkitBoxOrient: 'vertical', overflow: 'hidden' }}>{i.description}</Typography>
                    </CardContent>
                  </CardActionArea>
                </Card>
              ))}
            </Stack>
          </Box>
        ))}
      </Stack>

      <Stack spacing={2} sx={{ minWidth: 0 }}>
        {current && (
          <Card variant="outlined">
            <CardContent>
              <Stack spacing={1.5}>
                <Box>
                  <Typography variant="h6">{current.title}</Typography>
                  <Typography variant="body2" color="text.secondary">{current.description}</Typography>
                  <Stack direction="row" spacing={0.5} sx={{ mt: 0.75 }} flexWrap="wrap" useFlexGap>
                    {current.data_sources.map((d) => <Chip key={d} size="small" variant="outlined" label={d} />)}
                    {current.heavy && <Tooltip title="Runs as a background job on the server and downloads when finished."><Chip size="small" color="warning" variant="outlined" label="long-running · async" /></Tooltip>}
                  </Stack>
                </Box>
                <Divider />
                <Stack direction="row" spacing={1.5} flexWrap="wrap" useFlexGap alignItems="center">
                  <Chip color="primary" variant="outlined" label={`Window: ${presetRange?.range === 'custom' ? 'saved custom range' : presetRange ? `last ${presetRange.range}` : rangeLabel(tr)}`} title="Change it with the time-range picker in the top bar" />
                  <TextField select size="small" label="Scope" value={scopeType} onChange={(e) => { setScopeType(e.target.value); setScopeId(null); }} sx={{ minWidth: 170 }}>
                    {current.scope_types.map((s) => <MenuItem key={s} value={s}>{SCOPE_LABELS[s] ?? s}</MenuItem>)}
                  </TextField>
                  {scopeType !== 'network' && <ScopePicker scopeType={scopeType} value={scopeId} onChange={setScopeId} />}
                  {current.options.map((o) => <OptionField key={o.key} spec={o} value={options[o.key]} onChange={(v) => setOptions((p) => ({ ...p, [o.key]: v }))} />)}
                </Stack>
                {problem && <Alert severity="warning" variant="outlined">{problem}</Alert>}
                <Stack direction="row" spacing={1} flexWrap="wrap" useFlexGap alignItems="center">
                  <Button variant="outlined" startIcon={preview.isPending ? <CircularProgress size={16} /> : <VisibilityIcon />} disabled={!!problem || preview.isPending} onClick={() => preview.mutate()} data-testid="btn-preview">Preview</Button>
                  <Button variant="contained" startIcon={<PictureAsPdfIcon />} disabled={!!problem || !canGenerate || gen.state.phase === 'working'} onClick={() => run('pdf')} data-testid="btn-pdf">PDF</Button>
                  <Button variant="contained" color="success" startIcon={<TableChartIcon />} disabled={!!problem || !canGenerate || gen.state.phase === 'working'} onClick={() => run('xlsx')} data-testid="btn-xlsx">Excel</Button>
                  <Button variant="contained" color="inherit" startIcon={<DescriptionIcon />} disabled={!!problem || !canGenerate || gen.state.phase === 'working'} onClick={() => run('csv')} data-testid="btn-csv">CSV</Button>
                  <Box sx={{ flex: 1 }} />
                  <Button size="small" startIcon={<SaveIcon />} disabled={!!problem || !canGenerate} onClick={() => setSaveOpen((v) => !v)}>Save configuration</Button>
                  <Button size="small" startIcon={<ScheduleSendIcon />} disabled={!!problem || !canGenerate} onClick={() => onSchedule(current.id, params, format)}>Schedule…</Button>
                </Stack>
                {!canGenerate && <Typography variant="caption" color="text.secondary">Your role can preview reports but not generate downloads.</Typography>}
                {saveOpen && (
                  <Stack direction="row" spacing={1} alignItems="center">
                    <TextField size="small" label="Name" value={saveName} onChange={(e) => setSaveName(e.target.value)} sx={{ minWidth: 280 }} autoFocus />
                    <Button variant="contained" size="small" disabled={!saveName.trim() || save.isPending} onClick={() => save.mutate()}>Save</Button>
                    {save.error && <Typography variant="caption" color="error">{errorMessage(save.error)}</Typography>}
                  </Stack>
                )}
                {gen.state.phase === 'working' && <Alert severity="info" icon={<CircularProgress size={18} />}>{gen.state.message}</Alert>}
                {gen.state.phase === 'done' && <Alert severity="success" onClose={gen.reset}>{gen.state.message}{gen.state.checksum ? ` · ${gen.state.checksum.slice(0, 19)}…` : ''} — see “Run history” to download it again.</Alert>}
                {gen.state.phase === 'error' && <Alert severity="error" onClose={gen.reset}>{gen.state.message}</Alert>}
              </Stack>
            </CardContent>
          </Card>
        )}
        {preview.isPending && <LoadingState message="Computing the report from the database…" />}
        {preview.error && <ErrorState error={preview.error} title="Could not build the preview" />}
        {preview.data && <PreviewView data={preview.data} />}
        {!preview.data && !preview.isPending && !preview.error && (
          <EmptyState title="Preview the report to see its figures" description="Pick the scope and options, then press Preview. Downloads contain exactly these tables and charts." />
        )}
      </Stack>
    </Box>
  );
}
