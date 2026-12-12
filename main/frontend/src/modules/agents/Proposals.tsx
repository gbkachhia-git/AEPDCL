import { Alert, Box, Button, Chip, Collapse, Dialog, DialogActions, DialogContent, DialogTitle, Divider, Paper, Stack, Table, TableBody, TableCell, TableHead, TableRow, TextField, Tooltip, Typography } from '@mui/material';
import CheckCircleIcon from '@mui/icons-material/CheckCircle';
import ExpandMoreIcon from '@mui/icons-material/ExpandMore';
import GppGoodIcon from '@mui/icons-material/GppGood';
import ReplayIcon from '@mui/icons-material/Replay';
import ThumbDownIcon from '@mui/icons-material/ThumbDown';
import { useState } from 'react';
import { Link as RouterLink } from 'react-router-dom';
import { AssetLink } from '@/components/AssetLink';
import { DataClassBadge } from '@/components/DataClassBadge';
import { StatusChip } from '@/components/StatusChip';
import { JsonViewer } from '@/components/JsonViewer';
import { useApi, useApiQuery } from '@/hooks/useApi';
import { errorMessage } from '@/lib/http';
import { useAgentsInvalidate, type ActionResult, type Execution, type Proposal } from './api';
import { actionLabel, approvability, confidenceLevel, confidencePct, impactRows, PROPOSAL_STATUS } from './format';
import { usePerms } from './perms';

const ACTION_COLOR: Record<string, 'error' | 'info' | 'default'> = { switching: 'error', publish: 'info', advice: 'default' };

function ExecutionPanel({ ex }: { ex: Execution }) {
  const receipts = ex.actions.flatMap((a) => ((a.result?.receipts as string[] | undefined) ?? []).map((r) => ({ r, a })));
  return (
    <Box>
      <Typography variant="subtitle2" sx={{ mb: 0.75 }}>
        Execution result — approval {ex.approval_ref ?? '—'} by {ex.approved_by ?? '—'}
      </Typography>
      <Stack spacing={0.75}>
        {ex.actions.map((a: ActionResult) => (
          <Paper key={a.index} variant="outlined" sx={{ p: 1, display: 'flex', gap: 1, alignItems: 'flex-start' }}>
            <Chip size="small" label={a.status} color={a.status === 'ok' ? 'success' : a.status === 'failed' ? 'error' : 'default'} />
            <Box sx={{ minWidth: 0 }}>
              <Typography variant="body2" sx={{ fontWeight: 600 }}>
                {a.type === 'switching' ? `Switching #${a.index + 1}` : a.type === 'publish' ? 'Publication to external systems' : `Action #${a.index + 1}`}
              </Typography>
              {a.error && (
                <Typography variant="body2" color="error">
                  {a.error}
                </Typography>
              )}
              {a.type === 'switching' && a.result && (
                <Typography variant="caption" color="text.secondary" sx={{ display: 'block' }}>
                  Simulator: {String((a.result as { new_state?: string }).new_state ?? 'no change')} · command {String((a.result as { command_id?: string }).command_id ?? '—')}
                  {((a.result as { restored_assets?: unknown[] }).restored_assets?.length ?? 0) > 0 && ` · ${(a.result as { restored_assets: unknown[] }).restored_assets.length} asset(s) re-energised`}
                </Typography>
              )}
              {a.type === 'publish' && a.result && (
                <Stack spacing={0.25}>
                  {((a.result as { results?: { target_system: string; status: string; verified?: boolean; receipt_id?: string }[] }).results ?? []).map((r, i) => (
                    <Typography key={i} variant="caption" color="text.secondary">
                      {r.target_system}: {r.status === 'acked' ? 'ACKNOWLEDGED' : 'FAILED'}
                      {r.verified ? ' · checksum verified' : ''} {r.receipt_id ? `· receipt ${r.receipt_id}` : ''}
                    </Typography>
                  ))}
                </Stack>
              )}
            </Box>
          </Paper>
        ))}
      </Stack>
      {ex.verification && (
        <Alert severity={ex.verification.ok ? 'success' : 'warning'} sx={{ mt: 1 }}>
          Live-telemetry verification: {ex.verification.ok ? 'all targeted assets confirmed' : 'NOT fully confirmed'}
          {ex.verification.waited_s != null && ` (after ${ex.verification.waited_s} s)`}
          {ex.verification.checks && (
            <Box component="span" sx={{ display: 'block', mt: 0.5 }}>
              {ex.verification.checks.map((c, i) => (
                <Chip key={i} size="small" sx={{ mr: 0.5, mb: 0.5 }} color={(c as { ok?: boolean }).ok ? 'success' : 'error'} variant="outlined" label={`${String((c as { asset_id?: string }).asset_id)} ${(c as { v_pu?: number | null }).v_pu != null ? `${(c as { v_pu: number }).v_pu} pu` : ''}`} />
              ))}
            </Box>
          )}
        </Alert>
      )}
      {receipts.length > 0 && (
        <Typography variant="caption" sx={{ display: 'block', mt: 1 }}>
          Receipts are stored by the receiving systems and logged in{' '}
          <RouterLink to="/integration">Integration → Message log</RouterLink>.
        </Typography>
      )}
    </Box>
  );
}

