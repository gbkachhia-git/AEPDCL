import { Alert as MuiAlert, AlertTitle, Box, Button } from '@mui/material';
import { useCallback, useEffect, useRef, useState } from 'react';
import { useLive } from '@/hooks/useLive';
import { api } from '@/lib/http';
import { hasAnyPermission } from '@/lib/permissions';
import { useAuth } from '@/stores/auth';
import { fmtNum, usePerms } from './common';

interface Pop {
  key: string;
  alertId: number | null;
  severity: 'critical' | 'high';
  title: string;
  body: string;
  kind: 'alert' | 'escalation';
  canAck: boolean;
}

const MAX = 3;

/** Navigate inside the SPA from outside the router tree (this component lives in its own React root). */
function goTo(path: string): void {
  window.history.pushState({}, '', path);
  window.dispatchEvent(new PopStateEvent('popstate'));
}

/**
 * Global pop-ups for NEW Critical/High alerts and for escalation notices addressed to the signed-in user (RFP: "Pop-up with
 * visualization"). Critical pop-ups stay until dismissed; High ones auto-hide. Only what actually arrived on the WebSocket is shown.
 */
export function AlertPopups() {
  const token = useAuth((s) => s.accessToken);
  const perms = usePerms();
  const allowed = Boolean(token) && hasAnyPermission(perms, 'alerts:read');
  const canAck = hasAnyPermission(perms, 'alerts:ack');
  const [items, setItems] = useState<Pop[]>([]);
  const timers = useRef<Map<string, ReturnType<typeof setTimeout>>>(new Map());
  const seen = useRef<Set<string>>(new Set());

  const dismiss = useCallback((key: string) => {
    setItems((x) => x.filter((p) => p.key !== key));
    const t = timers.current.get(key);
    if (t) clearTimeout(t);
    timers.current.delete(key);
  }, []);

  const push = useCallback((p: Pop) => {
    if (seen.current.has(p.key)) return;
    seen.current.add(p.key);
    setItems((x) => [p, ...x].slice(0, MAX));
    if (p.severity !== 'critical') timers.current.set(p.key, setTimeout(() => dismiss(p.key), 15_000));
  }, [dismiss]);

  useEffect(() => () => timers.current.forEach((t) => clearTimeout(t)), []);

  useLive(allowed ? 'alerts' : null, (f) => {
    if (f.type === 'alert_new') {
      const a = f.alert as Record<string, any> | undefined;
      if (!a || (a.severity !== 'critical' && a.severity !== 'high')) return;
      const val = a.value != null ? ` — ${fmtNum(a.value, a.unit)}${a.threshold != null ? ` (limit ${fmtNum(a.threshold, a.unit)})` : ''}` : '';
      push({ key: `a${a.id}`, alertId: a.id, severity: a.severity, title: String(a.title ?? 'New alert'), body: `${a.asset_name ?? a.asset_id}${val}`, kind: 'alert', canAck });
    } else if (f.type === 'notification') {
      const n = f.notification as Record<string, any> | undefined;
      if (!n || n.kind !== 'escalation') return;
      push({ key: `n${n.id}`, alertId: n.alert_id ?? null, severity: 'critical', title: String(n.subject ?? 'Escalated alert'), body: 'This alert was not acknowledged in time and has been escalated to you.', kind: 'escalation', canAck: false });
    }
  });

  if (!allowed || items.length === 0) return null;
  return (
    <Box sx={{ position: 'fixed', right: 16, bottom: 16, zIndex: 1600, display: 'flex', flexDirection: 'column', gap: 1, width: { xs: 'calc(100vw - 32px)', sm: 420 } }} aria-live="assertive">
      {items.map((p) => (
        <MuiAlert key={p.key} severity={p.severity === 'critical' ? 'error' : 'warning'} variant="filled" onClose={() => dismiss(p.key)} sx={{ boxShadow: 6, alignItems: 'flex-start' }}
          action={undefined}>
          <AlertTitle sx={{ mb: 0.25 }}>{p.kind === 'escalation' ? 'Escalation · ' : `${p.severity.toUpperCase()} · `}{p.title}</AlertTitle>
          <Box sx={{ fontSize: '0.85rem', mb: 1 }}>{p.body}</Box>
          <Box sx={{ display: 'flex', gap: 1 }}>
            {p.alertId != null && <Button size="small" variant="outlined" color="inherit" onClick={() => { goTo(`/alerts?alert=${p.alertId}`); dismiss(p.key); }}>View</Button>}
            {p.alertId != null && p.canAck && (
              <Button size="small" variant="outlined" color="inherit" onClick={() => { void api.post(`/alerts/${p.alertId}/ack`, {}).catch(() => undefined); dismiss(p.key); }}>Acknowledge</Button>
            )}
          </Box>
        </MuiAlert>
      ))}
    </Box>
  );
}
