import {
  Autocomplete, Box, Button, Chip, FormControl, FormControlLabel, IconButton, InputAdornment, InputLabel, ListItemText, Menu, MenuItem, Paper, Select, Switch, TextField, Tooltip, Typography,
} from '@mui/material';
import type { GridColDef } from '@mui/x-data-grid';
import FileDownloadOutlinedIcon from '@mui/icons-material/FileDownloadOutlined';
import FilterAltOffOutlinedIcon from '@mui/icons-material/FilterAltOffOutlined';
import RefreshIcon from '@mui/icons-material/Refresh';
import SearchIcon from '@mui/icons-material/Search';
import ArrowDropDownIcon from '@mui/icons-material/ArrowDropDown';
import { useEffect, useMemo, useRef, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { DataGrid } from '@/components/DataGrid';
import { ErrorState } from '@/components/States';
import { StatusChip } from '@/components/StatusChip';
import { useApiQuery, usePagedQuery } from '@/hooks/useApi';
import { errorMessage } from '@/lib/http';
import { rangeLabel, useTimeRange } from '@/stores/timeRange';
import { downloadFile, type AuditFacets, type AuditRow } from '../api';
import { AdminPage, formatDateTime } from '../components/AdminPage';
import { useToast } from '../components/toast';
import { useDebounced, useNow } from '../hooks';
import {
  EMPTY_AUDIT_FILTERS, auditQueryParams, countActiveFilters, describeAction, entityLabel, filtersFromParams, filtersToParams, outcomeLevel, windowParams,
  type AuditFilterState,
} from '../lib/audit';
import { diffJson, summarizeDiff } from '../lib/diff';
import { AuditDetailDrawer } from './AuditDetailDrawer';

const LIVE_MS = 5000;
const OUTCOMES = ['success', 'failure', 'denied'];
type ExportFormat = 'csv' | 'xlsx' | 'json';

function LiveDot({ on }: { on: boolean }) {
  return (
    <Box
      component="span" aria-hidden
      sx={{
        width: 8, height: 8, borderRadius: '50%', display: 'inline-block', mr: 0.75,
        bgcolor: on ? 'success.main' : 'text.disabled',
        animation: on ? 'auditpulse 1.6s ease-in-out infinite' : 'none',
        '@keyframes auditpulse': { '0%,100%': { opacity: 1 }, '50%': { opacity: 0.35 } },
      }}
    />
  );
}

/** `/admin/audit` — filterable, live-refreshing audit trail with a before/after diff drawer and server-side export. */
export default function AuditPage() {
  return (
    <AdminPage title="Audit log" subtitle="Append-only record of who did what, when and from where. Logins, administration, configuration and approvals.">
      <AuditBody />
    </AdminPage>
  );
}

function AuditBody() {
  const toast = useToast();
  const [sp, setSp] = useSearchParams();
  const initial = useMemo(() => filtersFromParams(sp), []); // eslint-disable-line react-hooks/exhaustive-deps
  const [filters, setFilters] = useState<AuditFilterState>(initial);
  // a deep link (e.g. from the config history) wants that entity's whole history, not just the last 24 h
  const [limitToRange, setLimitToRange] = useState(countActiveFilters(initial) === 0);
  const [live, setLive] = useState(false);
  const [page, setPage] = useState(0);
  const [pageSize, setPageSize] = useState(25);
  // a snapshot (not just an id) so the drawer survives live refreshes that push the row off the current page
  const [selectedRow, setSelectedRow] = useState<AuditRow | null>(null);
  const [exportAnchor, setExportAnchor] = useState<HTMLElement | null>(null);
  const [exporting, setExporting] = useState(false);

  const range = useTimeRange();
  const relative = range.range !== 'custom';
  const now = useNow(limitToRange && relative ? 30_000 : null);
  const timeWindow = useMemo(
    () => (limitToRange ? windowParams({ range: range.range, from: range.from, to: range.to }, now) : null),
    [limitToRange, range.range, range.from, range.to, now],
  );

  const debounced = useDebounced(filters, 350);
  const params = useMemo(() => auditQueryParams(debounced, timeWindow), [debounced, timeWindow]);
  const paramsKey = JSON.stringify(params);

  // keep the URL in step with the filters (shareable / survives reload)
  useEffect(() => {
    setSp(filtersToParams(debounced), { replace: true });
  }, [debounced, setSp]);
  useEffect(() => setPage(0), [paramsKey]);

  const facets = useApiQuery<AuditFacets>('/admin/audit/actions', undefined, { staleTime: 30_000 });
  const audit = usePagedQuery<AuditRow>('/admin/audit', { page, pageSize, params }, { refetchInterval: live ? LIVE_MS : false, refetchIntervalInBackground: false });
  const rows = audit.data?.items ?? [];

  // "new" marker for events that arrived since the previous fetch while live
  const maxSeen = useRef<number>(0);
  const [newAfter, setNewAfter] = useState<number>(Number.MAX_SAFE_INTEGER);
  useEffect(() => {
    if (!audit.data) return;
    const max = rows.reduce((m, r) => Math.max(m, r.id), 0);
    if (live && maxSeen.current > 0 && max > maxSeen.current && page === 0) setNewAfter(maxSeen.current);
    else if (!live) setNewAfter(Number.MAX_SAFE_INTEGER);
    if (page === 0) maxSeen.current = Math.max(maxSeen.current, max);
  }, [audit.data]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (live) setPage(0);
  }, [live]);

  const tick = useNow(1000);
  const updatedAgo = audit.dataUpdatedAt ? Math.max(0, Math.round((tick - audit.dataUpdatedAt) / 1000)) : null;

  const set = <K extends keyof AuditFilterState>(k: K, v: string) => setFilters((f) => ({ ...f, [k]: v }));
  const active = countActiveFilters(filters);
  const selectedIndex = selectedRow ? rows.findIndex((r) => r.id === selectedRow.id) : -1;

  const columns = useMemo<GridColDef<AuditRow>[]>(
    () => [
      {
        field: 'ts', headerName: 'Time', width: 226, sortable: false,
        renderCell: (p) => (
          <Tooltip title={p.row.ts} describeChild>
            <Box component="span" sx={{ display: 'inline-flex', alignItems: 'center', gap: 0.75 }}>
              {formatDateTime(p.row.ts)}
              {p.row.id > newAfter && <Chip label="new" size="small" color="success" sx={{ height: 16, fontSize: '0.6rem' }} />}
            </Box>
          </Tooltip>
        ),
      },
      { field: 'actor_name', headerName: 'Actor', width: 130, sortable: false, renderCell: (p) => <span className="mono">{p.row.actor_name ?? 'system'}</span> },
      {
        field: 'action', headerName: 'Action', minWidth: 200, flex: 1, sortable: false,
        renderCell: (p) => (
          <Tooltip title={describeAction(p.row.action)} describeChild>
            <span className="mono">{p.row.action}</span>
          </Tooltip>
        ),
      },
      { field: 'entity', headerName: 'Entity', minWidth: 190, flex: 1, sortable: false, valueGetter: (_v, r) => entityLabel(r.entity_type, r.entity_id) },
      {
        field: 'outcome', headerName: 'Outcome', width: 110, sortable: false,
        renderCell: (p) => <StatusChip level={outcomeLevel(p.row.outcome)} label={p.row.outcome} />,
      },
      {
        field: 'changes', headerName: 'Changes', width: 130, sortable: false,
        renderCell: (p) => {
          if (p.row.before == null && p.row.after == null) return <Typography variant="caption" color="text.disabled">—</Typography>;
          const s = summarizeDiff(diffJson(p.row.before, p.row.after));
          return (
            <Typography variant="caption" className="mono">
              <Box component="span" sx={{ color: 'success.main' }}>+{s.added}</Box> <Box component="span" sx={{ color: 'error.main' }}>−{s.removed}</Box>{' '}
              <Box component="span" sx={{ color: 'warning.main' }}>~{s.changed}</Box>
            </Typography>
          );
        },
      },
      { field: 'ip', headerName: 'IP', width: 120, sortable: false, valueGetter: (_v, r) => r.ip ?? '—' },
    ],
    [newAfter],
  );

  const doExport = async (format: ExportFormat) => {
    setExportAnchor(null);
    setExporting(true);
    try {
      const { filename, bytes } = await downloadFile('/admin/audit/export', { ...params, format, limit: 20000 }, `audit.${format}`);
      toast.success(`Exported ${filename} (${(bytes / 1024).toFixed(1)} KB). The export itself is recorded in the audit log.`);
    } catch (e) {
      toast.error(`Export failed: ${errorMessage(e)}`);
    } finally {
      setExporting(false);
    }
  };

  const clearAll = () => {
    setFilters(EMPTY_AUDIT_FILTERS);
  };

  const actors = facets.data?.actors ?? [];
  const actions = facets.data?.actions ?? [];
  const entityTypes = facets.data?.entity_types ?? [];
  const outcomes = facets.data?.outcomes?.length ? facets.data.outcomes : OUTCOMES;

  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
      <Paper variant="outlined" sx={{ p: 1.5, display: 'flex', flexDirection: 'column', gap: 1.5 }}>
        <Box sx={{ display: 'grid', gridTemplateColumns: { xs: '1fr', sm: 'repeat(2, 1fr)', lg: 'repeat(3, 1fr)', xl: 'repeat(6, 1fr)' }, gap: 1.5 }}>
          <TextField
            label="Search" placeholder="action, actor or entity id" value={filters.q} onChange={(e) => set('q', e.target.value)}
            slotProps={{ input: { startAdornment: (<InputAdornment position="start"><SearchIcon fontSize="small" /></InputAdornment>) } }}
          />
          <Autocomplete
            freeSolo options={actors} inputValue={filters.actor} onInputChange={(_, v) => set('actor', v)}
            renderInput={(p) => <TextField {...p} label="Actor" placeholder="username" />}
          />
          <Autocomplete
            freeSolo options={actions} inputValue={filters.action} onInputChange={(_, v) => set('action', v)}
            renderInput={(p) => <TextField {...p} label="Action" placeholder="e.g. user.* or auth.login" />}
          />
          <FormControl>
            <InputLabel id="et-label">Entity type</InputLabel>
            <Select labelId="et-label" label="Entity type" value={filters.entityType} onChange={(e) => set('entityType', e.target.value)}>
              <MenuItem value="">Any</MenuItem>
              {entityTypes.map((t) => (<MenuItem key={t} value={t}>{t}</MenuItem>))}
              {filters.entityType && !entityTypes.includes(filters.entityType) && <MenuItem value={filters.entityType}>{filters.entityType}</MenuItem>}
            </Select>
          </FormControl>
          <TextField label="Entity id" value={filters.entityId} onChange={(e) => set('entityId', e.target.value)} slotProps={{ htmlInput: { className: 'mono' } }} />
          <FormControl>
            <InputLabel id="oc-label">Outcome</InputLabel>
            <Select labelId="oc-label" label="Outcome" value={filters.outcome} onChange={(e) => set('outcome', e.target.value)}>
              <MenuItem value="">Any</MenuItem>
              {outcomes.map((o) => (<MenuItem key={o} value={o}>{o}</MenuItem>))}
            </Select>
          </FormControl>
        </Box>

        <Box sx={{ display: 'flex', alignItems: 'center', gap: 1.5, flexWrap: 'wrap' }}>
          <Tooltip title="The time range is chosen with the picker in the top bar.">
            <FormControlLabel
              control={<Switch size="small" checked={limitToRange} onChange={(e) => setLimitToRange(e.target.checked)} />}
              label={
                <Typography variant="body2">
                  {limitToRange ? <>Time: <strong>{rangeLabel({ range: range.range, from: range.from, to: range.to })}</strong></> : 'Any time'}
                </Typography>
              }
            />
          </Tooltip>
          {active > 0 && (
            <Button size="small" startIcon={<FilterAltOffOutlinedIcon />} onClick={clearAll}>
              Clear {active} filter{active === 1 ? '' : 's'}
            </Button>
          )}
          <Box sx={{ flex: 1 }} />
          <FormControlLabel
            control={<Switch size="small" checked={live} onChange={(e) => setLive(e.target.checked)} inputProps={{ 'aria-label': 'Live auto-refresh' }} />}
            label={
              <Typography variant="body2" sx={{ display: 'inline-flex', alignItems: 'center' }}>
                <LiveDot on={live} />
                {live ? `Live · every ${LIVE_MS / 1000}s` : 'Live refresh'}
              </Typography>
            }
          />
          <Typography variant="caption" color="text.secondary" sx={{ minWidth: 92 }} aria-live="off">
            {updatedAgo === null ? '' : `Updated ${updatedAgo}s ago`}
          </Typography>
          <Tooltip title="Reload now">
            <span>
              <IconButton onClick={() => audit.refetch()} disabled={audit.isFetching} aria-label="Refresh audit log">
                <RefreshIcon />
              </IconButton>
            </span>
          </Tooltip>
          <Box sx={{ display: 'inline-flex' }}>
            <Tooltip title="Download the events matching the current filters (max 20,000). The export is itself audited.">
              <span>
                <Button variant="outlined" startIcon={<FileDownloadOutlinedIcon />} disabled={exporting || audit.isError} onClick={() => doExport('csv')} sx={{ borderTopRightRadius: 0, borderBottomRightRadius: 0 }}>
                  {exporting ? 'Exporting…' : 'Export CSV'}
                </Button>
              </span>
            </Tooltip>
            <Button variant="outlined" aria-label="More export formats" aria-haspopup="menu" disabled={exporting || audit.isError} onClick={(e) => setExportAnchor(e.currentTarget)} sx={{ minWidth: 0, px: 0.5, ml: '-1px', borderTopLeftRadius: 0, borderBottomLeftRadius: 0 }}>
              <ArrowDropDownIcon />
            </Button>
          </Box>
          <Menu anchorEl={exportAnchor} open={Boolean(exportAnchor)} onClose={() => setExportAnchor(null)}>
            <MenuItem onClick={() => doExport('csv')}><ListItemText secondary="Comma-separated, opens in Excel">CSV</ListItemText></MenuItem>
            <MenuItem onClick={() => doExport('xlsx')}><ListItemText secondary="Excel workbook">XLSX</ListItemText></MenuItem>
            <MenuItem onClick={() => doExport('json')}><ListItemText secondary="Full records incl. before/after">JSON</ListItemText></MenuItem>
          </Menu>
        </Box>
      </Paper>

      <Typography variant="body2" color="text.secondary" aria-live="polite">
        {audit.data ? `${audit.data.total.toLocaleString()} event${audit.data.total === 1 ? '' : 's'}` : audit.isLoading ? 'Loading…' : ''}
        {audit.data && live && page === 0 ? ' · newest first' : ''}
      </Typography>

      {audit.isError && !audit.data ? (
        <ErrorState error={audit.error} onRetry={() => audit.refetch()} />
      ) : (
        <DataGrid<AuditRow>
          columns={columns}
          rows={rows}
          rowCount={audit.data?.total ?? 0}
          loading={audit.isFetching && !live}
          page={page}
          pageSize={pageSize}
          onPageChange={setPage}
          onPageSizeChange={(s) => {
            setPageSize(s);
            setPage(0);
          }}
          onRowClick={(r) => setSelectedRow(r)}
          pageSizeOptions={[10, 25, 50, 100]}
          height="max(440px, calc(100vh - 430px))"
          emptyMessage={active || limitToRange ? 'No audit events match these filters. Try widening the time range or clearing filters.' : 'No audit events have been recorded yet.'}
        />
      )}

      <AuditDetailDrawer
        row={selectedRow}
        onClose={() => setSelectedRow(null)}
        onPrev={selectedIndex > 0 ? () => setSelectedRow(rows[selectedIndex - 1]!) : undefined}
        onNext={selectedIndex >= 0 && selectedIndex < rows.length - 1 ? () => setSelectedRow(rows[selectedIndex + 1]!) : undefined}
        position={selectedIndex >= 0 ? `${selectedIndex + 1} / ${rows.length}` : undefined}
      />
    </Box>
  );
}
