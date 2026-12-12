import { create } from 'zustand'

export type ThemeMode = 'light' | 'dark'
const KEY = 'sim-portal-theme'

function initial(): ThemeMode {
  try {
    const v = localStorage.getItem(KEY)
    if (v === 'light' || v === 'dark') return v
  } catch {
    /* ignore */
  }
  return typeof window !== 'undefined' && window.matchMedia?.('(prefers-color-scheme: light)').matches ? 'light' : 'dark'
}

interface UiState {
  mode: ThemeMode
  toggle: () => void
}

export const useUi = create<UiState>((set, get) => ({
  mode: initial(),
  toggle: () => {
    const next: ThemeMode = get().mode === 'dark' ? 'light' : 'dark'
    try {
      localStorage.setItem(KEY, next)
    } catch {
      /* ignore */
    }
    set({ mode: next })
  },
}))
