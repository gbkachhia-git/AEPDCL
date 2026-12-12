/**
 * Mounts the global alert pop-ups in their own React root (the shell has no overlay slot for modules, and module files are
 * loaded eagerly at start-up). Skipped in tests/SSR. Themed from the shell's own theme store so dark/light stay consistent.
 */
import { ThemeProvider } from '@mui/material';
import { useMemo } from 'react';
import { createRoot } from 'react-dom/client';
import { buildTheme } from '@/theme/theme';
import { useUi } from '@/stores/ui';
import { AlertPopups } from './AlertPopups';

function PopupRoot() {
  const mode = useUi((s) => s.mode);
  const theme = useMemo(() => buildTheme(mode), [mode]);
  return (
    <ThemeProvider theme={theme}>
      <AlertPopups />
    </ThemeProvider>
  );
}

let mounted = false;

export function mountAlertPopups(): void {
  if (mounted || typeof document === 'undefined' || import.meta.env.MODE === 'test') return;
  mounted = true;
  const start = () => {
    const el = document.createElement('div');
    el.id = 'alert-popups-root';
    document.body.appendChild(el);
    createRoot(el).render(<PopupRoot />);
  };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start, { once: true });
  else start();
}
