import { Alert as MuiAlert, Box, Button, Chip, FormControlLabel, Paper, Stack, Switch, Typography } from '@mui/material';
import { useQueryClient } from '@tanstack/react-query';
import { useEffect, useState } from 'react';
import { EmptyState, ErrorState, LoadingState } from '@/components/States';
import { useApi, useApiQuery } from '@/hooks/useApi';
import { errorMessage } from '@/lib/http';
import { SEVERITIES, SelectField, ago, invalidateAlerts, when } from './common';

interface Notif { id: number; alert_id: number | null; channel: string; kind: string; status: string; subject: string | null; body: string | null; created_at: string; read_at: string | null }
interface Prefs { inapp: boolean; email: boolean; sms: boolean; min_severity: string; constraints: { critical_alerts_always_in_app: boolean; escalations_always_email_sms: boolean }; adapters: { email: string; sms: string } }

const KIND_LABEL: Record<string, string> = { new: 'New alert', reminder: 'Reminder', escalation: 'Escalation', assignment: 'Assigned to you' };

export function NotificationsTab({ onOpenAlert }: { onOpenAlert: (id: number) => void }) {
  const api = useApi();
  const qc = useQueryClient();
  const list = useApiQuery<{ items: Notif[]; total: number }>('/alerts/notifications', { page_size: 100 }, { refetchInterval: 20_000 });
  const prefs = useApiQuery<Prefs>('/alerts/notification-prefs');
  const [draft, setDraft] = useState<Pick<Prefs, 'inapp' | 'email' | 'sms' | 'min_severity'> | null>(null);
  const [msg, setMsg] = useState<{ kind: 'success' | 'error'; text: string } | null>(null);
  useEffect(() => { if (prefs.data && !draft) setDraft({ inapp: prefs.data.inapp, email: prefs.data.email, sms: prefs.data.sms, min_severity: prefs.data.min_severity }); }, [prefs.data, draft]);

  const markAll = async () => {
    await api.post('/alerts/notifications/read', {});
    invalidateAlerts(qc);
  };
  const save = async () => {
    try {
      await api.put('/alerts/notification-prefs', draft);
      setMsg({ kind: 'success', text: 'Preferences saved.' });
      invalidateAlerts(qc);
    } catch (e) {
      setMsg({ kind: 'error', text: errorMessage(e) });
    }
  };
  const unread = list.data?.items.filter((n) => !n.read_at).length ?? 0;

  return (
    <Box sx={{ display: 'grid', gridTemplateColumns: { xs: '1fr', lg: '2fr 1fr' }, gap: 2, alignItems: 'start' }}>
      <Paper variant="outlined" sx={{ p: 2 }}>
        <Stack direction="row" sx={{ alignItems: 'center', mb: 1 }}>
          <Typography variant="subtitle1" sx={{ fontWeight: 600, flex: 1 }}>In-app notifications {unread ? <Chip size="small" color="error" label={`${unread} unread`} sx={{ ml: 1 }} /> : null}</Typography>
          <Button size="small" onClick={markAll} disabled={!unread}>Mark all read</Button>
        </Stack>
        {list.isLoading && <LoadingState message="Loading notifications…" />}
        {list.isError && <ErrorState error={list.error} onRetry={() => list.refetch()} />}
        {list.data && list.data.items.length === 0 && <EmptyState title="Nothing yet" description="Assignments, reminders and escalations addressed to you appear here." />}
        {list.data?.items.map((n) => (
          <Box key={n.id} onClick={() => n.alert_id && onOpenAlert(n.alert_id)} sx={{ p: 1.25, mb: 0.75, borderRadius: 1, border: 1, borderColor: 'divider', cursor: n.alert_id ? 'pointer' : 'default', bgcolor: n.read_at ? 'transparent' : 'action.hover' }}>
            <Stack direction="row" spacing={1} sx={{ alignItems: 'center' }}>
              <Chip size="small" label={KIND_LABEL[n.kind] ?? n.kind} color={n.kind === 'escalation' ? 'error' : n.kind === 'reminder' ? 'warning' : 'default'} />
              <Typography variant="body2" sx={{ fontWeight: n.read_at ? 400 : 600, flex: 1 }}>{n.subject}</Typography>
              <Typography variant="caption" color="text.secondary" title={when(n.created_at)}>{ago(n.created_at)}</Typography>
            </Stack>
          </Box>
        ))}
      </Paper>

      <Paper variant="outlined" sx={{ p: 2 }}>
        <Typography variant="subtitle1" sx={{ fontWeight: 600, mb: 1 }}>My delivery preferences</Typography>
        {prefs.isError && <ErrorState error={prefs.error} onRetry={() => prefs.refetch()} />}
        {draft && prefs.data && (
          <Stack spacing={1.5}>
            <FormControlLabel control={<Switch checked={draft.inapp} onChange={(e) => setDraft({ ...draft, inapp: e.target.checked })} />} label="In-app pop-ups & bell" />
            <FormControlLabel control={<Switch checked={draft.email} onChange={(e) => setDraft({ ...draft, email: e.target.checked })} />} label={`E-mail (${prefs.data.adapters.email === 'smtp' ? 'SMTP configured' : 'log sink — SMTP not configured'})`} />
            <FormControlLabel control={<Switch checked={draft.sms} onChange={(e) => setDraft({ ...draft, sms: e.target.checked })} />} label={`SMS (${prefs.data.adapters.sms === 'webhook' ? 'webhook configured' : 'log sink — gateway not configured'})`} />
            <SelectField label="Notify me from severity" value={draft.min_severity} onChange={(v) => setDraft({ ...draft, min_severity: v })} options={[...SEVERITIES].reverse().map((s) => ({ value: s, label: s }))} minWidth={200} />
            <MuiAlert severity="info" icon={false} sx={{ fontSize: '0.8rem' }}>Administrator constraints: Critical alerts always reach the console, and escalations are always delivered by in-app, e-mail and SMS regardless of these settings.</MuiAlert>
            {msg && <MuiAlert severity={msg.kind} onClose={() => setMsg(null)}>{msg.text}</MuiAlert>}
            <Box><Button variant="contained" size="small" onClick={save}>Save preferences</Button></Box>
          </Stack>
        )}
      </Paper>
    </Box>
  );
}
