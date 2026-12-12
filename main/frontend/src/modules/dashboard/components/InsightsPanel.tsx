import { Box, Button, Card, CardContent, Chip, Collapse, IconButton, LinearProgress, Skeleton, Tooltip, Typography } from '@mui/material';
import ExpandMoreIcon from '@mui/icons-material/ExpandMore';
import AutoAwesomeIcon from '@mui/icons-material/AutoAwesome';
import RefreshIcon from '@mui/icons-material/Refresh';
import { useState } from 'react';
import { Link as RouterLink } from 'react-router-dom';
import { AssetLink, DataClassBadge, EmptyState, StatusChip } from '@/components';
import { isRegistered } from '@/modules/registry';
import { KIND_LABEL, fmtNumber, fmtTime, resolveAction } from '../helpers';
import type { Insight, Insights } from '../types';

const CONF_TIP: Record<string, string> = {
  predicted_overload: 'Probability (from out-of-sample forecast residuals) that the stated limit is exceeded within the horizon.',
  voltage_prediction: 'R² of the voltage–loading regression the prediction is based on.',
};

function EvidenceRow({ k, v }: { k: string; v: unknown }) {
  if (v === null || v === undefined || (typeof v === 'object' && !Array.isArray(v))) return null;
  const val = Array.isArray(v) ? v.map((x) => (typeof x === 'object' ? JSON.stringify(x) : String(x))).join(', ') : typeof v === 'number' ? fmtNumber(v, 3) : String(v);
  return (
    <Box sx={{ display: 'flex', gap: 1, fontSize: '0.78rem' }}>
      <Box sx={{ color: 'text.secondary', minWidth: 150 }}>{k.replace(/_/g, ' ')}</Box>
      <Box className="mono" sx={{ wordBreak: 'break-word' }}>{val}</Box>
    </Box>
  );
}

function InsightCard({ i }: { i: Insight }) {
  const [open, setOpen] = useState(false);
  const actions = (i.recommendation?.actions ?? []).map((a) => ({ a, to: resolveAction(a, isRegistered) })).filter((x) => x.to);
  return (
    <Box sx={{ p: 1.5, border: 1, borderColor: 'divider', borderRadius: 1.5, display: 'flex', flexDirection: 'column', gap: 0.75 }}>
      <Box sx={{ display: 'flex', alignItems: 'center', gap: 1, flexWrap: 'wrap' }}>
        <StatusChip severity={i.severity} />
        <Chip size="small" variant="outlined" label={KIND_LABEL[i.kind]} />
        <DataClassBadge dataClass={i.data_class} compact />
        {i.confidence !== null && (
          <Tooltip describeChild title={CONF_TIP[i.kind] ?? 'Statistical confidence of this item.'}>
            <Chip size="small" variant="outlined" label={`confidence ${(i.confidence * 100).toFixed(0)}%`} />
          </Tooltip>
        )}
        <Box sx={{ flex: 1 }} />
        <IconButton size="small" aria-label={open ? 'Hide evidence' : 'Show evidence'} onClick={() => setOpen((o) => !o)} sx={{ transform: open ? 'rotate(180deg)' : undefined }}>
          <ExpandMoreIcon fontSize="small" />
        </IconButton>
      </Box>
      <Typography variant="body2" sx={{ fontWeight: 600 }}>{i.title}</Typography>
      <Typography variant="body2" color="text.secondary">{i.summary}</Typography>
      {i.recommendation && i.recommendation.text !== i.summary && (
        <Box sx={{ display: 'flex', gap: 1, alignItems: 'flex-start', bgcolor: 'action.hover', borderRadius: 1, p: 1 }}>
          <AutoAwesomeIcon sx={{ fontSize: 16, mt: '2px', color: 'text.secondary' }} />
          <Typography variant="body2"><b>Recommended:</b> {i.recommendation.text}</Typography>
        </Box>
      )}
      <Box sx={{ display: 'flex', gap: 1, alignItems: 'center', flexWrap: 'wrap' }}>
        {i.asset && <AssetLink asset={i.asset} />}
        {actions.slice(0, 3).map(({ a, to }) => (
          <Button key={a.label} size="small" variant="outlined" component={RouterLink} to={to as string}>
            {a.label}
          </Button>
        ))}
      </Box>
      <Collapse in={open} unmountOnExit>
        <Box sx={{ pt: 0.5, display: 'flex', flexDirection: 'column', gap: 0.25 }}>
          <EvidenceRow k="method" v={i.method} />
          {i.horizon_h ? <EvidenceRow k="horizon (h)" v={i.horizon_h} /> : null}
          {Object.entries(i.evidence).map(([k, v]) => <EvidenceRow key={k} k={k} v={v} />)}
        </Box>
      </Collapse>
    </Box>
  );
}

interface Props {
  data: Insights | undefined;
  loading: boolean;
  items: Insight[];
  title?: string;
  onRefresh?: () => void;
}

/** AI insights: predicted overloads, abnormal consumption, equipment risk, voltage predictions, loss hotspots, recommended actions. */
export function InsightsPanel({ data, loading, items, title = 'AI insights & recommended actions', onRefresh }: Props) {
  const computing = !data || data.status === 'computing' || data.status === 'pending';
  const failed = data ? Object.entries(data.producers).filter(([, p]) => p.status !== 'ok') : [];
  return (
    <Card>
      <CardContent sx={{ display: 'flex', flexDirection: 'column', gap: 1.5 }}>
        <Box sx={{ display: 'flex', alignItems: 'center', gap: 1 }}>
          <AutoAwesomeIcon sx={{ color: 'text.secondary' }} />
          <Box sx={{ flex: 1 }}>
            <Typography variant="subtitle1" sx={{ fontWeight: 600 }}>{title}</Typography>
            <Typography variant="caption" color="text.secondary">
              {data?.generated_at ? `analysed ${fmtTime(data.generated_at)}${data.duration_s ? ` · ${data.duration_s}s` : ''}` : 'analysing telemetry…'}
              {data?.refreshing && data.generated_at ? ' · refreshing…' : ''}
            </Typography>
          </Box>
          {onRefresh && (
            <Tooltip title="Recompute analytics now">
              <span>
                <IconButton size="small" onClick={onRefresh} disabled={!!data?.refreshing} aria-label="Recompute insights"><RefreshIcon fontSize="small" /></IconButton>
              </span>
            </Tooltip>
          )}
        </Box>
        {(loading || computing) && !items.length && (
          <Box>
            <LinearProgress sx={{ mb: 1.5 }} />
            <Skeleton variant="rounded" height={84} sx={{ mb: 1 }} />
            <Skeleton variant="rounded" height={84} />
          </Box>
        )}
        {!computing && items.length === 0 && (
          <EmptyState title="No insights to report" description={data?.error ?? 'Analytics found nothing above its thresholds in the available data.'} />
        )}
        {items.map((i) => <InsightCard key={i.id} i={i} />)}
        {data && failed.length > 0 && (
          <Typography variant="caption" color="warning.main">
            Some analytics did not run: {failed.map(([k, p]) => `${k.replace(/_/g, ' ')}${p.error ? ` (${p.error})` : ''}`).join('; ')}
          </Typography>
        )}
        {data && <Typography variant="caption" color="text.secondary">{data.disclaimer}</Typography>}
      </CardContent>
    </Card>
  );
}
