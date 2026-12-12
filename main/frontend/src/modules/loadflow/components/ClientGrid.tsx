import { Box } from '@mui/material';
import {
  DataGrid as MuiDataGrid, GridToolbarContainer, GridToolbarExport, GridToolbarQuickFilter,
  type GridColDef, type GridRowParams, type GridSortModel, type GridValidRowModel,
} from '@mui/x-data-grid';
import { EmptyState } from '@/components/States';
import { StatusChip } from '@/components/StatusChip';
import { fmt, levelToStatus } from '../helpers';
import { STATUS_LABELS } from '@/lib/status';

function Toolbar() {
  return (
    <GridToolbarContainer sx={{ px: 1, pt: 0.5, justifyContent: 'space-between' }}>
      <GridToolbarQuickFilter debounceMs={200} />
      <GridToolbarExport csvOptions={{ utf8WithBom: true }} printOptions={{ disableToolbarButton: true }} />
    </GridToolbarContainer>
  );
}

interface Props<R extends GridValidRowModel> {
  rows: R[];
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  columns: GridColDef<any>[];
  getRowId: (r: R) => string | number;
  height?: number | string;
  initialSort?: GridSortModel;
  pageSize?: number;
  loading?: boolean;
  onRowClick?: (r: R) => void;
  empty?: string;
}

/** Client-paged/sorted/filterable table with CSV export — used for the engineering result tables. */
export function ClientGrid<R extends GridValidRowModel>({ rows, columns, getRowId, height = 420, initialSort, pageSize = 25, loading, onRowClick, empty = 'No rows.' }: Props<R>) {
  return (
    <Box sx={{ height, width: '100%' }}>
      <MuiDataGrid<R>
        rows={rows}
        columns={columns}
        getRowId={getRowId}
        loading={loading}
        density="compact"
        disableRowSelectionOnClick
        disableColumnMenu
        slots={{ toolbar: Toolbar, noRowsOverlay: () => <EmptyState title="No data" description={empty} /> }}
        initialState={{ pagination: { paginationModel: { pageSize } }, sorting: initialSort ? { sortModel: initialSort } : undefined }}
        pageSizeOptions={[10, 25, 50, 100]}
        onRowClick={onRowClick ? (p: GridRowParams<R>) => onRowClick(p.row) : undefined}
        sx={{
          border: 1, borderColor: 'divider',
          '& .MuiDataGrid-columnHeaders': { backgroundColor: 'background.default', borderColor: 'divider' },
          '& .MuiDataGrid-cell, & .MuiDataGrid-footerContainer': { borderColor: 'divider' },
          '& .MuiDataGrid-row:hover': { backgroundColor: 'action.hover' },
          ...(onRowClick ? { '& .MuiDataGrid-row': { cursor: 'pointer' } } : {}),
        }}
      />
    </Box>
  );
}

/** Numeric column renderer: fixed digits, `–` for null. */
// eslint-disable-next-line @typescript-eslint/no-explicit-any
export const numCol = (field: string, headerName: string, digits = 3, width = 100): GridColDef<any> => ({
  field, headerName, width, type: 'number', align: 'right', headerAlign: 'right',
  valueFormatter: (v: number | null) => fmt(v, digits),
});

/** Level chip column (colour never the only signal — the label is shown). */
// eslint-disable-next-line @typescript-eslint/no-explicit-any
export const levelCol = (field = 'level', headerName = 'Level', width = 130): GridColDef<any> => ({
  field, headerName, width,
  renderCell: (p) => {
    const lv = levelToStatus(String(p.value));
    return <StatusChip level={lv} label={STATUS_LABELS[lv]} />;
  },
  sortComparator: (a, b) => String(a).localeCompare(String(b)),
});
