import { Alert, Box, Card, CardContent, Chip, Paper, Stack, Table, TableBody, TableCell, TableContainer, TableHead, TableRow, Typography } from '@mui/material';
import { useMemo } from 'react';
import { DataClassBadge } from '@/components';
import { EChart } from '@/components/EChart';
import { chartOption, formatCell, isNumericColumn } from './helpers';
import type { Preview, PreviewSection } from './types';

function Provenance({ p }: { p?: { data_class: string; source: string; as_of?: string | null; note?: string | null } | null }) {
  if (!p) return null;
  return (
    <Stack direction="row" spacing={1} alignItems="center" flexWrap="wrap" useFlexGap sx={{ mb: 0.75 }}>
      <DataClassBadge dataClass={p.data_class} compact />
      <Typography variant="caption" color="text.secondary">
        {p.source}
        {p.as_of ? ` · ${p.as_of}` : ''}
      </Typography>
    </Stack>
  );
}

function TableView({ s }: { s: Extract<PreviewSection, { type: 'table' }> }) {
  return (
    <Box>
      <Typography variant="subtitle2">{s.title}</Typography>
      <Provenance p={s.provenance} />
      {s.description && <Typography variant="caption" color="text.secondary" display="block" sx={{ mb: 0.5 }}>{s.description}</Typography>}
      {s.rows.length === 0 ? (
        <Typography variant="body2" color="text.secondary" sx={{ py: 1 }}>No rows.</Typography>
      ) : (
        <TableContainer component={Paper} variant="outlined" sx={{ maxHeight: 380 }}>
          <Table size="small" stickyHeader aria-label={s.title}>
            <TableHead>
              <TableRow>
                {s.columns.map((c) => (
                  <TableCell key={c.key} align={isNumericColumn(c) ? 'right' : 'left'} sx={{ whiteSpace: 'nowrap', fontWeight: 600 }}>
                    {c.label}
                  </TableCell>
                ))}
              </TableRow>
            </TableHead>
            <TableBody>
              {s.rows.map((r, i) => (
                <TableRow key={i} hover>
                  {s.columns.map((c) => (
                    <TableCell key={c.key} align={isNumericColumn(c) ? 'right' : 'left'} sx={{ whiteSpace: 'nowrap', maxWidth: 320, overflow: 'hidden', textOverflow: 'ellipsis' }} title={String(r[c.key] ?? '')}>
                      {formatCell(r[c.key], c.format)}
                    </TableCell>
                  ))}
                </TableRow>
              ))}
              {s.totals && (
                <TableRow sx={{ '& td': { fontWeight: 700, borderTop: 2, borderColor: 'divider' } }}>
                  {s.columns.map((c, i) => (
                    <TableCell key={c.key} align={isNumericColumn(c) ? 'right' : 'left'}>
                      {i === 0 && (s.totals![0] === null || s.totals![0] === undefined) ? 'Total' : formatCell(s.totals![i], c.format)}
                    </TableCell>
                  ))}
                </TableRow>
              )}
            </TableBody>
          </Table>
        </TableContainer>
      )}
      {s.truncated && (
        <Typography variant="caption" color="text.secondary">
          Showing the first {s.rows.length} of {s.total_rows} rows — the downloads contain every row.
        </Typography>
      )}
    </Box>
  );
}

function ChartView({ s }: { s: Extract<PreviewSection, { type: 'chart' }> }) {
  const option = useMemo(() => chartOption(s), [s]);
  const hasData = s.chart_type === 'sankey' ? !!s.sankey?.links?.length : s.series.some((x) => x.x.length > 0);
  return (
    <Card variant="outlined">
      <CardContent sx={{ pb: '12px !important' }}>
        <Typography variant="subtitle2">{s.title}</Typography>
        <Provenance p={s.provenance} />
        {hasData ? <EChart option={option} height={s.chart_type === 'hbar' ? Math.max(240, 28 * (s.series[0]?.x.length ?? 5) + 70) : 300} ariaLabel={s.title} /> : <Typography variant="body2" color="text.secondary">No data.</Typography>}
      </CardContent>
    </Card>
  );
}

/** Renders the JSON preview of a report exactly as the downloads will present it: key figures, tables, charts, method notes, provenance. */
export function PreviewView({ data }: { data: Preview }) {
  const charts = data.sections.filter((s): s is Extract<PreviewSection, { type: 'chart' }> => s.type === 'chart');
  const rest = data.sections.filter((s) => s.type !== 'chart');
  return (
    <Stack spacing={2} data-testid="report-preview">
      <Box>
        <Typography variant="h6">{data.title}</Typography>
        <Typography variant="body2" color="text.secondary">{data.subtitle}</Typography>
        <Stack direction="row" spacing={0.75} sx={{ mt: 0.75 }} flexWrap="wrap" useFlexGap alignItems="center">
          {data.data_classes.map((d) => <DataClassBadge key={d} dataClass={d} compact />)}
          <Chip size="small" variant="outlined" label={`computed in ${data.compute_ms} ms`} />
          <Chip size="small" variant="outlined" label={`${data.window.hours.toFixed(1)} h window`} />
        </Stack>
      </Box>
      {data.disclaimer && <Alert severity="info" variant="outlined">{data.disclaimer}</Alert>}
      {data.empty && <Alert severity="warning">No data was found for this scope and window — see the notes below. Figures shown as 0 or blank mean “nothing recorded”, not a measured zero.</Alert>}
      {rest.map((s, i) => {
        if (s.type === 'table') return <TableView key={`t${i}`} s={s} />;
        if (s.type === 'text')
          return (
            <Box key={`x${i}`}>
              <Typography variant="subtitle2">{s.title}</Typography>
              <Stack component="ul" sx={{ m: 0, pl: 2.5 }} spacing={0.5}>
                {s.paragraphs.map((p, j) => <Typography key={j} component="li" variant="body2" color="text.secondary">{p}</Typography>)}
              </Stack>
            </Box>
          );
        return null;
      })}
      {charts.length > 0 && (
        <Box sx={{ display: 'grid', gap: 2, gridTemplateColumns: { xs: '1fr', lg: 'repeat(2, minmax(0, 1fr))' } }}>
          {charts.map((c, i) => <ChartView key={i} s={c} />)}
        </Box>
      )}
    </Stack>
  );
}
