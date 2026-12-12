import { Box, Button, Chip, Paper, Typography } from '@mui/material';
import { useState } from 'react';
import { Link as RouterLink } from 'react-router-dom';
import { EmptyState, ErrorState, LoadingState } from '@/components/States';
import { usePagedQuery } from '@/hooks/useApi';
import { useAuth } from '@/stores/auth';
import type { AuditRow } from '../api';
import { formatDateTime, relativeTime } from '../components/AdminPage';
import { formatSettingValue, labelFor } from '../lib/settings';

const PAGE = 8;

/** Who changed which setting, when, from what to what — read from the audit trail (`settings.update`). */
export function ChangeHistory() {
  const canAudit = useAuth((s) => s.can('audit:read'));
  const [page, setPage] = useState(0);
  const q = usePagedQuery<AuditRow>(
    '/admin/audit',
    { page, pageSize: PAGE, params: { action: 'settings.update', entity_type: 'app_settings' } },
    { enabled: canAudit },
  );

  if (!canAudit) {
    return <EmptyState title="Change history needs audit access" description="Your account can edit settings but does not hold audit:read, which is required to read the change history." />;
  }
  if (q.isLoading) return <LoadingState message="Loading change history…" />;
  if (q.isError && !q.data) return <ErrorState error={q.error} onRetry={() => q.refetch()} />;
  const rows = q.data?.items ?? [];
  if (rows.length === 0 && page === 0) {
    return <EmptyState title="No changes recorded yet" description="Settings are still at their seeded defaults. Edits made here appear in this list." />;
  }
  const total = q.data?.total ?? 0;

  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 1.5 }}>
      <Box sx={{ display: 'flex', alignItems: 'center', gap: 1, flexWrap: 'wrap' }}>
        <Typography variant="body2" color="text.secondary" sx={{ flex: 1 }}>
          {total} change{total === 1 ? '' : 's'} recorded, newest first.
        </Typography>
        <Button component={RouterLink} to="/admin/audit?action=settings.update" size="small">
          Open in audit log
        </Button>
      </Box>
      {rows.map((r) => {
        const before = (r.before ?? {}) as Record<string, unknown>;
        const after = (r.after ?? {}) as Record<string, unknown>;
        const keys = (r.detail as { keys?: string[] } | null)?.keys ?? Object.keys(after);
        const entries = keys.map((k) => ({ path: k, before: before[k], after: after[k] }));
        return (
          <Paper key={r.id} variant="outlined" sx={{ p: 1.5 }}>
            <Box sx={{ display: 'flex', alignItems: 'baseline', gap: 1, flexWrap: 'wrap', mb: 0.75 }}>
              <Typography variant="subtitle2">{r.actor_name ?? 'system'}</Typography>
              <Typography variant="caption" color="text.secondary" title={r.ts}>
                {formatDateTime(r.ts)} · {relativeTime(r.ts)}
              </Typography>
              <Chip label={`${keys.length} setting${keys.length === 1 ? '' : 's'}`} size="small" variant="outlined" sx={{ height: 18, fontSize: '0.62rem' }} />
              <Box sx={{ flex: 1 }} />
              <Typography variant="caption" color="text.disabled" className="mono">
                #{r.id}
              </Typography>
            </Box>
            <Box sx={{ display: 'grid', gridTemplateColumns: { xs: '1fr', sm: 'minmax(180px, 0.9fr) 1fr' }, columnGap: 2, rowGap: 0.25 }}>
              {entries.map((e) => (
                <Box key={e.path} sx={{ display: 'contents' }}>
                  <Typography variant="body2" sx={{ wordBreak: 'break-word' }} title={e.path}>
                    {labelFor(e.path)} <Typography component="span" variant="caption" color="text.disabled" className="mono">{e.path.split('.').slice(0, -1).join('.')}</Typography>
                  </Typography>
                  <Typography variant="body2" className="mono" sx={{ wordBreak: 'break-word' }}>
                    {e.before == null && e.after == null ? (
                      <Typography component="span" variant="caption" color="text.secondary">(secret value changed)</Typography>
                    ) : (
                      <>
                        <Box component="span" sx={{ color: 'text.secondary', textDecoration: 'line-through' }}>{formatSettingValue(e.before)}</Box>
                        {' → '}
                        <Box component="span" sx={{ fontWeight: 600 }}>{formatSettingValue(e.after)}</Box>
                      </>
                    )}
                  </Typography>
                </Box>
              ))}
            </Box>
          </Paper>
        );
      })}
      {total > PAGE && (
        <Box sx={{ display: 'flex', gap: 1, alignItems: 'center', justifyContent: 'flex-end' }}>
          <Typography variant="caption" color="text.secondary">
            {page * PAGE + 1}–{Math.min(total, (page + 1) * PAGE)} of {total}
          </Typography>
          <Button size="small" disabled={page === 0} onClick={() => setPage((p) => p - 1)}>
            Newer
          </Button>
          <Button size="small" disabled={(page + 1) * PAGE >= total} onClick={() => setPage((p) => p + 1)}>
            Older
          </Button>
        </Box>
      )}
    </Box>
  );
}
