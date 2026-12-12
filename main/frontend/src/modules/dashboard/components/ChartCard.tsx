import { Box, Card, CardContent, Skeleton, Typography } from '@mui/material';
import type { ReactNode } from 'react';
import { DataClassBadge, EmptyState, type DataClass } from '@/components';

interface Props {
  title: string;
  subtitle?: ReactNode;
  dataClass?: DataClass;
  loading?: boolean;
  /** true → show the empty state instead of children */
  empty?: boolean;
  emptyText?: string;
  actions?: ReactNode;
  children: ReactNode;
  minHeight?: number;
}

export function ChartCard({ title, subtitle, dataClass, loading, empty, emptyText, actions, children, minHeight = 300 }: Props) {
  return (
    <Card sx={{ height: '100%' }}>
      <CardContent sx={{ display: 'flex', flexDirection: 'column', gap: 1, height: '100%' }}>
        <Box sx={{ display: 'flex', alignItems: 'flex-start', gap: 1 }}>
          <Box sx={{ flex: 1, minWidth: 0 }}>
            <Typography variant="subtitle1" sx={{ fontWeight: 600 }}>
              {title}
            </Typography>
            {subtitle && (
              <Typography variant="caption" color="text.secondary">
                {subtitle}
              </Typography>
            )}
          </Box>
          {dataClass && <DataClassBadge dataClass={dataClass} compact />}
          {actions}
        </Box>
        <Box sx={{ flex: 1, minHeight }}>
          {loading ? <Skeleton variant="rounded" height={minHeight} /> : empty ? <EmptyState title="No data in this range" description={emptyText} /> : children}
        </Box>
      </CardContent>
    </Card>
  );
}
