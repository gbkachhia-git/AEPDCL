import { Box, Card, CardContent, CardHeader, Chip, Stack, Table, TableBody, TableCell, TableHead, TableRow, TextField, ToggleButton, ToggleButtonGroup, Typography } from '@mui/material';
import DarkModeOutlinedIcon from '@mui/icons-material/DarkModeOutlined';
import LightModeOutlinedIcon from '@mui/icons-material/LightModeOutlined';
import { useQuery } from '@tanstack/react-query';
import { Fragment, useEffect, useMemo, useState, type ReactNode } from 'react';
import { ErrorState, LoadingState } from '@/components/States';
import { StatusChip } from '@/components/StatusChip';
import { useLive } from '@/hooks/useLive';
import { useThresholds } from '@/hooks/useThresholds';
import { API_BASE, TILE_URL, wsUrl } from '@/lib/config';
import { fetchHealth } from '@/lib/health';
import { STATUS_COLORS, STATUS_LABELS, type StatusLevel } from '@/lib/status';
import { getModules, accessibleModules } from '@/modules/registry';
import { useAuth } from '@/stores/auth';
import { useUi } from '@/stores/ui';
import { roleLabel } from '@/layout/UserMenu';

function KV({ k, v }: { k: string; v: ReactNode }) {
  return (
    <Box sx={{ display: 'flex', justifyContent: 'space-between', gap: 2, py: 0.75, borderBottom: 1, borderColor: 'divider', '&:last-child': { borderBottom: 0 } }}>
      <Typography variant="body2" color="text.secondary">
        {k}
      </Typography>
      <Typography variant="body2" className="mono" sx={{ textAlign: 'right', wordBreak: 'break-all' }}>
        {v}
      </Typography>
    </Box>
  );
}

const SectionCard = ({ title, subheader, children }: { title: string; subheader?: string; children: ReactNode }) => (
  <Card sx={{ breakInside: 'avoid', mb: 2, overflow: 'hidden' }}>
    <CardHeader title={title} subheader={subheader} titleTypographyProps={{ variant: 'subtitle1' }} subheaderTypographyProps={{ variant: 'caption' }} />
    <CardContent sx={{ pt: 0 }}>{children}</CardContent>
  </Card>
);

function BackendCard() {
  const q = useQuery({ queryKey: ['system', 'health'], queryFn: fetchHealth, refetchInterval: 10_000, retry: false });
  const [, tick] = useState(0);
  useEffect(() => {
    const t = setInterval(() => tick((n) => n + 1), 1000);
    return () => clearInterval(t);
  }, []);
  const lastOk = q.dataUpdatedAt ? Math.round((Date.now() - q.dataUpdatedAt) / 1000) : null;
  return (
    <SectionCard title="Backend API" subheader="GET /health, every 10 s">
      {q.isLoading ? (
        <LoadingState message="Checking backend…" />
      ) : q.isError ? (
        <Stack spacing={1.5}>
          <StatusChip level="critical" label="Unreachable" sx={{ alignSelf: 'flex-start' }} />
          <ErrorState error={q.error} title="The backend did not answer" onRetry={() => q.refetch()} />
        </Stack>
      ) : (
        <>
          <StatusChip level={q.data!.status === 'ok' ? 'normal' : 'warning'} label={q.data!.status === 'ok' ? 'Healthy' : q.data!.status} sx={{ mb: 1 }} />
          <KV k="Endpoint" v={q.data!.path} />
          <KV k="Response time" v={`${q.data!.latencyMs} ms`} />
          <KV k="Version" v={q.data!.version ?? '—'} />
          <KV k="Server time" v={q.data!.serverTime ?? '—'} />
          <KV k="Last checked" v={lastOk === null ? '—' : `${lastOk}s ago`} />
          {q.data!.db !== undefined && <KV k="Database" v={q.data!.db ? 'connected' : 'UNREACHABLE'} />}
          {q.data!.features &&
            Object.entries(q.data!.features).map(([k, on]) => (
              <KV key={k} k={k === 'postgis' ? 'PostGIS' : k === 'timescaledb' ? 'TimescaleDB' : k} v={on ? 'available' : 'not installed (plain-table fallback)'} />
            ))}
          {q.data!.ws && <KV k="WS hub" v={`${q.data!.ws.clients ?? 0} clients · ${q.data!.ws.published ?? 0} published · ${q.data!.ws.dropped ?? 0} dropped`} />}
        </>
      )}
    </SectionCard>
  );
}

