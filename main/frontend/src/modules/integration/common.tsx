import { Alert, Snackbar, Typography } from '@mui/material';
import { createContext, useCallback, useContext, useMemo, useState, type ReactNode } from 'react';

export const fmtTime = (iso?: string | null): string => {
  if (!iso) return '—';
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? '—' : d.toLocaleString(undefined, { hour12: false });
};

export const fmtAgo = (iso?: string | null): string => {
  if (!iso) return 'never';
  const s = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000);
  if (s < 90) return `${Math.round(s)} s ago`;
  if (s < 5400) return `${Math.round(s / 60)} min ago`;
  if (s < 172800) return `${Math.round(s / 3600)} h ago`;
  return `${Math.round(s / 86400)} d ago`;
};

export const fmtNum = (n: number | null | undefined, digits = 0): string =>
  n === null || n === undefined || Number.isNaN(n) ? '—' : n.toLocaleString(undefined, { maximumFractionDigits: digits });

type Sev = 'success' | 'info' | 'warning' | 'error';
interface ToastApi { toast: (message: string, severity?: Sev) => void }
const Ctx = createContext<ToastApi>({ toast: () => undefined });
export const useToast = () => useContext(Ctx).toast;

/** One message at a time, bottom-left (the shell has no global toast host). */
export function ToastHost({ children }: { children: ReactNode }) {
  const [t, setT] = useState<{ message: string; severity: Sev; id: number } | null>(null);
  const [open, setOpen] = useState(false);
  const toast = useCallback((message: string, severity: Sev = 'success') => {
    setT({ message, severity, id: Date.now() });
    setOpen(true);
  }, []);
  const api = useMemo(() => ({ toast }), [toast]);
  return (
    <Ctx.Provider value={api}>
      {children}
      <Snackbar key={t?.id} open={open} autoHideDuration={6000} onClose={() => setOpen(false)} anchorOrigin={{ vertical: 'bottom', horizontal: 'left' }}>
        <Alert severity={t?.severity ?? 'info'} variant="filled" onClose={() => setOpen(false)} sx={{ maxWidth: 560 }}>
          {t?.message}
        </Alert>
      </Snackbar>
    </Ctx.Provider>
  );
}

export function SectionTitle({ children, hint }: { children: ReactNode; hint?: ReactNode }) {
  return (
    <>
      <Typography variant="subtitle1" sx={{ fontWeight: 600, mt: 1 }}>{children}</Typography>
      {hint ? <Typography variant="body2" color="text.secondary" sx={{ mb: 1 }}>{hint}</Typography> : null}
    </>
  );
}
