import { Box, Card, CardActionArea, Skeleton, Typography } from '@mui/material';
import ArrowUpwardIcon from '@mui/icons-material/ArrowUpward';
import ArrowDownwardIcon from '@mui/icons-material/ArrowDownward';
import ChevronRightIcon from '@mui/icons-material/ChevronRight';
import type { ElementType, ReactNode } from 'react';
import { Link as RouterLink } from 'react-router-dom';
import { STATUS_COLORS, type StatusLevel } from '@/lib/status';
import { DataClassBadge, type DataClass } from './DataClassBadge';

interface Props {
  label: string;
  /** null/undefined renders an em dash (no data) — never a made-up zero. */
  value: ReactNode | null | undefined;
  unit?: string;
  caption?: ReactNode;
  status?: StatusLevel;
  icon?: ElementType;
  dataClass?: DataClass;
  loading?: boolean;
  /** Drill-down route. Makes the whole card a link. */
  to?: string;
  onClick?: () => void;
  trend?: { delta: number; unit?: string; /** which direction is good */ goodWhen?: 'up' | 'down' };
}

/** Headline-number tile. Clickable cards (drill-down) expose a real link/button with an accessible name. */
export function StatCard({ label, value, unit, caption, status, icon: Icon, dataClass, loading, to, onClick, trend }: Props) {
  const clickable = Boolean(to || onClick);
  const accent = status ? STATUS_COLORS[status] : undefined;
  const body = (
    <Box sx={{ p: 2, display: 'flex', flexDirection: 'column', gap: 0.5, minHeight: 104, width: '100%', textAlign: 'left' }}>
      <Box sx={{ display: 'flex', alignItems: 'center', gap: 1 }}>
        {Icon && <Icon sx={{ fontSize: 18, color: 'text.secondary' }} />}
        <Typography variant="overline" color="text.secondary" sx={{ flex: 1, lineHeight: 1.4 }}>
          {label}
        </Typography>
        {dataClass && <DataClassBadge dataClass={dataClass} compact />}
        {clickable && <ChevronRightIcon sx={{ fontSize: 18, color: 'text.disabled' }} />}
      </Box>
      {loading ? (
        <Skeleton variant="text" width="60%" height={40} />
      ) : (
        <Box sx={{ display: 'flex', alignItems: 'baseline', gap: 0.75 }}>
          <Typography component="div" className="mono" sx={{ fontSize: '1.9rem', fontWeight: 600, lineHeight: 1.2 }}>
            {value === null || value === undefined || value === '' ? '—' : value}
          </Typography>
          {unit && value !== null && value !== undefined && (
            <Typography variant="body2" color="text.secondary">
              {unit}
            </Typography>
          )}
          {trend && Number.isFinite(trend.delta) && (
            <Box
              component="span"
              sx={{
                ml: 'auto',
                display: 'inline-flex',
                alignItems: 'center',
                fontSize: '0.78rem',
                fontWeight: 600,
                color:
                  trend.delta === 0 || !trend.goodWhen
                    ? 'text.secondary'
                    : (trend.delta > 0) === (trend.goodWhen === 'up')
                      ? STATUS_COLORS.normal
                      : STATUS_COLORS.critical,
              }}
            >
              {trend.delta > 0 ? <ArrowUpwardIcon sx={{ fontSize: 14 }} /> : trend.delta < 0 ? <ArrowDownwardIcon sx={{ fontSize: 14 }} /> : null}
              {Math.abs(trend.delta).toLocaleString(undefined, { maximumFractionDigits: 1 })}
              {trend.unit ?? ''}
            </Box>
          )}
        </Box>
      )}
      {caption && (
        <Typography variant="caption" color="text.secondary">
          {caption}
        </Typography>
      )}
    </Box>
  );

  return (
    <Card sx={{ position: 'relative', overflow: 'hidden' }}>
      {accent && <Box sx={{ position: 'absolute', left: 0, top: 0, bottom: 0, width: 4, backgroundColor: accent }} />}
      {clickable ? (
        <CardActionArea
          {...(to ? { component: RouterLink, to } : { onClick })}
          aria-label={`${label}: open details`}
          sx={{ pl: accent ? 0.5 : 0 }}
        >
          {body}
        </CardActionArea>
      ) : (
        <Box sx={{ pl: accent ? 0.5 : 0 }}>{body}</Box>
      )}
    </Card>
  );
}