const CHANNELS = ['alerts', 'events', 'integration', 'sim'] as const;

function LiveCard() {
  const live = useLive(CHANNELS);
  const [now, setNow] = useState(Date.now());
  useEffect(() => {
    const t = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(t);
  }, []);
  const level: StatusLevel = live.status === 'open' ? 'normal' : live.status === 'idle' || live.status === 'closed' ? 'nocomms' : 'warning';
  const since = (ms: number | null) => (ms ? `${Math.max(0, Math.round((now - ms) / 1000))}s ago` : '—');
  return (
    <SectionCard title="Real-time channel" subheader="WebSocket /ws/live">
      <StatusChip level={level} label={live.status.charAt(0).toUpperCase() + live.status.slice(1)} sx={{ mb: 1 }} />
      <KV k="Endpoint" v={wsUrl()} />
      <KV k="Subscribed channels" v={CHANNELS.join(', ')} />
      <KV k="Frames received" v={live.messageCount.toLocaleString()} />
      <KV k="Last frame" v={since(live.lastMessageAt)} />
      <KV k="Connected since" v={live.openedAt ? new Date(live.openedAt).toLocaleTimeString() : '—'} />
      <KV k="Reconnect attempts" v={live.reconnectAttempts} />
      {live.server && <KV k="Server" v={`user ${live.server.user ?? '?'} · throttle ${live.server.throttleHz ?? '?'} Hz · ${live.server.channels.length} channels offered`} />}
      {live.deniedChannels.length > 0 && <KV k="Denied by server (RBAC)" v={live.deniedChannels.join(', ')} />}
      {live.lastError && <KV k="Last error" v={live.lastError} />}
      {live.status === 'open' && live.messageCount === 0 && (
        <Typography variant="caption" color="text.secondary" sx={{ display: 'block', mt: 1 }}>
          Connected. Frames arrive when alerts, events or integration activity occur.
        </Typography>
      )}
    </SectionCard>
  );
}

function SessionCard() {
  const user = useAuth((s) => s.user);
  const [filter, setFilter] = useState('');
  const perms = useMemo(() => (user?.permissions ?? []).filter((p) => p.toLowerCase().includes(filter.toLowerCase())), [user, filter]);
  if (!user) return null;
  return (
    <SectionCard title="Current session" subheader="GET /auth/me">
      <KV k="User" v={`${user.full_name ?? user.username} (${user.username})`} />
      {user.email && <KV k="Email" v={user.email} />}
      <KV k="Data scope" v={user.scope?.unit_id ? `${user.scope.level ?? 'unit'}: ${user.scope.unit_id}` : 'Entire DISCOM'} />
      <Box sx={{ py: 1 }}>
        <Typography variant="caption" color="text.secondary">
          Roles
        </Typography>
        <Box sx={{ display: 'flex', gap: 0.5, flexWrap: 'wrap', mt: 0.5 }}>
          {user.roles.length ? user.roles.map((r) => <Chip key={r} label={roleLabel(r)} color="primary" variant="outlined" />) : <Typography variant="body2">None</Typography>}
        </Box>
      </Box>
      <Typography variant="caption" color="text.secondary">
        Permissions ({user.permissions.length})
      </Typography>
      <TextField fullWidth placeholder="Filter permissions…" value={filter} onChange={(e) => setFilter(e.target.value)} sx={{ my: 0.75 }} inputProps={{ 'aria-label': 'Filter permissions' }} />
      <Box sx={{ display: 'flex', gap: 0.5, flexWrap: 'wrap', maxHeight: 140, overflowY: 'auto' }}>
        {perms.map((p) => (
          <Chip key={p} label={p} size="small" variant="outlined" sx={{ fontFamily: 'JetBrains Mono, monospace', fontSize: '0.7rem' }} />
        ))}
        {perms.length === 0 && (
          <Typography variant="body2" color="text.secondary">
            No permissions match.
          </Typography>
        )}
      </Box>
    </SectionCard>
  );
}

