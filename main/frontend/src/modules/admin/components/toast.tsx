import { Alert, Snackbar } from '@mui/material';
import { createContext, useCallback, useContext, useMemo, useState, type ReactNode } from 'react';

type Severity = 'success' | 'info' | 'warning' | 'error';
interface Toast {
  id: number;
  message: string;
  severity: Severity;
}

interface ToastApi {
  success: (m: string) => void;
  error: (m: string) => void;
  info: (m: string) => void;
  warning: (m: string) => void;
}

const noop = () => undefined;
const Ctx = createContext<ToastApi>({ success: noop, error: noop, info: noop, warning: noop });

/** Minimal toast host for the Administration pages (the shell has no global one). One message at a time, bottom-left. */
export function ToastProvider({ children }: { children: ReactNode }) {
  const [toast, setToast] = useState<Toast | null>(null);
  const [open, setOpen] = useState(false);
  const push = useCallback((severity: Severity) => (message: string) => {
    setToast({ id: Date.now() + Math.random(), message, severity });
    setOpen(true);
  }, []);
  const api = useMemo<ToastApi>(() => ({ success: push('success'), error: push('error'), info: push('info'), warning: push('warning') }), [push]);
  return (
    <Ctx.Provider value={api}>
      {children}
      <Snackbar
        key={toast?.id}
        open={open}
        autoHideDuration={toast?.severity === 'error' ? 9000 : 4500}
        onClose={(_, reason) => reason !== 'clickaway' && setOpen(false)}
        anchorOrigin={{ vertical: 'bottom', horizontal: 'left' }}
      >
        <Alert onClose={() => setOpen(false)} severity={toast?.severity ?? 'info'} variant="filled" sx={{ width: '100%', maxWidth: 520 }}>
          {toast?.message}
        </Alert>
      </Snackbar>
    </Ctx.Provider>
  );
}

export const useToast = (): ToastApi => useContext(Ctx);
