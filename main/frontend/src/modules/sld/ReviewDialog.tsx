import { Alert, AlertTitle, Box, Button, Chip, Dialog, DialogActions, DialogContent, DialogTitle, Stack, Table, TableBody, TableCell, TableHead, TableRow, TextField, Typography } from '@mui/material';
import { useEffect, useState } from 'react';
import { ErrorState, LoadingState } from '@/components/States';
import { errorMessage } from '@/lib/http';
import { useAuth } from '@/stores/auth';
import { sldApi, type ReviewResult } from './api';
import { useSld } from './store';

const RISK = { low: 'default', medium: 'warning', high: 'error' } as const;
const desc = (c: ReviewResult['topology_changes'][number]) => {
  if (c.op === 'add_asset') return `Register new ${c.asset_type?.replace(/_/g, ' ')} ${c.asset_id ?? ''} (${c.label ?? ''})`;
  if (c.op === 'remove_asset') return `Retire ${c.asset_type?.replace(/_/g, ' ')} ${c.asset_id}`;
  if (c.op === 'modify_asset') return `Change ${c.asset_id}: ${Object.entries(c.changes ?? {}).map(([k, v]) => `${k} ${String(v.before)} → ${String(v.after)}`).join('; ')}`;
  if (c.op === 'connect') return `Connect ${c.from_asset_id} → ${c.to_asset_id}`;
  if (c.op === 'disconnect') return `Disconnect ${c.from_asset_id} ✕ ${c.to_asset_id}`;
  if (c.op === 'modify_connection') return `Change link ${c.from_asset_id} → ${c.to_asset_id}: ${Object.keys(c.changes ?? {}).join(', ')}`;
  if (c.op === 'switch_state') return `${c.asset_id}: planned state ${String((c as unknown as { from: string }).from)} → ${String((c as unknown as { to: string }).to)}`;
  return c.op;
};

