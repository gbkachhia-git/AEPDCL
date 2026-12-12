import type { ComponentType, ElementType } from 'react';

/**
 * A UI module ("slice") registered with the shell. A slice adds a folder `src/modules/<name>/` containing a
 * `module.ts` (or `module.tsx`) whose default export is a `ModuleDef` (or an array of them). The shell discovers
 * those files automatically (see registry.ts) — no shell file needs editing.
 */
export interface ModuleDef {
  /** Unique, stable id, e.g. "gis". */
  id: string;
  /** React-Router path pattern, absolute, e.g. "/gis" or "/assets/:assetId". */
  path: string;
  /** Navigation / breadcrumb title. */
  title: string;
  /** MUI icon component (not an element), e.g. `MapIcon`. */
  icon?: ElementType;
  /** Required permission(s) from docs/05 §2. A list means "any of". Omit = any signed-in user. */
  permission?: string | readonly string[];
  /** Left-nav group; unknown groups are appended after the standard order. */
  group?: string;
  /** Sort order inside the group (default 100, then by title). */
  order?: number;
  /** Show in the left nav (default true). Use false for detail routes such as "/assets/:assetId". */
  nav?: boolean;
  /** Show the global time-range picker in the top bar while this module is active. */
  timeRange?: boolean;
  /** Lazy page loader: `() => import('./MyPage')` (default export = page component). */
  component: () => Promise<{ default: ComponentType<any> }>;
  /** Only registered in `npm run dev` builds (component gallery etc.). */
  devOnly?: boolean;
}
