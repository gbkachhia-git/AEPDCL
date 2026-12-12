import { Box, Stack, Table, TableBody, TableCell, TableContainer, TableHead, TablePagination, TableRow, ToggleButton, ToggleButtonGroup, Tooltip, Typography } from '@mui/material';
import BarChartIcon from '@mui/icons-material/BarChart';
import ShowChartIcon from '@mui/icons-material/ShowChart';
import PieChartIcon from '@mui/icons-material/PieChart';
import TableRowsIcon from '@mui/icons-material/TableRows';
import { useEffect, useMemo, useState, type ElementType } from 'react';
import { EChart } from '@/components/EChart';
import { availableTypes, buildChart } from './chart';
import { columnHeader, formatCell } from './format';
import type { CellValue, ChartDesc, ChartType, ColumnMeta } from './types';

const ICONS: Record<ChartType, { icon: ElementType; label: string }> = {
  bar: { icon: BarChartIcon, label: 'Bar chart' },
  line: { icon: ShowChartIcon, label: 'Line chart' },
  pie: { icon: PieChartIcon, label: 'Pie chart' },
  table: { icon: TableRowsIcon, label: 'Table only' },
};

interface Props {
  title?: string | null;
  columns: ColumnMeta[];
  rows: CellValue[][];
  chart: ChartDesc | null;
  /** Called when the user switches the chart type (so the page can remember it for the next turn). */
  onChartType?: (t: ChartType) => void;
  height?: number;
}

/** Chart (switchable bar / line / pie) above a paged data table. Pure presentation — no data fetching. */
export function ResultView({ title, columns, rows, chart, onChartType, height = 320 }: Props) {
  const types = useMemo(() => availableTypes(chart, rows), [chart, rows]);
  const [type, setType] = useState<ChartType>(chart?.type ?? 'table');
  useEffect(() => setType(chart?.type ?? 'table'), [chart?.type, chart?.x, rows]);
  const built = useMemo(() => (chart && type !== 'table' ? buildChart(chart, columns, rows, type, title ?? undefined) : null), [chart, columns, rows, type, title]);
  const [page, setPage] = useState(0);
  const [pageSize, setPageSize] = useState(10);
  useEffect(() => setPage(0), [rows]);
  const visible = rows.slice(page * pageSize, page * pageSize + pageSize);

  return (
    <Stack spacing={1.5}>
      {types.length > 1 && (
        <Stack direction="row" justifyContent="flex-end">
          <ToggleButtonGroup size="small" exclusive value={type} onChange={(_e, v: ChartType | null) => { if (v) { setType(v); onChartType?.(v); } }} aria-label="Chart type">
            {types.map((t) => {
              const I = ICONS[t].icon;
              return (
                <ToggleButton key={t} value={t} aria-label={ICONS[t].label} sx={{ px: 1.25 }}>
                  <Tooltip title={ICONS[t].label} describeChild>
                    <I fontSize="small" />
                  </Tooltip>
                </ToggleButton>
              );
            })}
          </ToggleButtonGroup>
        </Stack>
      )}
      {built && <EChart option={built.option as never} height={height} notMerge ariaLabel={title ?? 'Query result chart'} />}
      <TableContainer sx={{ maxHeight: 360, border: 1, borderColor: 'divider', borderRadius: 1 }}>
        <Table size="small" stickyHeader>
          <TableHead>
            <TableRow>
              {columns.map((c) => (
                <TableCell key={c.name} align={c.kind === 'number' ? 'right' : 'left'} sx={{ whiteSpace: 'nowrap', fontWeight: 600 }}>
                  {columnHeader(c)}
                </TableCell>
              ))}
            </TableRow>
          </TableHead>
          <TableBody>
            {visible.map((r, i) => (
              <TableRow key={page * pageSize + i} hover>
                {r.map((v, j) => (
                  <TableCell key={j} align={columns[j]?.kind === 'number' ? 'right' : 'left'} className={columns[j]?.kind === 'number' || columns[j]?.name === 'asset_id' ? 'mono' : undefined} sx={{ whiteSpace: 'nowrap' }}>
                    {formatCell(v, columns[j])}
                  </TableCell>
                ))}
              </TableRow>
            ))}
            {rows.length === 0 && (
              <TableRow>
                <TableCell colSpan={Math.max(columns.length, 1)}>
                  <Typography variant="body2" color="text.secondary" sx={{ py: 1 }}>No rows.</Typography>
                </TableCell>
              </TableRow>
            )}
          </TableBody>
        </Table>
      </TableContainer>
      {rows.length > 10 && (
        <Box>
          <TablePagination component="div" count={rows.length} page={page} onPageChange={(_e, p) => setPage(p)} rowsPerPage={pageSize} onRowsPerPageChange={(e) => { setPageSize(+e.target.value); setPage(0); }} rowsPerPageOptions={[10, 25, 50, 100]} />
        </Box>
      )}
    </Stack>
  );
}
