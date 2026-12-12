import { Chip, MenuItem, Stack, TextField } from '@mui/material';
import CheckCircleIcon from '@mui/icons-material/CheckCircle';
import GppBadIcon from '@mui/icons-material/GppBad';
import { useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import type { GridColDef } from '@mui/x-data-grid';
import { ServerDataGrid, StatusChip } from '@/components';
import { useLive } from '@/hooks/useLive';
import { fmtTime } from './common';
import { MessageDrawer } from './MessageDrawer';
import { messageLevel, type Message } from './types';

const SYSTEMS = ['SCADA', 'OMS', 'GIS', 'MDMS', 'ERP', 'ASSET', 'BILLING', 'CSV'];

export default function MessagesTab() {
  const qc = useQueryClient();
  const [direction, setDirection] = useState('');
  const [system, setSystem] = useState('');
  const [status, setStatus] = useState('');
  const [verified, setVerified] = useState('');
  const [q, setQ] = useState('');
  const [open, setOpen] = useState<number | null>(null);

  useLive('integration', (f) => {
    if (f.type === 'message_acked' || f.type === 'message_failed') qc.invalidateQueries({ queryKey: ['/integration/messages'] });
  });

  const cols: GridColDef<Message>[] = [
    { field: 'created_at', headerName: 'Time', width: 165, valueFormatter: (v: string) => fmtTime(v) },
    { field: 'direction', headerName: 'Direction', width: 100, renderCell: (p) => <Chip size="small" variant="outlined" label={p.value === 'outbound' ? '→ out' : '← in'} /> },
    { field: 'system', headerName: 'System', width: 90 },
    { field: 'protocol', headerName: 'Proto', width: 70, valueFormatter: (v: string) => v?.toUpperCase() },
    { field: 'kind', headerName: 'Kind', width: 150 },
    { field: 'severity', headerName: 'Severity', width: 90, renderCell: (p) => (p.value ? <StatusChip severity={p.value as string} /> : null) },
    { field: 'asset_id', headerName: 'Asset', width: 115 },
    { field: 'title', headerName: 'Title', flex: 1, minWidth: 220 },
    { field: 'status', headerName: 'Status', width: 105, renderCell: (p) => <StatusChip level={messageLevel(p.value as string)} label={String(p.value).toUpperCase()} /> },
    { field: 'verified', headerName: 'Verified', width: 90, renderCell: (p) => (p.row.direction === 'outbound' ? (p.value ? <CheckCircleIcon color="success" fontSize="small" titleAccess="Receipt verified" /> : <GppBadIcon color={p.row.status === 'acked' ? 'warning' : 'disabled'} fontSize="small" titleAccess="Not verified" />) : null) },
    { field: 'attempts', headerName: 'Tries', width: 65 },
    { field: 'latency_ms', headerName: 'ms', width: 75, valueFormatter: (v: number | null) => (v ? v.toFixed(0) : '—') },
    { field: 'receipt_id', headerName: 'Receipt', width: 170 },
  ];

  const sel = (label: string, value: string, set: (v: string) => void, options: [string, string][], width = 140) => (
    <TextField select size="small" label={label} value={value} onChange={(e) => set(e.target.value)} sx={{ minWidth: width }}>
      <MenuItem value="">All</MenuItem>
      {options.map(([v, l]) => <MenuItem key={v} value={v}>{l}</MenuItem>)}
    </TextField>
  );

  return (
    <Stack spacing={1.5}>
      <Stack direction="row" spacing={1} flexWrap="wrap" useFlexGap>
        {sel('Direction', direction, setDirection, [['outbound', 'Outbound (published)'], ['inbound', 'Inbound (received)']], 170)}
        {sel('System', system, setSystem, SYSTEMS.map((s) => [s, s]))}
        {sel('Status', status, setStatus, ['acked', 'received', 'retrying', 'sending', 'failed', 'rejected'].map((s) => [s, s]))}
        {sel('Verified', verified, setVerified, [['true', 'Verified'], ['false', 'Not verified']])}
        <TextField size="small" label="Search title / id / receipt / asset" value={q} onChange={(e) => setQ(e.target.value)} sx={{ minWidth: 280 }} />
      </Stack>
      <ServerDataGrid<Message>
        endpoint="/integration/messages"
        columns={cols}
        params={{ direction: direction || undefined, system: system || undefined, status: status || undefined, verified: verified || undefined, q: q || undefined }}
        defaultPageSize={25}
        height={620}
        refetchIntervalMs={15000}
        onRowClick={(r) => setOpen(r.id)}
        emptyMessage="No integration messages yet. Publish a test insight from the “Publish test” tab."
      />
      {open !== null ? <MessageDrawer id={open} onClose={() => setOpen(null)} /> : null}
    </Stack>
  );
}
