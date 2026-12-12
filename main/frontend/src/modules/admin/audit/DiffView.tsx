import { Box, Chip, Table, TableBody, TableCell, TableHead, TableRow, ToggleButton, ToggleButtonGroup, Typography } from '@mui/material';
import { alpha } from '@mui/material/styles';
import { useMemo, useState } from 'react';
import { JsonViewer } from '@/components/JsonViewer';
import { STATUS_COLORS } from '@/lib/status';
import { fontMono } from '@/theme/theme';
import { diffJson, formatDiffValue, summarizeDiff, type DiffKind } from '../lib/diff';

const KIND_STYLE: Record<DiffKind, { color: string; label: string; sign: string }> = {
  added: { color: STATUS_COLORS.normal, label: 'added', sign: '+' },
  removed: { color: STATUS_COLORS.critical, label: 'removed', sign: '−' },
  changed: { color: STATUS_COLORS.warning, label: 'changed', sign: '~' },
};

interface Props {
  before: unknown;
  after: unknown;
}

/** Before/after viewer: a flat change table (default) or the two documents side by side as collapsible JSON. */
export function DiffView({ before, after }: Props) {
  const [mode, setMode] = useState<'changes' | 'side'>('changes');
  const entries = useMemo(() => diffJson(before, after), [before, after]);
  const summary = useMemo(() => summarizeDiff(entries), [entries]);
  const none = before === null || before === undefined;
  const gone = after === null || after === undefined;

  if (none && gone) {
    return (
      <Typography variant="body2" color="text.secondary">
        This event carries no before/after snapshot.
      </Typography>
    );
  }

  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 1.5, minWidth: 0 }}>
      <Box sx={{ display: 'flex', alignItems: 'center', gap: 1, flexWrap: 'wrap' }}>
        <ToggleButtonGroup size="small" exclusive value={mode} onChange={(_, v) => v && setMode(v)} aria-label="Diff view">
          <ToggleButton value="changes" sx={{ textTransform: 'none' }}>
            Changes
          </ToggleButton>
          <ToggleButton value="side" sx={{ textTransform: 'none' }}>
            Side by side
          </ToggleButton>
        </ToggleButtonGroup>
        <Box sx={{ flex: 1 }} />
        {(['added', 'removed', 'changed'] as DiffKind[]).map((k) => (
          <Chip
            key={k} size="small" variant="outlined" label={`${summary[k]} ${KIND_STYLE[k].label}`}
            sx={{ borderColor: alpha(KIND_STYLE[k].color, 0.6), opacity: summary[k] ? 1 : 0.5 }}
          />
        ))}
      </Box>

      {mode === 'changes' ? (
        entries.length === 0 ? (
          <Typography variant="body2" color="text.secondary">
            Before and after are identical.
          </Typography>
        ) : (
          <Box sx={{ overflowX: 'auto', border: 1, borderColor: 'divider', borderRadius: 1 }}>
            <Table size="small" aria-label="Changes" sx={{ minWidth: 420 }}>
              <TableHead>
                <TableRow>
                  <TableCell sx={{ width: 28 }} />
                  <TableCell>Field</TableCell>
                  <TableCell>Before</TableCell>
                  <TableCell>After</TableCell>
                </TableRow>
              </TableHead>
              <TableBody>
                {entries.map((e, i) => {
                  const s = KIND_STYLE[e.kind];
                  return (
                    <TableRow key={`${e.path}-${i}`} sx={{ backgroundColor: alpha(s.color, 0.09) }} data-kind={e.kind}>
                      <TableCell sx={{ color: s.color, fontFamily: fontMono, fontWeight: 700, px: 1 }} aria-label={s.label}>
                        {s.sign}
                      </TableCell>
                      <TableCell sx={{ fontFamily: fontMono, fontSize: '0.74rem', wordBreak: 'break-all' }}>
                        {e.path}
                        {e.item ? <Box component="span" sx={{ color: 'text.disabled' }}> [item]</Box> : null}
                      </TableCell>
                      <TableCell sx={{ fontFamily: fontMono, fontSize: '0.74rem', wordBreak: 'break-word', color: e.kind === 'added' ? 'text.disabled' : 'text.primary', textDecoration: e.kind === 'changed' ? 'line-through' : undefined }}>
                        {e.kind === 'added' ? '—' : formatDiffValue(e.before, 120)}
                      </TableCell>
                      <TableCell sx={{ fontFamily: fontMono, fontSize: '0.74rem', wordBreak: 'break-word', color: e.kind === 'removed' ? 'text.disabled' : 'text.primary', fontWeight: e.kind === 'removed' ? 400 : 600 }}>
                        {e.kind === 'removed' ? '—' : formatDiffValue(e.after, 120)}
                      </TableCell>
                    </TableRow>
                  );
                })}
              </TableBody>
            </Table>
          </Box>
        )
      ) : (
        <Box sx={{ display: 'grid', gridTemplateColumns: { xs: '1fr', md: '1fr 1fr' }, gap: 1.5 }}>
          <Box sx={{ minWidth: 0 }}>
            <Typography variant="overline" color="text.secondary">
              Before
            </Typography>
            {none ? <Typography variant="body2" color="text.secondary">Nothing existed before.</Typography> : <JsonViewer data={before} defaultExpandDepth={2} maxHeight={360} />}
          </Box>
          <Box sx={{ minWidth: 0 }}>
            <Typography variant="overline" color="text.secondary">
              After
            </Typography>
            {gone ? <Typography variant="body2" color="text.secondary">Nothing remains after.</Typography> : <JsonViewer data={after} defaultExpandDepth={2} maxHeight={360} />}
          </Box>
        </Box>
      )}
    </Box>
  );
}
