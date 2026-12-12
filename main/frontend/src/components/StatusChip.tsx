import { Box, Chip, type ChipProps } from '@mui/material';
import { alpha } from '@mui/material/styles';
import type { ReactNode } from 'react';
import { STATUS_COLORS, STATUS_LABELS, severityToLevel, type StatusLevel } from '@/lib/status';
import { STATUS_TEXT } from '@/theme/tokens';
import { useUi } from '@/stores/ui';

interface Props extends Omit<ChipProps, 'label' | 'color' | 'icon'> {
  /** Operational level (normal/warning/high/critical/nocomms/deenergised). */
  level?: StatusLevel;
  /** Alert/event severity string; mapped to a level when `level` is not given. */
  severity?: string | null;
  label?: ReactNode;
  dot?: boolean;
}

/** Colour-coded status pill. Colour is never the only signal: the label text is always shown. */
export function StatusChip({ level, severity, label, dot = true, sx, ...rest }: Props) {
  const mode = useUi((s) => s.mode);
  const lv: StatusLevel = level ?? severityToLevel(severity);
  const base = STATUS_COLORS[lv];
  return (
    <Chip
      {...rest}
      label={label ?? (severity ? String(severity).toUpperCase() : STATUS_LABELS[lv])}
      icon={
        dot ? (
          <Box component="span" sx={{ width: 8, height: 8, borderRadius: '50%', backgroundColor: base, ml: '8px !important', mr: '-2px !important', flexShrink: 0 }} />
        ) : undefined
      }
      sx={{
        backgroundColor: alpha(base, 0.15),
        color: STATUS_TEXT[mode][lv],
        border: `1px solid ${alpha(base, 0.4)}`,
        fontSize: '0.72rem',
        height: 22,
        ...sx,
      }}
    />
  );
}
