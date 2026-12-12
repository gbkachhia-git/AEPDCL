import { Alert, Box, Button, Chip, Collapse, Link as MuiLink, Paper, Stack, Table, TableBody, TableCell, TableContainer, TableHead, TableRow, Tooltip, Typography } from '@mui/material';
import CheckCircleOutlineIcon from '@mui/icons-material/CheckCircleOutline';
import DownloadIcon from '@mui/icons-material/Download';
import ErrorOutlineIcon from '@mui/icons-material/ErrorOutline';
import ExpandMoreIcon from '@mui/icons-material/ExpandMore';
import GppMaybeIcon from '@mui/icons-material/GppMaybe';
import OpenInNewIcon from '@mui/icons-material/OpenInNew';
import { useState } from 'react';
import { Link as RouterLink } from 'react-router-dom';
import { AssetLink } from '@/components/AssetLink';
import { DataClassBadge, isDataClass } from '@/components/DataClassBadge';
import { EChart } from '@/components/EChart';
import { StatusChip } from '@/components/StatusChip';
import { api, errorMessage } from '@/lib/http';
import { STATUS_COLORS } from '@/lib/status';
import { ProposalCard } from '../agents/Proposals';
import { RunView } from '../agents/RunView';
import type {
  AgentRunCard as AgentRunCardT, AssetsCard, ChartCard, Citation, CitationsCard, KpiCard, ProposalsCard, ReportCard, SqlCard, TableCard,
} from './types';
import { filenameFromDisposition, fmtBytes, formatCell, levelOf, saveBlob, toCsv } from './utils';

const SCOPE_LABEL = { kb: 'Knowledge base', chat: 'This chat only' } as const;

export function KpiCards({ card }: { card: KpiCard }) {
  return (
    <Box>
      <Typography variant="caption" color="text.secondary" sx={{ display: 'block', mb: 0.5 }}>
        {card.title}
      </Typography>
      <Box sx={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(150px, 1fr))', gap: 1 }}>
        {card.items.map((k) => {
          const lv = levelOf(k.status);
          const inner = (
            <Paper variant="outlined" sx={{ p: 1, borderLeft: 4, borderLeftColor: lv ? STATUS_COLORS[lv] : 'divider', height: '100%', '&:hover': k.route ? { bgcolor: 'action.hover' } : undefined }}>
              <Typography variant="caption" color="text.secondary" sx={{ display: 'block' }}>
                {k.label}
              </Typography>
              <Typography variant="h6" sx={{ lineHeight: 1.25, fontVariantNumeric: 'tabular-nums' }}>
                {k.value === null || k.value === undefined ? '—' : typeof k.value === 'number' ? k.value.toLocaleString(undefined, { maximumFractionDigits: 3 }) : k.value}
                {k.unit && (
                  <Typography component="span" variant="caption" color="text.secondary" sx={{ ml: 0.5 }}>
                    {k.unit}
                  </Typography>
                )}
              </Typography>
            </Paper>
          );
          return k.route ? (
            <MuiLink key={k.label} component={RouterLink} to={k.route} underline="none" color="inherit" aria-label={`${k.label}: open ${k.route}`}>
              {inner}
            </MuiLink>
          ) : (
            <Box key={k.label}>{inner}</Box>
          );
        })}
      </Box>
    </Box>
  );
}

