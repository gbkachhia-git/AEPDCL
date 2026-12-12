import { Box, Card, CardContent, Link, Table, TableBody, TableCell, TableHead, TableRow, Typography } from '@mui/material';
import type { ReactNode } from 'react';
import { Link as RouterLink } from 'react-router-dom';
import CheckCircleOutlineIcon from '@mui/icons-material/CheckCircleOutline';
import { AssetLink, StatusChip } from '@/components';
import type { StatusLevel } from '@/lib/status';
import { isRegistered } from '@/modules/registry';
import { resolveDrilldown } from '../helpers';
import type { AssetRow, Drilldown } from '../types';

export interface Col {
  key: string;
  label: string;
  align?: 'left' | 'right';
  render?: (r: AssetRow) => ReactNode;
}

interface Props {
  title: string;
  rows: AssetRow[];
  total: number;
  cols: Col[];
  viewAll?: Drilldown | null;
  emptyText: string;
  loading?: boolean;
}

/** Compact top-N table with a count badge and a drill-down "view all" link (only when the target page exists). */
export function TopList({ title, rows, total, cols, viewAll, emptyText }: Props) {
  const href = resolveDrilldown(viewAll, isRegistered);
  return (
    <Card sx={{ height: '100%' }}>
      <CardContent>
        <Box sx={{ display: 'flex', alignItems: 'center', gap: 1, mb: 1 }}>
          <Typography variant="subtitle1" sx={{ fontWeight: 600, flex: 1 }}>
            {title}
          </Typography>
          <Typography variant="caption" color="text.secondary" className="mono">
            {total.toLocaleString()} total
          </Typography>
          {href && (
            <Link component={RouterLink} to={href} variant="caption" underline="hover">
              View all
            </Link>
          )}
        </Box>
        {rows.length === 0 ? (
          <Box sx={{ display: 'flex', alignItems: 'center', gap: 1, py: 1.5, color: 'text.secondary' }}>
            <CheckCircleOutlineIcon sx={{ fontSize: 20, color: 'success.main' }} />
            <Typography variant="body2">{emptyText}</Typography>
          </Box>
        ) : (
          <Box sx={{ overflowX: 'auto' }}>
            <Table size="small" aria-label={title}>
              <TableHead>
                <TableRow>
                  <TableCell>Asset</TableCell>
                  {cols.map((c) => (
                    <TableCell key={c.key} align={c.align ?? 'left'}>
                      {c.label}
                    </TableCell>
                  ))}
                </TableRow>
              </TableHead>
              <TableBody>
                {rows.map((r) => (
                  <TableRow key={`${r.asset_id}-${r.kind ?? ''}`} hover>
                    <TableCell sx={{ whiteSpace: 'nowrap' }}>
                      <AssetLink asset={r} />
                    </TableCell>
                    {cols.map((c) => (
                      <TableCell key={c.key} align={c.align ?? 'left'} className={c.align === 'right' ? 'mono' : undefined}>
                        {c.render ? c.render(r) : String((r as any)[c.key] ?? '—')}
                      </TableCell>
                    ))}
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </Box>
        )}
      </CardContent>
    </Card>
  );
}

export const levelChip = (level: StatusLevel, label: string) => <StatusChip level={level} label={label} />;
