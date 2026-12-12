import { Box, Divider, Drawer, IconButton, Tab, Tabs, Tooltip, Typography } from '@mui/material';
import CloseIcon from '@mui/icons-material/Close';
import ChevronLeftIcon from '@mui/icons-material/ChevronLeft';
import ChevronRightIcon from '@mui/icons-material/ChevronRight';
import ContentCopyIcon from '@mui/icons-material/ContentCopy';
import { useEffect, useState, type ReactNode } from 'react';
import { JsonViewer } from '@/components/JsonViewer';
import { StatusChip } from '@/components/StatusChip';
import type { AuditRow } from '../api';
import { formatDateTime } from '../components/AdminPage';
import { describeAction, entityLabel, outcomeLevel } from '../lib/audit';
import { DiffView } from './DiffView';

interface Props {
  row: AuditRow | null;
  onClose: () => void;
  /** step through the rows of the current page */
  onPrev?: () => void;
  onNext?: () => void;
  position?: string;
}

function Field({ label, children }: { label: string; children: ReactNode }) {
  return (
    <Box sx={{ minWidth: 0 }}>
      <Typography variant="caption" color="text.secondary" sx={{ display: 'block' }}>
        {label}
      </Typography>
      <Typography variant="body2" component="div" sx={{ wordBreak: 'break-all' }}>
        {children}
      </Typography>
    </Box>
  );
}

const hasValue = (v: unknown) => v !== null && v !== undefined;

/** Right-hand drawer with the full audit record: summary, before/after diff, context and raw JSON. */
export function AuditDetailDrawer({ row, onClose, onPrev, onNext, position }: Props) {
  const [tab, setTab] = useState<'changes' | 'context' | 'raw'>('changes');

  useEffect(() => {
    // open on the most relevant tab: changes when there is a snapshot, otherwise context
    if (row) setTab(hasValue(row.before) || hasValue(row.after) ? 'changes' : 'context');
  }, [row?.id]); // eslint-disable-line react-hooks/exhaustive-deps

  const copy = (text: string) => navigator.clipboard?.writeText(text).catch(() => undefined);

  return (
    <Drawer
      anchor="right" open={!!row} onClose={onClose}
      slotProps={{ paper: { sx: { width: { xs: '100%', sm: 560, lg: 680 }, maxWidth: '100%' }, 'aria-label': 'Audit event detail' } }}
    >
      {row && (
        <Box sx={{ display: 'flex', flexDirection: 'column', height: '100%' }}>
          <Box sx={{ display: 'flex', alignItems: 'center', gap: 0.5, px: 2, py: 1.25, borderBottom: 1, borderColor: 'divider' }}>
            <Box sx={{ flex: 1, minWidth: 0 }}>
              <Typography variant="subtitle1" noWrap>
                {describeAction(row.action)}
              </Typography>
              <Typography variant="caption" color="text.secondary" className="mono">
                {row.action} · #{row.id}
              </Typography>
            </Box>
            {position && (
              <Typography variant="caption" color="text.secondary" sx={{ mr: 0.5 }}>
                {position}
              </Typography>
            )}
            <Tooltip title="Newer event">
              <span>
                <IconButton onClick={onPrev} disabled={!onPrev} aria-label="Newer event">
                  <ChevronLeftIcon />
                </IconButton>
              </span>
            </Tooltip>
            <Tooltip title="Older event">
              <span>
                <IconButton onClick={onNext} disabled={!onNext} aria-label="Older event">
                  <ChevronRightIcon />
                </IconButton>
              </span>
            </Tooltip>
            <IconButton onClick={onClose} aria-label="Close detail">
              <CloseIcon />
            </IconButton>
          </Box>

          <Box sx={{ p: 2, display: 'grid', gridTemplateColumns: { xs: '1fr 1fr', sm: '1fr 1fr 1fr' }, gap: 1.5 }}>
            <Field label="When">
              <Tooltip title={row.ts} describeChild>
                <span>{formatDateTime(row.ts)}</span>
              </Tooltip>
            </Field>
            <Field label="Outcome">
              <StatusChip level={outcomeLevel(row.outcome)} label={row.outcome} />
            </Field>
            <Field label="Actor">
              <span className="mono">{row.actor_name ?? 'system'}</span>
              {row.actor_id != null && <Typography variant="caption" color="text.secondary"> (id {row.actor_id})</Typography>}
            </Field>
            <Field label="Entity">{entityLabel(row.entity_type, row.entity_id)}</Field>
            <Field label="IP address">
              <span className="mono">{row.ip ?? '—'}</span>
            </Field>
            <Field label="Request ID">
              <Box sx={{ display: 'flex', alignItems: 'center', gap: 0.5 }}>
                <span className="mono">{row.request_id ?? '—'}</span>
                {row.request_id && (
                  <Tooltip title="Copy request id">
                    <IconButton size="small" onClick={() => copy(row.request_id!)} aria-label="Copy request id" sx={{ p: 0.25 }}>
                      <ContentCopyIcon sx={{ fontSize: 14 }} />
                    </IconButton>
                  </Tooltip>
                )}
              </Box>
            </Field>
          </Box>
          <Divider />
          <Tabs value={tab} onChange={(_, v) => setTab(v)} sx={{ px: 1 }} aria-label="Audit detail sections">
            <Tab value="changes" label="Before / after" />
            <Tab value="context" label="Context" />
            <Tab value="raw" label="Raw JSON" />
          </Tabs>
          <Box sx={{ p: 2, overflowY: 'auto', flex: 1, minHeight: 0 }}>
            {tab === 'changes' && <DiffView before={row.before} after={row.after} />}
            {tab === 'context' &&
              (hasValue(row.detail) ? (
                <JsonViewer data={row.detail} defaultExpandDepth={3} maxHeight="none" />
              ) : (
                <Typography variant="body2" color="text.secondary">
                  No additional context was recorded for this event.
                </Typography>
              ))}
            {tab === 'raw' && <JsonViewer data={row} defaultExpandDepth={1} maxHeight="none" />}
          </Box>
        </Box>
      )}
    </Drawer>
  );
}
