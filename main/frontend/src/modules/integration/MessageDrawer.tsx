import {
  Alert, Box, Button, Chip, CircularProgress, Divider, Drawer, IconButton, Stack, Table, TableBody, TableCell, TableHead, TableRow, Typography,
} from '@mui/material';
import CloseIcon from '@mui/icons-material/Close';
import CheckCircleIcon from '@mui/icons-material/CheckCircle';
import GppBadIcon from '@mui/icons-material/GppBad';
import ReplayIcon from '@mui/icons-material/Replay';
import { useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import { StatusChip, JsonViewer, LoadingState, ErrorState, AssetLink } from '@/components';
import { useApi, useApiQuery } from '@/hooks/useApi';
import { errorMessage } from '@/lib/http';
import { useAuth } from '@/stores/auth';
import { fmtTime, useToast } from './common';
import { messageLevel, type Message } from './types';

function Kv({ k, v }: { k: string; v: React.ReactNode }) {
  return (
    <Box sx={{ display: 'grid', gridTemplateColumns: '150px 1fr', gap: 1, py: 0.4 }}>
      <Typography variant="body2" color="text.secondary">{k}</Typography>
      <Typography variant="body2" sx={{ wordBreak: 'break-all' }}>{v ?? '—'}</Typography>
    </Box>
  );
}

export function MessageDrawer({ id, onClose }: { id: number; onClose: () => void }) {
  const api = useApi();
  const qc = useQueryClient();
  const toast = useToast();
  const canPublish = useAuth((s) => s.can('integration:publish'));
  const q = useApiQuery<Message>(`/integration/messages/${id}`);
  const [busy, setBusy] = useState(false);
  const m = q.data;

  const retry = async () => {
    setBusy(true);
    try {
      const r = await api.post<{ status: string; error?: string }>(`/integration/messages/${id}/retry`);
      toast(r.status === 'acked' ? 'Re-sent and acknowledged by the receiver' : `Retry failed: ${r.error ?? r.status}`, r.status === 'acked' ? 'success' : 'error');
    } catch (e) {
      toast(errorMessage(e), 'error');
    } finally {
      setBusy(false);
      qc.invalidateQueries({ queryKey: ['/integration/messages'] });
      qc.invalidateQueries({ queryKey: [`/integration/messages/${id}`] }); // refresh this open drawer too (it was showing the stale FAILED state)
      qc.invalidateQueries({ queryKey: ['/integration/overview'] });
    }
  };

  return (
    <Drawer anchor="right" open onClose={onClose} PaperProps={{ sx: { width: { xs: '100%', sm: 680 }, p: 2 } }}>
      <Stack direction="row" justifyContent="space-between" alignItems="center">
        <Typography variant="h6">Message #{id}</Typography>
        <IconButton aria-label="Close" onClick={onClose}><CloseIcon /></IconButton>
      </Stack>
      {q.isLoading ? <LoadingState /> : q.isError || !m ? <ErrorState error={q.error} onRetry={() => q.refetch()} /> : (
        <Box sx={{ overflowY: 'auto', pb: 4 }}>
          <Stack direction="row" spacing={1} alignItems="center" sx={{ my: 1 }} flexWrap="wrap" useFlexGap>
            <StatusChip level={messageLevel(m.status)} label={m.status.toUpperCase()} />
            <Chip size="small" label={m.direction === 'outbound' ? 'Outbound → external system' : 'Inbound ← external system'} />
            {m.direction === 'outbound' ? (
              m.verified ? <Chip size="small" color="success" icon={<CheckCircleIcon />} label="Receipt verified (stored + checksum match)" />
                : <Chip size="small" color="error" icon={<GppBadIcon />} label="NOT verified" />
            ) : null}
            {canPublish && m.direction === 'outbound' && m.status !== 'acked' ? (
              <Button size="small" variant="contained" startIcon={busy ? <CircularProgress size={14} /> : <ReplayIcon />} disabled={busy} onClick={retry}>Retry delivery</Button>
            ) : null}
          </Stack>
          {m.error ? <Alert severity="error" sx={{ mb: 1 }}>{m.error}</Alert> : null}
          <Kv k="Time" v={fmtTime(m.created_at)} />
          <Kv k="Target / source" v={m.system} />
          <Kv k="Protocol / endpoint" v={`${m.protocol.toUpperCase()} · ${m.endpoint ?? '—'}`} />
          <Kv k="Kind · severity" v={`${m.kind ?? '—'} · ${m.severity ?? '—'}`} />
          <Kv k="Asset" v={m.asset_id ? <AssetLink asset={{ asset_id: m.asset_id, asset_type: 'asset', name: m.asset_id }} /> : '—'} />
          <Kv k="Message id" v={m.message_id} />
          <Kv k="Correlation id" v={m.correlation_id} />
          <Kv k="Receipt id" v={m.receipt_id} />
          <Kv k="HTTP · latency · attempts" v={`${m.http_status ?? '—'} · ${m.latency_ms ? `${m.latency_ms.toFixed(1)} ms` : '—'} · ${m.attempts}`} />
          <Kv k="By" v={m.created_by} />
          {m.direction === 'outbound' ? (
            <>
              <Divider sx={{ my: 1.5 }} />
              <Typography variant="subtitle2">Integrity check</Typography>
              <Kv k="Checksum we sent" v={<code>{m.request_checksum ?? '—'}</code>} />
              <Kv k="Checksum receiver stored" v={<code>{m.ack_checksum ?? '—'}</code>} />
              <Kv k="Match" v={m.checksum_match ? <Chip size="small" color="success" label="identical — the receiver stored exactly what was sent" /> : <Chip size="small" color="error" label="no match / no receipt" />} />
              <Divider sx={{ my: 1.5 }} />
              <Typography variant="subtitle2" gutterBottom>Delivery attempts</Typography>
              <Table size="small" aria-label="Delivery attempts">
                <TableHead><TableRow><TableCell>#</TableCell><TableCell>Time</TableCell><TableCell>Result</TableCell><TableCell>HTTP</TableCell><TableCell>Latency</TableCell><TableCell>Error</TableCell></TableRow></TableHead>
                <TableBody>
                  {(m.attempt_log ?? []).map((a) => (
                    <TableRow key={a.n}><TableCell>{a.n}</TableCell><TableCell>{fmtTime(a.at)}</TableCell><TableCell><StatusChip level={messageLevel(a.status)} label={a.status} /></TableCell>
                      <TableCell>{a.http ?? '—'}</TableCell><TableCell>{a.latency_ms ? `${a.latency_ms} ms` : '—'}</TableCell><TableCell>{a.error ?? ''}</TableCell></TableRow>
                  ))}
                  {!(m.attempt_log ?? []).length ? <TableRow><TableCell colSpan={6}>No attempts recorded.</TableCell></TableRow> : null}
                </TableBody>
              </Table>
            </>
          ) : null}
          <Divider sx={{ my: 1.5 }} />
          <Typography variant="subtitle2" gutterBottom>{m.direction === 'outbound' ? 'Request body (sent)' : 'Request (received)'}</Typography>
          <JsonViewer data={m.request_body} defaultExpandDepth={2} maxHeight={320} />
          <Typography variant="subtitle2" gutterBottom sx={{ mt: 2 }}>{m.direction === 'outbound' ? 'Receiver response / acknowledgement' : 'Response'}</Typography>
          <JsonViewer data={m.response_body} defaultExpandDepth={2} maxHeight={320} />
        </Box>
      )}
    </Drawer>
  );
}