function AppearanceCard() {
  const mode = useUi((s) => s.mode);
  const setMode = useUi((s) => s.setMode);
  return (
    <SectionCard title="Appearance & build" subheader="Preferences are stored in this browser">
      <ToggleButtonGroup exclusive size="small" value={mode} onChange={(_, m) => m && setMode(m)} aria-label="Theme" sx={{ mb: 1.5 }}>
        <ToggleButton value="light">
          <LightModeOutlinedIcon fontSize="small" sx={{ mr: 0.75 }} /> Light
        </ToggleButton>
        <ToggleButton value="dark">
          <DarkModeOutlinedIcon fontSize="small" sx={{ mr: 0.75 }} /> Dark
        </ToggleButton>
      </ToggleButtonGroup>
      <KV k="API base" v={API_BASE} />
      <KV k="Map tiles" v={TILE_URL} />
      <KV k="Build" v={import.meta.env.DEV ? 'development' : 'production'} />
    </SectionCard>
  );
}

function LimitsCard() {
  const { thresholds: t, source, isLoading } = useThresholds();
  const rows: { name: string; bands: { level: StatusLevel; text: string }[] }[] = [
    {
      name: 'Loading (%)',
      bands: [
        { level: 'normal', text: `< ${t.loading.normalMax}` },
        { level: 'warning', text: `${t.loading.normalMax}–${t.loading.warningMax}` },
        { level: 'high', text: `${t.loading.warningMax}–${t.loading.highMax}` },
        { level: 'critical', text: `> ${t.loading.highMax}` },
      ],
    },
    {
      name: 'Voltage (pu)',
      bands: [
        { level: 'normal', text: `${t.voltage.normalLow}–${t.voltage.normalHigh}` },
        { level: 'warning', text: `${t.voltage.warningLow}–${t.voltage.normalLow} / ${t.voltage.normalHigh}–${t.voltage.warningHigh}` },
        { level: 'critical', text: `< ${t.voltage.warningLow} or > ${t.voltage.warningHigh}` },
      ],
    },
    {
      name: 'Frequency (Hz)',
      bands: [
        { level: 'normal', text: `${t.frequency.low}–${t.frequency.high}` },
        { level: 'warning', text: `${t.frequency.criticalLow}–${t.frequency.low} / ${t.frequency.high}–${t.frequency.criticalHigh}` },
        { level: 'critical', text: `< ${t.frequency.criticalLow} or > ${t.frequency.criticalHigh}` },
      ],
    },
  ];
  return (
    <SectionCard title="Operating limits" subheader="Colour semantics used by GIS, SLD, RMS and load-flow views">
      <Box sx={{ display: 'flex', gap: 1, alignItems: 'center', mb: 1 }}>
        <Chip size="small" color={source === 'server' ? 'success' : 'default'} variant="outlined" label={source === 'server' ? 'Loaded from /settings/thresholds' : isLoading ? 'Loading…' : 'Built-in defaults (server values unavailable)'} />
      </Box>
      <Box sx={{ overflowX: 'auto' }}>
      <Table size="small" aria-label="Operating limits">
        <TableHead>
          <TableRow>
            <TableCell>Quantity</TableCell>
            <TableCell>Classification bands</TableCell>
          </TableRow>
        </TableHead>
        <TableBody>
          {rows.map((r) => (
            <TableRow key={r.name}>
              <TableCell sx={{ whiteSpace: 'nowrap', verticalAlign: 'top' }}>{r.name}</TableCell>
              <TableCell>
                <Box sx={{ display: 'grid', gridTemplateColumns: 'max-content 1fr', columnGap: 1.5, rowGap: 0.5, alignItems: 'center' }}>
                  {r.bands.map((b) => (
                    <Fragment key={b.level + b.text}>
                      <StatusChip level={b.level} label={STATUS_LABELS[b.level]} />
                      <Typography variant="body2" className="mono" sx={{ minWidth: 0, overflowWrap: 'anywhere' }}>
                        {b.text}
                      </Typography>
                    </Fragment>
                  ))}
                </Box>
              </TableCell>
            </TableRow>
          ))}
          <TableRow>
            <TableCell sx={{ verticalAlign: 'top' }}>Comms / supply</TableCell>
            <TableCell>
              <Box sx={{ display: 'grid', gridTemplateColumns: 'max-content 1fr', columnGap: 1.5, rowGap: 0.5, alignItems: 'center' }}>
                <StatusChip level="nocomms" label={STATUS_LABELS.nocomms} />
                <Typography variant="body2" className="mono">
                  no data for &gt; {t.staleAfterS} s
                </Typography>
                <StatusChip level="deenergised" label={STATUS_LABELS.deenergised} />
                <Typography variant="body2" className="mono">
                  supply lost (outage)
                </Typography>
              </Box>
            </TableCell>
          </TableRow>
        </TableBody>
      </Table>
      </Box>
      <Box sx={{ display: 'flex', gap: 2, mt: 1.5, flexWrap: 'wrap' }}>
        {(['normal', 'warning', 'high', 'critical', 'nocomms', 'deenergised'] as StatusLevel[]).map((l) => (
          <Box key={l} sx={{ display: 'flex', alignItems: 'center', gap: 0.75 }}>
            <Box sx={{ width: 12, height: 12, borderRadius: 0.5, bgcolor: STATUS_COLORS[l] }} />
            <Typography variant="caption" className="mono">
              {STATUS_COLORS[l]}
            </Typography>
          </Box>
        ))}
      </Box>
    </SectionCard>
  );
}

