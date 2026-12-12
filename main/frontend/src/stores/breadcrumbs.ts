import { useEffect } from 'react';
import { useLocation } from 'react-router-dom';
import { create } from 'zustand';

interface State {
  labels: Record<string, string>;
  setLabel: (path: string, label: string | null) => void;
}

export const useBreadcrumbStore = create<State>((set) => ({
  labels: {},
  setLabel: (path, label) =>
    set((s) => {
      const next = { ...s.labels };
      if (label) next[path] = label;
      else delete next[path];
      return { labels: next };
    }),
}));

/**
 * Let a detail page name its own breadcrumb, e.g. `useBreadcrumbLabel(asset ? `${asset.asset_id} · ${asset.name}` : null)`.
 * Cleared automatically on unmount.
 */
export function useBreadcrumbLabel(label: string | null | undefined): void {
  const { pathname } = useLocation();
  const setLabel = useBreadcrumbStore((s) => s.setLabel);
  useEffect(() => {
    setLabel(pathname, label ?? null);
    return () => setLabel(pathname, null);
  }, [pathname, label, setLabel]);
}