export function TableCardView({ card }: { card: TableCard }) {
  if (!card.rows.length) return null;
  return (
    <Box>
      <Stack direction="row" alignItems="center" justifyContent="space-between" sx={{ mb: 0.5 }}>
        <Typography variant="caption" color="text.secondary">
          {card.title} · {card.total_rows} row{card.total_rows === 1 ? '' : 's'}
        </Typography>
        <Button size="small" startIcon={<DownloadIcon />} onClick={() => saveBlob(new Blob([toCsv(card.columns, card.rows)], { type: 'text/csv;charset=utf-8' }), `${card.export_name ?? 'table'}.csv`)}>
          CSV
        </Button>
      </Stack>
      <TableContainer component={Paper} variant="outlined" sx={{ maxHeight: 320 }}>
        <Table size="small" stickyHeader>
          <TableHead>
            <TableRow>
              {card.columns.map((c) => (
                <TableCell key={c.key} align={/^(int|float|pct)/.test(c.format) ? 'right' : 'left'} sx={{ whiteSpace: 'nowrap', fontWeight: 600 }}>
                  {c.label}
                </TableCell>
              ))}
            </TableRow>
          </TableHead>
          <TableBody>
            {card.rows.map((r, i) => (
              <TableRow key={i} hover>
                {card.columns.map((c) => (
                  <TableCell key={c.key} align={/^(int|float|pct)/.test(c.format) ? 'right' : 'left'} sx={{ whiteSpace: 'nowrap', fontVariantNumeric: 'tabular-nums' }}>
                    {c.link === 'asset' && r[c.key] ? <AssetLink asset={{ asset_id: String(r[c.key]) }} showIcon={false} /> : formatCell(r[c.key], c.format)}
                  </TableCell>
                ))}
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </TableContainer>
      {card.truncated && (
        <Typography variant="caption" color="text.secondary">
          Showing the first {card.rows.length} of {card.total_rows} rows.
        </Typography>
      )}
      {card.note && (
        <Typography variant="caption" color="text.secondary" sx={{ display: 'block' }}>
          {card.note}
        </Typography>
      )}
    </Box>
  );
}

export function ChartCardView({ card }: { card: ChartCard }) {
  return (
    <Box>
      <Typography variant="caption" color="text.secondary">
        {card.title}
      </Typography>
      <EChart option={card.option as never} height={260} ariaLabel={card.title} notMerge />
      {card.note && (
        <Typography variant="caption" color="text.secondary">
          {card.note}
        </Typography>
      )}
    </Box>
  );
}

export function AssetChips({ card }: { card: AssetsCard }) {
  if (!card.items.length) return null;
  return (
    <Stack direction="row" spacing={0.75} useFlexGap flexWrap="wrap" alignItems="center">
      <Typography variant="caption" color="text.secondary">
        Assets:
      </Typography>
      {card.items.map((a) => (
        <Chip key={a.asset_id} size="small" variant="outlined" label={<AssetLink asset={a} />} />
      ))}
    </Stack>
  );
}

function CitationRow({ c }: { c: Citation }) {
  const [open, setOpen] = useState(false);
  return (
    <Paper variant="outlined" sx={{ p: 1, borderColor: c.untrusted ? 'warning.main' : undefined }}>
      <Stack direction="row" spacing={1} alignItems="center" useFlexGap flexWrap="wrap">
        <Chip size="small" label={SCOPE_LABEL[c.scope]} color={c.scope === 'chat' ? 'info' : 'default'} variant="outlined" />
        <MuiLink component={RouterLink} to={c.scope === 'kb' ? `/knowledge?q=${encodeURIComponent(c.title)}` : '#'} underline="hover" variant="body2" sx={{ fontWeight: 600 }}>
          {c.title}
        </MuiLink>
        {c.section && (
          <Typography variant="caption" color="text.secondary">
            § {c.section}
            {c.page ? ` · p.${c.page}` : ''}
          </Typography>
        )}
        {c.synthetic && <Chip size="small" label="synthetic training material" variant="outlined" />}
        {c.untrusted && (
          <Tooltip title="This text contains instruction-like wording. It is quoted as untrusted content and was NOT acted upon.">
            <Chip size="small" color="warning" icon={<GppMaybeIcon />} label="untrusted content" />
          </Tooltip>
        )}
        <Box sx={{ flexGrow: 1 }} />
        <Button size="small" endIcon={<ExpandMoreIcon sx={{ transform: open ? 'rotate(180deg)' : 'none' }} />} onClick={() => setOpen((o) => !o)}>
          {open ? 'Hide' : 'Show'} passage
        </Button>
      </Stack>
      <Collapse in={open} unmountOnExit>
        <Typography variant="body2" sx={{ mt: 1, whiteSpace: 'pre-wrap', color: 'text.secondary', borderLeft: 3, borderColor: 'divider', pl: 1.5 }}>
          “{c.snippet}”
        </Typography>
      </Collapse>
    </Paper>
  );
}

export function CitationsView({ card }: { card: CitationsCard }) {
  return (
    <Box>
      <Typography variant="caption" color="text.secondary" sx={{ display: 'block', mb: 0.5 }}>
        {card.title}
      </Typography>
      <Stack spacing={0.75}>
        {card.items.map((c) => (
          <CitationRow key={`${c.scope}-${c.doc_id}-${c.section}`} c={c} />
        ))}
      </Stack>
    </Box>
  );
}

export function SqlView({ card }: { card: SqlCard }) {
  const [open, setOpen] = useState(false);
  if (!card.sql) return null;
  return (
    <Box>
      <Button size="small" onClick={() => setOpen((o) => !o)} endIcon={<ExpandMoreIcon sx={{ transform: open ? 'rotate(180deg)' : 'none' }} />}>
        {open ? 'Hide' : 'Show'} SQL & method
      </Button>
      <Collapse in={open} unmountOnExit>
        <Typography variant="caption" color="text.secondary" sx={{ display: 'block' }}>
          Read-only query · {card.row_count ?? '?'} rows · {card.exec_ms != null ? `${card.exec_ms} ms` : ''} · {card.mode ?? ''}
          {card.scope_applied ? ' · your data scope was applied' : ''}
        </Typography>
        <Box component="pre" sx={{ m: 0, mt: 0.5, p: 1, borderRadius: 1, bgcolor: 'action.hover', overflowX: 'auto', fontSize: 12, fontFamily: 'JetBrains Mono, monospace' }}>
          {card.sql}
        </Box>
      </Collapse>
    </Box>
  );
}

export function ReportView({ card }: { card: ReportCard }) {
  const [busy, setBusy] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const get = async (url: string, fallbackName: string, post?: unknown) => {
    const r = post ? await api.post(url, post, { responseType: 'blob' }) : await api.get(url, { responseType: 'blob' });
    saveBlob(r.data as Blob, filenameFromDisposition(r.headers['content-disposition'], fallbackName));
  };
  const run = async (key: string, fn: () => Promise<void>) => {
    setBusy(key);
    setErr(null);
    try {
      await fn();
    } catch (e) {
      setErr(errorMessage(e));
    } finally {
      setBusy(null);
    }
  };
  return (
    <Paper variant="outlined" sx={{ p: 1.25 }}>
      <Stack direction="row" spacing={1} alignItems="center" useFlexGap flexWrap="wrap">
        <CheckCircleOutlineIcon color="success" fontSize="small" />
        <Typography variant="subtitle2">{card.title}</Typography>
        <Box sx={{ flexGrow: 1 }} />
        {card.files.map((f) => (
          <Button key={f.format} size="small" variant="outlined" startIcon={<DownloadIcon />} disabled={busy !== null} onClick={() => run(f.format, () => get(f.url, f.name ?? `report.${f.format}`))}>
            {f.format.toUpperCase()} {f.size ? `· ${fmtBytes(f.size)}` : ''}
          </Button>
        ))}
        {card.kind === 'standard' &&
          (card.other_formats ?? []).map((fmt) => (
            <Button key={fmt} size="small" startIcon={<DownloadIcon />} disabled={busy !== null} onClick={() => run(fmt, () => get('/reports/generate', `report.${fmt}`, { report_id: card.report_id, params: card.params, format: fmt }))}>
              {fmt.toUpperCase()}
            </Button>
          ))}
      </Stack>
      {card.files[0]?.sha256 && (
        <Typography variant="caption" color="text.secondary" sx={{ display: 'block', mt: 0.5 }}>
          SHA-256 {card.files[0].sha256.slice(0, 16)}… · generated from the platform database with your data scope
        </Typography>
      )}
      {err && (
        <Alert severity="error" sx={{ mt: 1 }}>
          {err}
        </Alert>
      )}
    </Paper>
  );
}

const RUN_COLOR: Record<string, 'default' | 'info' | 'success' | 'warning' | 'error'> = { running: 'info', queued: 'info', completed: 'success', awaiting_approval: 'warning', failed: 'error', cancelled: 'default' };

export function AgentRunView({ card }: { card: AgentRunCardT }) {
  const [full, setFull] = useState(false);
  return (
    <Paper variant="outlined" sx={{ p: 1.25 }}>
      <Stack direction="row" spacing={1} alignItems="center" useFlexGap flexWrap="wrap">
        <Typography variant="subtitle2">Agent investigation</Typography>
        <Chip size="small" label={card.status.replace('_', ' ')} color={RUN_COLOR[card.status] ?? 'default'} />
        {card.workflow && <Chip size="small" variant="outlined" label={card.workflow.replace(/_/g, ' ')} />}
        <Typography variant="caption" color="text.secondary">
          {card.n_steps} steps{card.confidence != null ? ` · confidence ${Math.round(card.confidence * 100)} %` : ''}
        </Typography>
        <Box sx={{ flexGrow: 1 }} />
        <Button size="small" onClick={() => setFull((v) => !v)}>
          {full ? 'Hide' : 'Open'} full run view
        </Button>
        <Button size="small" component={RouterLink} to={card.link} endIcon={<OpenInNewIcon fontSize="small" />}>
          Agents page
        </Button>
      </Stack>
      <Stack component="ol" spacing={0.5} sx={{ m: 0, mt: 1, p: 0, listStyle: 'none', maxHeight: 220, overflowY: 'auto' }} aria-label="Agent steps">
        {card.steps.map((s) => (
          <Stack key={s.seq} component="li" direction="row" spacing={1} alignItems="center" sx={{ pl: s.parent_seq ? 2 : 0 }}>
            {s.status === 'ok' || s.status === 'done' ? <CheckCircleOutlineIcon fontSize="small" color="success" /> : <ErrorOutlineIcon fontSize="small" color={s.status === 'denied' || s.status === 'error' ? 'error' : 'disabled'} />}
            {s.agent && <Chip size="small" variant="outlined" label={s.agent.replace(/_/g, ' ')} />}
            <Typography variant="body2" sx={{ minWidth: 0 }} noWrap title={s.summary ?? s.title ?? ''}>
              {s.title ?? s.tool} {s.summary ? <Typography component="span" variant="caption" color="text.secondary">— {s.summary}</Typography> : null}
            </Typography>
            {s.data_class && isDataClass(s.data_class) && <DataClassBadge dataClass={s.data_class} />}
            <Box sx={{ flexGrow: 1 }} />
            {s.duration_ms != null && (
              <Typography variant="caption" color="text.secondary">
                {Math.round(s.duration_ms)} ms
              </Typography>
            )}
          </Stack>
        ))}
      </Stack>
      <Collapse in={full} unmountOnExit>
        <Box sx={{ mt: 1 }}>
          <RunView runId={card.run_id} />
        </Box>
      </Collapse>
    </Paper>
  );
}

export function ProposalsView({ card }: { card: ProposalsCard }) {
  return (
    <Box>
      <Typography variant="caption" color="text.secondary" sx={{ display: 'block', mb: 0.5 }}>
        {card.title}
      </Typography>
      <Stack spacing={1}>
        {card.items.map((p) => (
          <ProposalCard key={p.id} proposalId={p.id} />
        ))}
      </Stack>
      <Typography variant="caption" color="text.secondary" sx={{ display: 'block', mt: 0.5 }}>
        The Copilot cannot approve or execute. Decisions use the Agents approval API and need the <StatusChip label="ai:approve" level="normal" dot={false} /> permission.
      </Typography>
    </Box>
  );
}