/** Maker-checker review: what will change in the network registry, whether it can be applied (dry run), and the decision. */
export function ReviewDialog({ open, onClose, diagramId, version, onDone }: { open: boolean; onClose: () => void; diagramId: number; version: number; onDone: () => void }) {
  const can = useAuth((s) => s.can);
  const user = useAuth((s) => s.user);
  const say = useSld((s) => s.say);
  const [r, setR] = useState<ReviewResult | null>(null);
  const [err, setErr] = useState<unknown>(null);
  const [comment, setComment] = useState('');
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    setR(null); setErr(null); setComment(''); setMsg(null);
    sldApi.review(diagramId, version).then(setR).catch(setErr);
  }, [open, diagramId, version]);

  const act = async (fn: () => Promise<unknown>, ok: string) => {
    setBusy(true); setMsg(null);
    try { await fn(); say('success', ok); onDone(); onClose(); } catch (e) { setMsg(errorMessage(e)); } finally { setBusy(false); }
  };
  const status = r?.version.status;
  const mine = r?.version.submitted_by === user?.username;
  const canDecide = can('sld:approve') && status === 'pending_approval';
  const canSubmit = can('sld:edit') && (status === 'draft' || status === 'rejected');
  return (
    <Dialog open={open} onClose={onClose} maxWidth="md" fullWidth>
      <DialogTitle>Review version {version}{r ? ` · ${r.diagram.name}` : ''}</DialogTitle>
      <DialogContent dividers>
        {err != null && <ErrorState error={err} />}
        {!r && !err && <LoadingState message="Checking the change against the network registry…" />}
        {r && (
          <Stack spacing={2}>
            <Stack direction="row" spacing={1} flexWrap="wrap" useFlexGap alignItems="center">
              <Chip size="small" label={`Status: ${status?.replace('_', ' ')}`} color={status === 'approved' ? 'success' : status === 'pending_approval' ? 'warning' : 'default'} />
              <Chip size="small" variant="outlined" label={`Baseline: ${r.baseline_version ? 'v' + r.baseline_version : 'none'}`} />
              <Chip size="small" variant="outlined" label={`${r.topology_changes.length} topology change(s)`} />
              <Chip size="small" color={r.validation.valid ? 'success' : 'error'} variant="outlined" label={r.validation.valid ? 'Grid rules: valid' : `Grid rules: ${r.validation.stats.errors} error(s)`} />
              {r.version.submitted_by && <Chip size="small" variant="outlined" label={`Requested by ${r.version.submitted_by}`} />}
            </Stack>
            {r.topology_changes.length === 0 ? (
              <Alert severity="info">No electrical change — only layout/labels differ. This version can be published without approval.</Alert>
            ) : (
              <>
                <Table size="small">
                  <TableHead><TableRow><TableCell>Operation</TableCell><TableCell>Change to the network registry</TableCell><TableCell>Risk</TableCell></TableRow></TableHead>
                  <TableBody>
                    {r.topology_changes.map((c, i) => (
                      <TableRow key={i}>
                        <TableCell sx={{ whiteSpace: 'nowrap' }}>{c.op.replace('_', ' ')}</TableCell>
                        <TableCell sx={{ fontSize: 13 }}>{desc(c)}{c.implied_by_asset_change ? <Typography component="span" variant="caption" color="text.secondary"> (follows from the asset change)</Typography> : null}</TableCell>
                        <TableCell><Chip size="small" color={RISK[c.risk]} label={c.risk} /></TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
                {r.applicability.ok ? (
                  <Alert severity="success"><AlertTitle>Dry run: can be applied cleanly</AlertTitle>
                    {r.applicability.applied.length} registry operation(s) validated against the platform connectivity rules (type pairs, voltage levels, single supply path, no supply loops). Nothing has been changed yet.
                    {r.applicability.deferred.length > 0 && <Box sx={{ mt: 0.5 }}>{r.applicability.deferred.length} operational switch-state change(s) are NOT applied here — they must be executed through the control path with human approval.</Box>}
                    {r.applicability.skipped.length > 0 && <Box sx={{ mt: 0.5 }}>{r.applicability.skipped.length} diagram helper link(s) ignored (aggregated loads / junctions).</Box>}
                  </Alert>
                ) : (
                  <Alert severity="error"><AlertTitle>Cannot be applied as submitted — nothing would be changed</AlertTitle>
                    {r.applicability.conflicts.map((c, i) => <Box key={i}>• {c.message}</Box>)}
                  </Alert>
                )}
              </>
            )}
            {canDecide && mine && !user?.roles.includes('system_admin') && <Alert severity="warning">Maker-checker: you submitted this change, so another approver must decide it.</Alert>}
            {(canDecide || canSubmit) && <TextField size="small" multiline minRows={2} label={canDecide ? 'Decision comment (required to reject)' : 'Note'} value={comment} onChange={(e) => setComment(e.target.value)} />}
            {msg && <Alert severity="error">{msg}</Alert>}
          </Stack>
        )}
      </DialogContent>
      <DialogActions>
        <Button onClick={onClose}>Close</Button>
        {canSubmit && r && <Button variant="contained" disabled={busy || !r.validation.valid} onClick={() => act(() => sldApi.submit(diagramId, version), r.topology_changes.length ? 'Submitted for approval' : 'Published (no electrical change)')}>{r.topology_changes.length ? 'Submit for approval' : 'Publish'}</Button>}
        {canDecide && <Button color="error" disabled={busy || comment.trim().length < 3} onClick={() => act(() => sldApi.reject(diagramId, version, comment), 'Rejected')}>Reject</Button>}
        {canDecide && <Button variant="contained" color="success" disabled={busy || !r?.applicability.ok || (mine && !user?.roles.includes('system_admin'))} onClick={() => act(() => sldApi.approve(diagramId, version, comment || undefined), 'Approved — network registry updated')}>Approve &amp; apply</Button>}
      </DialogActions>
    </Dialog>
  );
}
