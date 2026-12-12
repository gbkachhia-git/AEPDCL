import { Box } from '@mui/material';
import { DataGrid as MuiDataGrid, type GridColDef, type GridRowParams, type GridSortModel, type GridValidRowModel } from '@mui/x-data-grid';
import { useState } from 'react';
import { usePagedQuery } from '@/hooks/useApi';
import { EmptyState, ErrorState } from './States';

export interface DataGridProps<R extends GridValidRowModel> {
  columns: GridColDef<R>[];
  rows: R[];
  /** Total rows on the server (drives the pager). */
  rowCount: number;
  loading?: boolean;
  /** 0-based page index. */
  page: number;
  pageSize: number;
  onPageChange: (page: number) => void;
  onPageSizeChange: (size: number) => void;
  sort?: { field: string; dir: 'asc' | 'desc' } | null;
  onSortChange?: (s: { field: string; dir: 'asc' | 'desc' } | null) => void;
  getRowId?: (row: R) => string | number;
  onRowClick?: (row: R) => void;
  pageSizeOptions?: number[];
  height?: number | string;
  emptyMessage?: string;
}

const defaultId = (row: any) => row.id ?? row.asset_id ?? row.alert_id ?? row.key;

/** Controlled, server-paged / server-sorted grid (compact density, themed). */
export function DataGrid<R extends GridValidRowModel>({
  columns, rows, rowCount, loading, page, pageSize, onPageChange, onPageSizeChange, sort, onSortChange,
  getRowId = defaultId, onRowClick, pageSizeOptions = [10, 25, 50, 100], height = 520, emptyMessage = 'No records match the current filters.',
}: DataGridProps<R>) {
  const sortModel: GridSortModel = sort ? [{ field: sort.field, sort: sort.dir }] : [];
  return (
    <Box sx={{ height, width: '100%' }}>
      <MuiDataGrid<R>
        columns={columns}
        rows={rows}
        rowCount={rowCount}
        loading={loading}
        getRowId={getRowId}
        density="compact"
        disableRowSelectionOnClick
        disableColumnFilter
        paginationMode="server"
        sortingMode="server"
        pageSizeOptions={pageSizeOptions}
        paginationModel={{ page, pageSize }}
        onPaginationModelChange={(m) => {
          if (m.pageSize !== pageSize) onPageSizeChange(m.pageSize);
          else if (m.page !== page) onPageChange(m.page);
        }}
        sortModel={sortModel}
        onSortModelChange={(m) => onSortChange?.(m[0]?.sort ? { field: m[0].field, dir: m[0].sort } : null)}
        onRowClick={onRowClick ? (p: GridRowParams<R>) => onRowClick(p.row) : undefined}
        slots={{ noRowsOverlay: () => <EmptyState title="No data" description={emptyMessage} /> }}
        sx={{
          border: 1,
          borderColor: 'divider',
          '& .MuiDataGrid-columnHeaders': { backgroundColor: 'background.default', borderColor: 'divider' },
          '& .MuiDataGrid-cell, & .MuiDataGrid-footerContainer': { borderColor: 'divider' },
          '& .MuiDataGrid-row:hover': { backgroundColor: 'action.hover' },
          ...(onRowClick ? { '& .MuiDataGrid-row': { cursor: 'pointer' } } : {}),
        }}
      />
    </Box>
  );
}

interface ServerDataGridProps<R extends GridValidRowModel>
  extends Omit<DataGridProps<R>, 'rows' | 'rowCount' | 'loading' | 'page' | 'pageSize' | 'onPageChange' | 'onPageSizeChange' | 'sort' | 'onSortChange'> {
  /** List endpoint returning `{items,total,page,page_size}`. */
  endpoint: string;
  /** Extra query params (filters). Changing them resets to page 0. */
  params?: Record<string, unknown>;
  defaultPageSize?: number;
  defaultSort?: { field: string; dir: 'asc' | 'desc' } | null;
  refetchIntervalMs?: number;
}

/** Self-fetching variant: owns paging/sort state and talks to a paged list endpoint (`page`, `page_size`, `sort=[-]field`). */
export function ServerDataGrid<R extends GridValidRowModel>({ endpoint, params, defaultPageSize = 25, defaultSort = null, refetchIntervalMs, ...rest }: ServerDataGridProps<R>) {
  const [page, setPage] = useState(0);
  const [pageSize, setPageSize] = useState(defaultPageSize);
  const [sort, setSort] = useState(defaultSort);
  const paramsKey = JSON.stringify(params ?? {});
  const [lastKey, setLastKey] = useState(paramsKey);
  if (lastKey !== paramsKey) {
    setLastKey(paramsKey);
    setPage(0);
  }
  const q = usePagedQuery<R>(endpoint, { page, pageSize, sort, params }, { refetchInterval: refetchIntervalMs });
  if (q.isError && !q.data) return <ErrorState error={q.error} onRetry={() => q.refetch()} />;
  return (
    <DataGrid<R>
      {...rest}
      rows={q.data?.items ?? []}
      rowCount={q.data?.total ?? 0}
      loading={q.isFetching}
      page={page}
      pageSize={pageSize}
      onPageChange={setPage}
      onPageSizeChange={(s) => {
        setPageSize(s);
        setPage(0);
      }}
      sort={sort}
      onSortChange={(s) => {
        setSort(s);
        setPage(0);
      }}
    />
  );
}