function DecisionDialog({ open, mode, proposal, onClose, onDone }: { open: boolean; mode: 'approve' | 'reject'; proposal: Proposal; onClose: () => void; onDone: () => void }) {
  const api = useApi();
  const [comment, setComment] = useState('');
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const submit = async () => {
    setBusy(true);
    setErr(null);
    try {
      await api.post(`/agents/proposals/${proposal.id}/${mode}`, { comment: comment.trim() || null });
      setComment('');
      onDone();
      onClose();
    } catch (e) {
      setErr(errorMessage(e));
    } finally {
      setBusy(false);
    }
  };
  const sw = proposal.has_switching;
  return (
    <Dialog open={open} onClose={busy ? undefined : onClose} fullWidth maxWidth="sm">
      <DialogTitle>{mode === 'approve' ? 'Approve and execute' : 'Reject recommendation'}</DialogTitle>
      <DialogContent>
        <Typography variant="body2" sx={{ mb: 1.5 }}>
          {proposal.title}
        </Typography>
        {mode === 'approve' && (
          <Alert severity={sw ? 'warning' : 'info'} sx={{ mb: 2 }}>
            {sw
              ? 'Approving authorises the listed switching operations on the SIMULATED grid. Each is dry-run first and re-validated by the control system (radial rule, fault-energisation rule …). The result is verified in live telemetry.'
              : 'Approving authorises publishing this recommendation to the listed IT/OT systems. Delivery is only reported as successful when the receiver acknowledges it with a matching checksum.'}{' '}
            Your decision is recorded in the audit trail with the exact payload hash.
          </Alert>
        )}
        <TextField label={mode === 'approve' ? 'Comment (optional)' : 'Reason for rejection'} value={comment} onChange={(e) => setComment(e.target.value)} fullWidth multiline minRows={2} autoFocus />
        {err && (
          <Alert severity="error" sx={{ mt: 2 }}>
            {err}
          </Alert>
        )}
      </DialogContent>
      <DialogActions>
        <Button onClick={onClose} disabled={busy}>
          Cancel
        </Button>
        <Button variant="contained" color={mode === 'approve' ? 'primary' : 'error'} onClick={submit} disabled={busy || (mode === 'reject' && comment.trim().length < 3)}>
          {busy ? 'Working…' : mode === 'approve' ? 'Approve & execute' : 'Reject'}
        </Button>
      </DialogActions>
    </Dialog>
  );
}

