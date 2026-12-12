/** Runtime configuration derived from Vite env + window.location. */

const env = import.meta.env as Record<string, string | undefined>;

export const API_BASE: string = (env.VITE_API_BASE || '/api/v1').replace(/\/$/, '');

/** WebSocket endpoint (without token). */
export function wsUrl(): string {
  if (env.VITE_WS_URL) return env.VITE_WS_URL;
  const loc = window.location;
  const proto = loc.protocol === 'https:' ? 'wss:' : 'ws:';
  return `${proto}//${loc.host}/ws/live`;
}

export const TILE_URL: string = env.VITE_TILE_URL || 'https://tile.openstreetmap.org/{z}/{x}/{y}.png';
export const TILE_ATTRIBUTION: string = env.VITE_TILE_ATTRIBUTION || '&copy; OpenStreetMap contributors';

export const DEMO_HINTS: boolean = env.VITE_DEMO_HINTS === 'true';
export const DEMO_PASSWORD: string = env.VITE_DEMO_PASSWORD || 'Demo@12345';

export const APP_NAME = 'DISCOM Grid Intelligence Platform';

/** Safe localStorage accessors (storage can be blocked: private mode, cleared site data...). */
export const safeStorage = {
  get(key: string): string | null {
    try {
      return window.localStorage.getItem(key);
    } catch {
      return null;
    }
  },
  set(key: string, value: string): void {
    try {
      window.localStorage.setItem(key, value);
    } catch {
      /* ignore */
    }
  },
  remove(key: string): void {
    try {
      window.localStorage.removeItem(key);
    } catch {
      /* ignore */
    }
  },
};