function ModulesCard() {
  const perms = useAuth((s) => s.user?.permissions);
  const all = getModules();
  const allowed = new Set(accessibleModules(all, perms).map((m) => m.id));
  return (
    <SectionCard title="Registered modules" subheader="Discovered from src/modules/*/module.ts — slices register themselves">
      <Box sx={{ overflowX: 'auto' }}>
      <Table size="small" aria-label="Registered modules">
        <TableHead>
          <TableRow>
            <TableCell>Module</TableCell>
            <TableCell>Path</TableCell>
            <TableCell>Permission</TableCell>
            <TableCell>Access</TableCell>
          </TableRow>
        </TableHead>
        <TableBody>
          {all.map((m) => (
            <TableRow key={m.id}>
              <TableCell>{m.title}</TableCell>
              <TableCell className="mono">{m.path}</TableCell>
              <TableCell className="mono">{m.permission ? (Array.isArray(m.permission) ? m.permission.join(' | ') : (m.permission as string)) : 'any signed-in user'}</TableCell>
              <TableCell>
                <StatusChip level={allowed.has(m.id) ? 'normal' : 'nocomms'} label={allowed.has(m.id) ? 'Allowed' : 'No access'} />
              </TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
      </Box>
    </SectionCard>
  );
}

export default function SystemStatusPage() {
  return (
    <Box>
      <Typography variant="h5" sx={{ mb: 0.5 }}>
        System status
      </Typography>
      <Typography variant="body2" color="text.secondary" sx={{ mb: 3 }}>
        Connectivity of this console to the platform backend and the real-time channel, your session, and the operating limits in force.
      </Typography>
      {/* CSS columns = balanced masonry: cards of different heights pack without empty gaps */}
      <Box sx={{ columnCount: { xs: 1, lg: 2 }, columnGap: 2 }}>
        <BackendCard />
        <LiveCard />
        <AppearanceCard />
        <SessionCard />
        <LimitsCard />
      </Box>
      <ModulesCard />
    </Box>
  );
}