/** One recommendation: what, why (evidence/confidence), expected impact, alternatives considered, and the human decision. */
export function ProposalCard({ proposalId, initial, defaultOpen = false }: { proposalId: string; initial?: Proposal; defaultOpen?: boolean }) {
  const [open, setOpen] = useState(defaultOpen);
  const [dlg, setDlg] = useState<'approve' | 'reject' | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const perms = usePerms();
  const api = useApi();
  const invalidate = useAgentsInvalidate();
  const q = useApiQuery<Proposal>(`/agents/proposals/${proposalId}`, undefined, {
    initialData: initial?.payload ? initial : undefined,
    refetchInterval: (query) => {
      const s = (query.state.data as Proposal | undefined)?.status ?? initial?.status;
      return s === 'approved' || s === 'executing' ? 1500 : false;
    },
  });
  const p = q.data ?? initial;
  if (!p) return null;
  const meta = PROPOSAL_STATUS[p.status] ?? { label: p.status, color: 'default' as const };
  const ap = approvability(p, perms);
  const canReopen = ['failed', 'expired', 'rejected'].includes(p.status) && perms.includes('ai:agents:run');
  const reopen = async () => {
    setErr(null);
    try {
      await api.post(`/agents/proposals/${p.id}/reopen`, { comment: 'Re-opened from the UI' });
      await invalidate();
    } catch (e) {
      setErr(errorMessage(e));
    }
  };
  const impact = impactRows(p.expected_impact);
  const warnings = ((p.expected_impact?.warnings as string[] | undefined) ?? []).filter(Boolean);
  return (
    <Paper variant="outlined" sx={{ p: 2, borderColor: p.status === 'pending' ? 'warning.main' : 'divider' }}>
      <Stack direction="row" spacing={1} alignItems="center" flexWrap="wrap" useFlexGap>
        <GppGoodIcon color={p.status === 'executed' ? 'success' : 'warning'} fontSize="small" />
        <Typography variant="subtitle1" sx={{ fontWeight: 600, flex: 1, minWidth: 200 }}>
          {p.title}
        </Typography>
        <StatusChip severity={p.severity} />
        <Chip size="small" label={meta.label} color={meta.color} />
        <Chip size="small" variant="outlined" label={p.type.replace(/_/g, ' ')} />
        <DataClassBadge dataClass={p.data_class} compact />
        <Button size="small" onClick={() => setOpen((o) => !o)} endIcon={<ExpandMoreIcon sx={{ transform: open ? 'rotate(180deg)' : 'none' }} />}>
          {open ? 'Hide details' : 'Details'}
        </Button>
      </Stack>
      {p.summary && (
        <Typography variant="body2" color="text.secondary" sx={{ mt: 1, whiteSpace: 'pre-line' }}>
          {p.summary}
        </Typography>
      )}
      <Stack direction="row" spacing={1} sx={{ mt: 1 }} alignItems="center" flexWrap="wrap" useFlexGap>
        {p.target_asset_id && <AssetLink asset={{ asset_id: p.target_asset_id, asset_type: p.target_asset_type }} />}
        <Tooltip title={p.confidence_basis ?? 'basis not stated'}>
          <Chip size="small" variant="outlined" color={confidenceLevel(p.confidence) === 'low' ? 'warning' : 'default'} label={`Confidence ${confidencePct(p.confidence)}`} />
        </Tooltip>
        {p.required_permissions && <Chip size="small" variant="outlined" label={`Needs: ${p.required_permissions.join(' + ')}`} />}
        {p.expires_at && p.status === 'pending' && <Typography variant="caption" color="text.secondary">Expires {new Date(p.expires_at).toLocaleTimeString()}</Typography>}
      </Stack>
      {warnings.length > 0 && (
        <Alert severity="warning" sx={{ mt: 1.5 }}>
          {warnings.map((w, i) => (
            <div key={i}>{w}</div>
          ))}
        </Alert>
      )}
      <Collapse in={open} unmountOnExit>
        <Divider sx={{ my: 1.5 }} />
        <Box sx={{ display: 'grid', gap: 2 }}>
          <Box>
            <Typography variant="subtitle2" sx={{ mb: 0.75 }}>
              Proposed actions (executed in this order, only after approval)
            </Typography>
            <Stack spacing={0.5}>
              {(p.payload?.actions ?? []).map((a, i) => (
                <Stack key={i} direction="row" spacing={1} alignItems="center">
                  <Typography variant="caption" sx={{ width: 18 }}>
                    {i + 1}.
                  </Typography>
                  <Chip size="small" color={ACTION_COLOR[a.type] ?? 'default'} variant={a.type === 'advice' ? 'outlined' : 'filled'} label={a.type} sx={{ minWidth: 76 }} />
                  <Typography variant="body2">{actionLabel(a)}</Typography>
                  {a.type === 'advice' && a.detail && (
                    <Typography variant="caption" color="text.secondary">
                      — {a.detail}
                    </Typography>
                  )}
                </Stack>
              ))}
            </Stack>
            {p.payload?.verify && (
              <Typography variant="caption" color="text.secondary" sx={{ display: 'block', mt: 0.75 }}>
                Verification after execution: {String((p.payload.verify as { type?: string }).type)} — {((p.payload.verify as { asset_ids?: string[] }).asset_ids ?? []).join(', ') || String((p.payload.verify as { asset_id?: string }).asset_id ?? '')}
              </Typography>
            )}
          </Box>
          {impact.length > 0 && (
            <Box>
              <Typography variant="subtitle2" sx={{ mb: 0.5 }}>
                Expected impact
              </Typography>
              <Table size="small">
                <TableBody>
                  {impact.map(([k, v]) => (
                    <TableRow key={k}>
                      <TableCell sx={{ width: '45%', color: 'text.secondary' }}>{k}</TableCell>
                      <TableCell>{v}</TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </Box>
          )}
          {p.alternatives && p.alternatives.length > 0 && (
            <Box>
              <Typography variant="subtitle2" sx={{ mb: 0.5 }}>
                Alternatives considered
              </Typography>
              <Table size="small">
                <TableHead>
                  <TableRow>
                    <TableCell>Option</TableCell>
                    <TableCell>Feasible</TableCell>
                    <TableCell>Detail</TableCell>
                  </TableRow>
                </TableHead>
                <TableBody>
                  {p.alternatives.map((a, i) => (
                    <TableRow key={i}>
                      <TableCell>{String(a.type ?? a.switch ?? `option ${i + 1}`)}</TableCell>
                      <TableCell>{a.feasible === undefined ? '—' : a.feasible ? 'yes' : 'no'}</TableCell>
                      <TableCell sx={{ color: 'text.secondary' }}>{String(a.description ?? a.detail ?? JSON.stringify(a).slice(0, 120))}</TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </Box>
          )}
          {p.evidence && (
            <Box>
              <Typography variant="subtitle2" sx={{ mb: 0.5 }}>
                Evidence
              </Typography>
              <JsonViewer data={p.evidence} defaultExpandDepth={1} maxHeight={260} />
            </Box>
          )}
          {p.approvals && p.approvals.length > 0 && (
            <Box>
              <Typography variant="subtitle2" sx={{ mb: 0.5 }}>
                Decision trail
              </Typography>
              {p.approvals.map((a) => (
                <Typography key={a.id} variant="body2" color="text.secondary">
                  {a.decision === 'approve' ? <CheckCircleIcon fontSize="inherit" color="success" /> : <ThumbDownIcon fontSize="inherit" />} {a.approver} {a.decision}d {new Date(a.ts).toLocaleString()}
                  {a.approval_ref ? ` · ${a.approval_ref}` : ''}
                  {a.comment ? ` — “${a.comment}”` : ''}
                </Typography>
              ))}
              {p.payload_hash && (
                <Typography variant="caption" color="text.secondary" sx={{ fontFamily: 'monospace' }}>
                  payload {p.payload_hash.slice(0, 26)}…
                </Typography>
              )}
            </Box>
          )}
          {p.execution && <ExecutionPanel ex={p.execution} />}
        </Box>
      </Collapse>
      {err && (
        <Alert severity="error" sx={{ mt: 1 }}>
          {err}
        </Alert>
      )}
      {(p.status === 'pending' || canReopen) && (
        <Stack direction="row" spacing={1} sx={{ mt: 1.5 }} alignItems="center">
          {p.status === 'pending' && (
            <>
              <Tooltip title={ap.allowed ? '' : (ap.reason ?? '')}>
                <span>
                  <Button variant="contained" size="small" disabled={!ap.allowed} onClick={() => setDlg('approve')} startIcon={<CheckCircleIcon />}>
                    Approve & execute
                  </Button>
                </span>
              </Tooltip>
              <Tooltip title={perms.includes('ai:approve') || perms.includes('*') ? '' : 'You need ai:approve'}>
                <span>
                  <Button size="small" color="error" disabled={!(perms.includes('ai:approve') || perms.includes('*'))} onClick={() => setDlg('reject')} startIcon={<ThumbDownIcon />}>
                    Reject
                  </Button>
                </span>
              </Tooltip>
              {!ap.allowed && (
                <Typography variant="caption" color="text.secondary">
                  {ap.reason}
                </Typography>
              )}
            </>
          )}
          {canReopen && (
            <Button size="small" startIcon={<ReplayIcon />} onClick={reopen}>
              Re-propose (needs a new approval)
            </Button>
          )}
        </Stack>
      )}
      {dlg && <DecisionDialog open mode={dlg} proposal={p} onClose={() => setDlg(null)} onDone={() => void invalidate()} />}
    </Paper>
  );
}
