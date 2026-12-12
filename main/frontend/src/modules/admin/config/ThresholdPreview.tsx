import { Box, Chip, TextField, Typography } from '@mui/material';
import { useMemo, useState } from 'react';
import { StatusChip } from '@/components/StatusChip';
import { STATUS_COLORS, STATUS_LABELS, type StatusLevel } from '@/lib/status';
import { fontMono } from '@/theme/theme';
import { axisPct, sampleBands, type PreviewDef } from '../lib/bands';

const fmt = (v: number, decimals: number) => String(Number(v.toFixed(decimals)));

/** Colour key for the shell's status semantics (read-only, shared by GIS / SLD / RMS / load-flow). */
export function ColourKey() {
  const levels: StatusLevel[] = ['normal', 'warning', 'high', 'critical', 'nocomms', 'deenergised'];
  return (
    <Box sx={{ display: 'flex', gap: 1, flexWrap: 'wrap', alignItems: 'center' }}>
      <Typography variant="caption" color="text.secondary" sx={{ mr: 0.5 }}>
        Colour semantics
      </Typography>
      {levels.map((l) => (
        <Chip
          key={l} size="small" variant="outlined" label={STATUS_LABELS[l]}
          icon={<Box component="span" sx={{ width: 10, height: 10, borderRadius: '2px', bgcolor: STATUS_COLORS[l], ml: '8px !important' }} />}
        />
      ))}
    </Box>
  );
}

/**
 * Live colour preview for one quantity. The strip is produced by sampling the shell's classification function with the
 * DRAFT thresholds (see lib/bands.ts), so it always matches what the maps and diagrams will show after saving.
 */
export function BandPreview({ def, invalid }: { def: PreviewDef; invalid?: boolean }) {
  const bands = useMemo(() => sampleBands(def.classify, def.min, def.max), [def]);
  const [probe, setProbe] = useState('');
  const probeNum = probe.trim() === '' ? null : Number(probe);
  const probeLevel: StatusLevel | null = probeNum !== null && Number.isFinite(probeNum) ? def.classify(probeNum) : null;
  const unit = def.unit ? ` ${def.unit}` : '';
  const levelsPresent = [...new Set(bands.map((b) => b.level))];
  const summary = bands.map((b) => `${STATUS_LABELS[b.level]} ${fmt(b.from, def.decimals)} to ${fmt(b.to, def.decimals)}${unit}`).join('; ');

  return (
    <Box sx={{ minWidth: 0 }} data-preview={def.id}>
      <Box sx={{ display: 'flex', alignItems: 'baseline', gap: 1, mb: 0.75 }}>
        <Typography variant="overline" color="text.secondary">
          Live preview
        </Typography>
        {invalid && <Chip size="small" color="warning" variant="outlined" label="check ordering" sx={{ height: 18, fontSize: '0.62rem' }} />}
      </Box>

      <Box role="img" aria-label={`${def.title} colour bands: ${summary}`} sx={{ position: 'relative', pb: 4 }}>
        <Box sx={{ display: 'flex', height: 26, borderRadius: 1, overflow: 'hidden', border: 1, borderColor: 'divider' }}>
          {bands.map((b, i) => (
            <Box
              key={`${b.level}-${i}`}
              title={`${STATUS_LABELS[b.level]}: ${fmt(b.from, def.decimals)} – ${fmt(b.to, def.decimals)}${unit}`}
              sx={{ width: `${((b.to - b.from) / (def.max - def.min)) * 100}%`, bgcolor: b.color, transition: 'width 120ms ease' }}
            />
          ))}
        </Box>
        {def.edges.map((e, i) => (
          <Box key={e.key} sx={{ position: 'absolute', left: `${axisPct(e.value, def.min, def.max)}%`, top: 0, transform: 'translateX(-50%)', pointerEvents: 'none' }}>
            <Box sx={{ width: 2, height: 26, bgcolor: 'text.primary', opacity: 0.7, mx: 'auto' }} />
            <Typography variant="caption" sx={{ display: 'block', fontFamily: fontMono, fontSize: '0.66rem', textAlign: 'center', mt: i % 2 ? 1.6 : 0.1, whiteSpace: 'nowrap', color: 'text.primary' }}>
              {fmt(e.value, def.decimals)}
            </Typography>
          </Box>
        ))}
        {probeNum !== null && Number.isFinite(probeNum) && (
          <Box sx={{ position: 'absolute', left: `${axisPct(probeNum, def.min, def.max)}%`, top: -5, transform: 'translateX(-50%)', pointerEvents: 'none' }}>
            <Box sx={{ width: 0, height: 0, borderLeft: '5px solid transparent', borderRight: '5px solid transparent', borderTop: '7px solid', borderTopColor: 'primary.main', mx: 'auto' }} />
          </Box>
        )}
      </Box>

      <Box sx={{ display: 'flex', flexWrap: 'wrap', gap: 0.75, mb: 1 }}>
        {levelsPresent.map((l) => {
          const b = bands.filter((x) => x.level === l);
          const text = b.map((x) => `${fmt(x.from, def.decimals)}–${fmt(x.to, def.decimals)}`).join(' · ');
          return (
            <Box key={l} sx={{ display: 'inline-flex', alignItems: 'center', gap: 0.75 }}>
              <StatusChip level={l} label={STATUS_LABELS[l]} />
              <Typography variant="caption" className="mono" color="text.secondary">
                {text}
                {unit}
              </Typography>
            </Box>
          );
        })}
      </Box>

      <Box sx={{ display: 'flex', alignItems: 'center', gap: 1, mt: 1.75 }}>
        <TextField
          label="Try a value" value={probe} onChange={(e) => setProbe(e.target.value)} sx={{ width: 140 }}
          slotProps={{ htmlInput: { inputMode: 'decimal', 'aria-label': `Try a ${def.title} value`, className: 'mono' } }}
        />
        {probeLevel && (
          <Box sx={{ display: 'inline-flex', alignItems: 'center', gap: 0.75 }} aria-live="polite">
            <Box sx={{ width: 14, height: 14, borderRadius: '3px', bgcolor: STATUS_COLORS[probeLevel] }} />
            <StatusChip level={probeLevel} label={STATUS_LABELS[probeLevel]} />
          </Box>
        )}
      </Box>
    </Box>
  );
}
