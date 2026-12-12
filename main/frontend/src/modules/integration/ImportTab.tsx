import {
  Alert, Box, Button, Card, CardContent, Chip, FormControlLabel, MenuItem, Stack, Step, StepLabel, Stepper, Switch, Table, TableBody, TableCell, TableContainer,
  TableHead, TableRow, TextField, Typography,
} from '@mui/material';
import UploadFileIcon from '@mui/icons-material/UploadFile';
import DownloadIcon from '@mui/icons-material/Download';
import { useQueryClient } from '@tanstack/react-query';
import { useRef, useState } from 'react';
import { JsonViewer } from '@/components';
import { useApi, useApiQuery } from '@/hooks/useApi';
import { errorMessage } from '@/lib/http';
import { useAuth } from '@/stores/auth';
import { fmtNum, SectionTitle, useToast } from './common';

interface Preview {
  entity: string; columns: string[]; total_rows: number; suggested_mapping: Record<string, string>; mapping: Record<string, unknown>;
  target_fields: string[]; required_fields: string[]; missing_required: string[];
  sample: { line: number; mapped: Record<string, unknown>; errors: string[] }[];
  validation: { checked: number; valid: number; invalid: number; errors: { line: number; errors: string[]; row: Record<string, string> }[] };
}
interface ImportResult { entity: string; file?: string; rows: number; valid: number; quarantined: number; dry_run: boolean; stored_rows?: number; bulk?: Record<string, Record<string, unknown>> }
type Entities = Record<string, { fields: string[]; required: string[] }>;

const STEPS = ['Choose file', 'Map columns & validate', 'Import'];

