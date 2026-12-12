import type { StatusLevel } from '@/lib/status';
import type { ThemeMode } from '@/stores/ui';

/** Design tokens. Status colours come from docs/05 §5 (shared by GIS/SLD/RMS/load-flow views). */
export const palette = {
  dark: {
    bg: '#0a111d',
    paper: '#101a2b',
    paperAlt: '#15213a',
    border: '#1f2d46',
    text: '#e6edf7',
    textMuted: '#93a4bd',
    primary: '#3b9dff',
    secondary: '#22c7b8',
  },
  light: {
    bg: '#f2f5fa',
    paper: '#ffffff',
    paperAlt: '#f7f9fc',
    border: '#dbe2ee',
    text: '#0f1b2d',
    textMuted: '#5a6b85',
    primary: '#1769d6',
    secondary: '#0f9d91',
  },
} as const;

export const sidebar = {
  bg: '#0a1322',
  border: '#17233a',
  text: '#b7c4d9',
  textStrong: '#ffffff',
  active: 'rgba(59,157,255,0.16)',
  activeBar: '#3b9dff',
  hover: 'rgba(255,255,255,0.05)',
} as const;

/** Text colours for status chips/labels — lighter on dark, darker on light, to keep AA contrast. */
export const STATUS_TEXT: Record<ThemeMode, Record<StatusLevel, string>> = {
  dark: {
    normal: '#4cc07f',
    warning: '#f0d24a',
    high: '#ffa24d',
    critical: '#ff7b7b',
    nocomms: '#a3adb9',
    deenergised: '#8d98a8',
  },
  light: {
    normal: '#1f7a43',
    warning: '#8a6d00',
    high: '#b45f06',
    critical: '#b42323',
    nocomms: '#5b6674',
    deenergised: '#374151',
  },
};

export const DATA_CLASS_COLORS = {
  measured: '#3b9dff',
  calculated: '#22c7b8',
  forecast: '#a78bfa',
  ai_inferred: '#e879b9',
  simulator: '#f59e0b',
} as const;

export const SIDEBAR_WIDTH = 248;
export const SIDEBAR_WIDTH_COLLAPSED = 68;
export const TOPBAR_HEIGHT = 56;
