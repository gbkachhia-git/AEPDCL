import { create } from 'zustand';
import type { LiveFrame } from '@/lib/liveSocket';

export interface AlertNote {
  id: string;
  severity: string;
  title: string;
  assetId?: string;
  ts: string;
  read: boolean;
  cleared: boolean;
}

const MAX_NOTES = 50;

/** Defensive extraction: the alert payload fields are owned by the INTEG module and may evolve. */
export function alertFrameToNote(frame: LiveFrame): Omit<AlertNote, 'read'> | null {
  const a = (frame.alert ?? null) as Record<string, any> | null;
  if (!a || typeof a !== 'object') return null;
  const id = a.id ?? a.alert_id ?? a.alertId;
  if (id == null) return null;
  const title = a.title ?? a.message ?? a.alert_type ?? a.category ?? a.type ?? 'Alert';
  const assetId = a.asset_id ?? a.asset?.asset_id ?? undefined;
  const ts = a.raised_at ?? a.created_at ?? a.ts ?? new Date().toISOString();
  return {
    id: String(id),
    severity: String(a.severity ?? 'info'),
    title: String(title),
    assetId: assetId ? String(assetId) : undefined,
    ts: String(ts),
    cleared: frame.type === 'alert_cleared' || a.state === 'cleared' || a.status === 'resolved',
  };
}

interface NotificationsState {
  items: AlertNote[];
  ingest: (frame: LiveFrame) => void;
  markAllRead: () => void;
  clear: () => void;
}

export const useNotifications = create<NotificationsState>((set) => ({
  items: [],
  ingest(frame) {
    if (frame.type !== 'alert_new' && frame.type !== 'alert_update' && frame.type !== 'alert_cleared') return;
    const note = alertFrameToNote(frame);
    if (!note) return;
    set((s) => {
      const idx = s.items.findIndex((n) => n.id === note.id);
      if (idx >= 0) {
        const next = s.items.slice();
        next[idx] = { ...next[idx], ...note, read: next[idx].read };
        return { items: next };
      }
      if (frame.type !== 'alert_new') return s; // update/clear for an alert we never saw: ignore
      return { items: [{ ...note, read: false }, ...s.items].slice(0, MAX_NOTES) };
    });
  },
  markAllRead: () => set((s) => ({ items: s.items.map((n) => ({ ...n, read: true })) })),
  clear: () => set({ items: [] }),
}));