export default function ImportTab() {
  const api = useApi();
  const qc = useQueryClient();
  const toast = useToast();
  const canManage = useAuth((s) => s.can('integration:manage'));
  const ents = useApiQuery<Entities>('/integration/import/csv/entities');
  const fileRef = useRef<HTMLInputElement>(null);
  const [entity, setEntity] = useState('assets');
  const [file, setFile] = useState<File | null>(null);
  const [preview, setPreview] = useState<Preview | null>(null);
  const [mapping, setMapping] = useState<Record<string, string>>({});
  const [dryRun, setDryRun] = useState(false);
  const [result, setResult] = useState<ImportResult | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const step = result ? 2 : preview ? 1 : 0;

  const form = (m: Record<string, string>, extra?: Record<string, string>) => {
    const fd = new FormData();
    fd.append('file', file as File);
    fd.append('entity', entity);
    if (Object.keys(m).length) fd.append('mapping', JSON.stringify(m));
    Object.entries(extra ?? {}).forEach(([k, v]) => fd.append(k, v));
    return fd;
  };
  const doPreview = async (m?: Record<string, string>) => {
    if (!file) return;
    setBusy(true);
    setErr(null);
    try {
      const p = await api.post<Preview>('/integration/import/csv/preview', form(m ?? {}));
      setPreview(p);
      setMapping((m ?? p.suggested_mapping) as Record<string, string>);
    } catch (e) {
      setErr(errorMessage(e));
    } finally {
      setBusy(false);
    }
  };
  const doImport = async () => {
    setBusy(true);
    setErr(null);
    try {
      const r = await api.post<ImportResult>('/integration/import/csv', form(mapping, { dry_run: String(dryRun) }));
      setResult(r);
      toast(r.dry_run ? `Dry run: ${r.valid} valid, ${r.quarantined} would be quarantined` : `Imported ${r.valid} rows, ${r.quarantined} quarantined`, r.quarantined ? 'warning' : 'success');
      qc.invalidateQueries({ queryKey: ['/integration/dead-letters'] });
      qc.invalidateQueries({ queryKey: ['/integration/overview'] });
    } catch (e) {
      setErr(errorMessage(e));
    } finally {
      setBusy(false);
    }
  };
  const reset = () => { setFile(null); setPreview(null); setResult(null); setMapping({}); setErr(null); if (fileRef.current) fileRef.current.value = ''; };
  const downloadTemplate = async () => {
    const txt = await api.client.get<string>(`/integration/import/csv/template/${entity}`, { responseType: 'text' }).then((r) => r.data);
    const a = document.createElement('a');
    a.href = URL.createObjectURL(new Blob([txt], { type: 'text/csv' }));
    a.download = `${entity}_template.csv`;
    a.click();
    URL.revokeObjectURL(a.href);
  };

  if (!canManage) return <Alert severity="info">CSV import requires the “integration:manage” permission.</Alert>;
  const fields = ents.data?.[entity]?.fields ?? [];
  const required = new Set(ents.data?.[entity]?.required ?? []);

  return (
    <Stack spacing={2}>
      <Stepper activeStep={step} alternativeLabel>{STEPS.map((s) => <Step key={s}><StepLabel>{s}</StepLabel></Step>)}</Stepper>
      {err ? <Alert severity="error" onClose={() => setErr(null)}>{err}</Alert> : null}

      <Card variant="outlined">
        <CardContent>
          <SectionTitle hint="Assets, consumers, connections or telemetry. Columns are matched automatically; you can adjust the mapping before importing. Bad rows are quarantined with their line number — good rows are still imported.">1 · Choose entity and file</SectionTitle>
          <Stack direction={{ xs: 'column', sm: 'row' }} spacing={1.5} alignItems={{ sm: 'center' }}>
            <TextField select size="small" label="Import as" value={entity} onChange={(e) => { setEntity(e.target.value); reset(); }} sx={{ minWidth: 190 }}>
              {Object.keys(ents.data ?? { assets: 1 }).map((k) => <MenuItem key={k} value={k}>{k}</MenuItem>)}
            </TextField>
            <Button component="label" variant="outlined" startIcon={<UploadFileIcon />}>
              {file ? file.name : 'Select CSV file'}
              <input ref={fileRef} hidden type="file" accept=".csv,text/csv,text/plain" onChange={(e) => { setFile(e.target.files?.[0] ?? null); setPreview(null); setResult(null); }} />
            </Button>
            <Button variant="contained" disabled={!file || busy} onClick={() => doPreview()}>Preview &amp; validate</Button>
            <Button size="small" startIcon={<DownloadIcon />} onClick={downloadTemplate}>Download template</Button>
            {file ? <Button size="small" color="inherit" onClick={reset}>Clear</Button> : null}
          </Stack>
        </CardContent>
      </Card>

      {preview && !result ? (
        <Card variant="outlined">
          <CardContent>
            <SectionTitle hint={`${fmtNum(preview.total_rows)} data rows detected · validation checked the first ${fmtNum(preview.validation.checked)}`}>2 · Map columns &amp; review validation</SectionTitle>
            <Box sx={{ display: 'grid', gap: 1.5, gridTemplateColumns: { xs: '1fr', sm: 'repeat(2, 1fr)', lg: 'repeat(3, 1fr)' }, mb: 2 }}>
              {fields.map((f) => (
                <TextField key={f} select size="small" label={`${f}${required.has(f) ? ' *' : ''}`} value={mapping[f] ?? ''} error={required.has(f) && !mapping[f]}
                  onChange={(e) => setMapping((m) => { const n = { ...m }; if (e.target.value) n[f] = e.target.value; else delete n[f]; return n; })}>
                  <MenuItem value=""><em>— not mapped —</em></MenuItem>
                  {preview.columns.map((c) => <MenuItem key={c} value={c}>{c}</MenuItem>)}
                </TextField>
              ))}
            </Box>
            <Stack direction="row" spacing={1} sx={{ mb: 2 }}>
              <Button size="small" variant="outlined" disabled={busy} onClick={() => doPreview(mapping)}>Re-validate with this mapping</Button>
              <Chip size="small" color="success" label={`${fmtNum(preview.validation.valid)} valid`} />
              <Chip size="small" color={preview.validation.invalid ? 'error' : 'default'} label={`${fmtNum(preview.validation.invalid)} invalid`} />
              {preview.missing_required.length ? <Chip size="small" color="error" label={`missing required: ${preview.missing_required.join(', ')}`} /> : null}
            </Stack>
            <Typography variant="subtitle2" gutterBottom>Sample of mapped rows</Typography>
            <TableContainer sx={{ maxHeight: 260, mb: 2 }}>
              <Table size="small" stickyHeader aria-label="Mapped sample rows">
                <TableHead><TableRow><TableCell>Line</TableCell>{Object.keys(mapping).slice(0, 8).map((k) => <TableCell key={k}>{k}</TableCell>)}<TableCell>Validation</TableCell></TableRow></TableHead>
                <TableBody>
                  {preview.sample.map((r) => (
                    <TableRow key={r.line} sx={{ backgroundColor: r.errors.length ? 'action.hover' : undefined }}>
                      <TableCell>{r.line}</TableCell>
                      {Object.keys(mapping).slice(0, 8).map((k) => <TableCell key={k}>{String(r.mapped[k] ?? '')}</TableCell>)}
                      <TableCell>{r.errors.length ? <Typography variant="caption" color="error">{r.errors.join('; ')}</Typography> : <Chip size="small" color="success" label="ok" />}</TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </TableContainer>
            {preview.validation.errors.length ? (
              <>
                <Typography variant="subtitle2" gutterBottom>Rows that will be quarantined (first {preview.validation.errors.length})</Typography>
                <Stack spacing={0.5} sx={{ mb: 2 }}>
                  {preview.validation.errors.map((e) => <Alert key={e.line} severity="warning" icon={false} sx={{ py: 0 }}><strong>Line {e.line}:</strong> {e.errors.join('; ')}</Alert>)}
                </Stack>
              </>
            ) : null}
            <Stack direction="row" spacing={2} alignItems="center">
              <FormControlLabel control={<Switch checked={dryRun} onChange={(e) => setDryRun(e.target.checked)} />} label="Dry run (validate everything, write nothing)" />
              <Button variant="contained" disabled={busy || !!preview.missing_required.length || required.size > Object.keys(mapping).filter((k) => required.has(k)).length} onClick={doImport}>{dryRun ? 'Run validation' : 'Import now'}</Button>
            </Stack>
          </CardContent>
        </Card>
      ) : null}

      {result ? (
        <Card variant="outlined">
          <CardContent>
            <SectionTitle>3 · Result {result.dry_run ? '(dry run — nothing written)' : ''}</SectionTitle>
            <Stack direction="row" spacing={1} sx={{ mb: 1.5 }}>
              <Chip label={`${fmtNum(result.rows)} rows`} />
              <Chip color="success" label={`${fmtNum(result.valid)} valid`} />
              <Chip color={result.quarantined ? 'warning' : 'default'} label={`${fmtNum(result.quarantined)} quarantined`} />
              {result.stored_rows !== undefined ? <Chip label={`${fmtNum(result.stored_rows)} telemetry rows stored`} /> : null}
            </Stack>
            {result.quarantined && !result.dry_run ? <Alert severity="info" sx={{ mb: 1.5 }}>Quarantined rows are listed under “Dead letters” (entity <code>csv:{result.entity}</code>) with their line numbers.</Alert> : null}
            {result.bulk ? <JsonViewer data={result.bulk} defaultExpandDepth={2} maxHeight={220} /> : null}
            <Button sx={{ mt: 1.5 }} variant="outlined" onClick={reset}>Import another file</Button>
          </CardContent>
        </Card>
      ) : null}
    </Stack>
  );
}
