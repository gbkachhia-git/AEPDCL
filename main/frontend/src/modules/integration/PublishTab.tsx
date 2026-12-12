import {
  Alert, Box, Button, Card, CardContent, Chip, CircularProgress, FormControl, FormControlLabel, InputLabel, MenuItem, OutlinedInput, Radio, RadioGroup, Select, Stack, Table,
  TableBody, TableCell, TableContainer, TableHead, TableRow, TextField, Typography,
} from '@mui/material';
import SendIcon from '@mui/icons-material/Send';
import { useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import { StatusChip } from '@/components';
import { useApi, useApiQuery } from '@/hooks/useApi';
import { errorMessage } from '@/lib/http';
import { useAuth } from '@/stores/auth';
import { SectionTitle, useToast } from './common';

interface Result { message_id: string; log_id: number | null; target_system: string; protocol: string; status: string; verified: boolean; attempts: number; latency_ms: number | null; receipt_id: string | null; error: string | null }
interface Routes { kinds: string[]; severities: string[]; target_systems: string[] }

export default function PublishTab({ onOpenMessage }: { onOpenMessage: (id: number) => void }) {
  const api = useApi();
  const qc = useQueryClient();
  const toast = useToast();
  const canPublish = useAuth((s) => s.can('integration:publish'));
  const routes = useApiQuery<Routes>('/integration/routes');
  const [kind, setKind] = useState('overload_prediction');
  const [severity, setSeverity] = useState('high');
  const [assetId, setAssetId] = useState('DT-0001');
  const [title, setTitle] = useState('Transformer DT-0001 predicted to exceed 100 % loading');
  const [summary, setSummary] = useState('Forecast shows loading above rating within 45 minutes. Recommended: shift load via tie switch after operator approval.');
  const [targets, setTargets] = useState<string[]>(['SCADA', 'OMS']);
  const [routeMode, setRouteMode] = useState<'explicit' | 'routes'>('explicit');
  const [protocol, setProtocol] = useState('rest');
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [results, setResults] = useState<Result[] | null>(null);

  if (!canPublish) return <Alert severity="info">Publishing to external systems requires the “integration:publish” permission (administrators).</Alert>;

  const send = async () => {
    setBusy(true);
    setErr(null);
    setResults(null);
    try {
      const r = await api.post<{ results: Result[]; all_acked: boolean }>('/integration/outbound/publish', {
        kind, severity, asset_id: assetId || null, asset_type: assetId.startsWith('DT-') ? 'distribution_transformer' : assetId.startsWith('FDR-') ? 'feeder' : null,
        title, summary, targets: routeMode === 'explicit' ? targets : null, protocol: routeMode === 'explicit' ? protocol : null,
        recommendation: { actions: [{ type: 'operator_review', detail: 'Test insight published from the Integration Hub UI' }] },
        evidence: { source: 'integration-hub-ui', note: 'manual test publication' },
      });
      setResults(r.results);
      toast(r.all_acked ? `Delivered and verified by ${r.results.length} receiver(s)` : 'Some deliveries were NOT acknowledged — see results', r.all_acked ? 'success' : 'error');
      qc.invalidateQueries({ queryKey: ['/integration/messages'] });
      qc.invalidateQueries({ queryKey: ['/integration/overview'] });
    } catch (e) {
      setErr(errorMessage(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Stack spacing={2}>
      <Alert severity="info">
        This publishes a real insight message to the external systems' inbound endpoints (the Simulator Portal's receivers). Success is only reported when the receiver acknowledges
        the message, confirms it stored it, and returns a checksum identical to the one we computed. Check the receiver in the Simulator Portal → Integration → Received insights.
      </Alert>
      <Card variant="outlined">
        <CardContent>
          <SectionTitle>Compose an insight</SectionTitle>
          {err ? <Alert severity="error" sx={{ mb: 1 }}>{err}</Alert> : null}
          <Box sx={{ display: 'grid', gap: 1.5, gridTemplateColumns: { xs: '1fr', md: 'repeat(3, 1fr)' } }}>
            <TextField select size="small" label="Insight kind" value={kind} onChange={(e) => setKind(e.target.value)}>
              {(routes.data?.kinds ?? ['alert']).map((k) => <MenuItem key={k} value={k}>{k}</MenuItem>)}
            </TextField>
            <TextField select size="small" label="Severity" value={severity} onChange={(e) => setSeverity(e.target.value)}>
              {(routes.data?.severities ?? ['medium']).map((k) => <MenuItem key={k} value={k}>{k}</MenuItem>)}
            </TextField>
            <TextField size="small" label="Asset id" value={assetId} onChange={(e) => setAssetId(e.target.value)} />
            <TextField size="small" label="Title" value={title} onChange={(e) => setTitle(e.target.value)} sx={{ gridColumn: { md: '1 / -1' } }} />
            <TextField size="small" label="Summary" multiline minRows={2} value={summary} onChange={(e) => setSummary(e.target.value)} sx={{ gridColumn: { md: '1 / -1' } }} />
          </Box>
          <RadioGroup row value={routeMode} onChange={(e) => setRouteMode(e.target.value as 'explicit' | 'routes')} sx={{ mt: 1 }}>
            <FormControlLabel value="explicit" control={<Radio size="small" />} label="Choose target systems" />
            <FormControlLabel value="routes" control={<Radio size="small" />} label="Use configured routes for this kind/severity" />
          </RadioGroup>
          {routeMode === 'explicit' ? (
            <Stack direction="row" spacing={1.5} sx={{ mt: 1 }}>
              <FormControl size="small" sx={{ minWidth: 260 }}>
                <InputLabel id="targets-l">Target systems</InputLabel>
                <Select labelId="targets-l" multiple value={targets} onChange={(e) => setTargets(typeof e.target.value === 'string' ? e.target.value.split(',') : e.target.value)} input={<OutlinedInput label="Target systems" />}
                  renderValue={(v) => <Stack direction="row" spacing={0.5} flexWrap="wrap">{v.map((x) => <Chip key={x} size="small" label={x} />)}</Stack>}>
                  {(routes.data?.target_systems ?? ['SCADA']).map((t) => <MenuItem key={t} value={t}>{t}</MenuItem>)}
                </Select>
              </FormControl>
              <TextField select size="small" label="Protocol" value={protocol} onChange={(e) => setProtocol(e.target.value)} sx={{ minWidth: 120 }}>
                <MenuItem value="rest">REST</MenuItem><MenuItem value="mqtt">MQTT</MenuItem>
              </TextField>
            </Stack>
          ) : null}
          <Button sx={{ mt: 2 }} variant="contained" startIcon={busy ? <CircularProgress size={16} color="inherit" /> : <SendIcon />} disabled={busy || title.length < 3 || (routeMode === 'explicit' && !targets.length)} onClick={send}>
            Publish to external systems
          </Button>
        </CardContent>
      </Card>

      {results ? (
        <Card variant="outlined">
          <CardContent>
            <SectionTitle>Delivery results</SectionTitle>
            <TableContainer>
              <Table size="small" aria-label="Delivery results">
                <TableHead><TableRow><TableCell>Target</TableCell><TableCell>Protocol</TableCell><TableCell>Outcome</TableCell><TableCell>Receipt id</TableCell><TableCell align="right">Attempts</TableCell><TableCell align="right">Latency</TableCell><TableCell>Detail</TableCell></TableRow></TableHead>
                <TableBody>
                  {results.map((r) => (
                    <TableRow key={`${r.message_id}-${r.target_system}-${r.protocol}`} hover>
                      <TableCell>{r.target_system}</TableCell><TableCell>{r.protocol.toUpperCase()}</TableCell>
                      <TableCell><StatusChip level={r.status === 'acked' ? 'normal' : 'critical'} label={r.status === 'acked' ? (r.verified ? 'ACKED · VERIFIED' : 'ACKED') : 'FAILED'} /></TableCell>
                      <TableCell>{r.receipt_id ?? '—'}</TableCell><TableCell align="right">{r.attempts}</TableCell><TableCell align="right">{r.latency_ms ? `${r.latency_ms.toFixed(1)} ms` : '—'}</TableCell>
                      <TableCell>
                        {r.error ? <Typography variant="caption" color="error">{r.error}</Typography> : null}
                        {r.log_id ? <Button size="small" onClick={() => onOpenMessage(r.log_id as number)}>View transaction</Button> : null}
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </TableContainer>
          </CardContent>
        </Card>
      ) : null}
    </Stack>
  );
}
