import { create } from 'zustand';
import { persist, createJSONStorage } from 'zustand/middleware';

export type ThemeMode = 'light' | 'dark';

interface UiState {
  mode: ThemeMode;
  sidebarCollapsed: boolean;
  mobileNavOpen: boolean;
  setMode: (m: ThemeMode) => void;
  toggleMode: () => void;
  toggleSidebar: () => void;
  setMobileNav: (open: boolean) => void;
}

function initialMode(): ThemeMode {
  try {
    return window.matchMedia?.('(prefers-color-scheme: light)').matches ? 'light' : 'dark';
  } catch {
    return 'dark';
  }
}

export const useUi = create<UiState>()(
  persist(
    (set) => ({
      mode: initialMode(),
      sidebarCollapsed: false,
      mobileNavOpen: false,
      setMode: (mode) => set({ mode }),
      toggleMode: () => set((s) => ({ mode: s.mode === 'dark' ? 'light' : 'dark' })),
      toggleSidebar: () => set((s) => ({ sidebarCollapsed: !s.sidebarCollapsed })),
      setMobileNav: (mobileNavOpen) => set({ mobileNavOpen }),
    }),
    {
      // NOTE: index.html reads `state.mode` from this exact key to avoid a theme flash.
      name: 'discom.ui',
      storage: createJSONStorage(() => localStorage),
      partialize: (s) => ({ mode: s.mode, sidebarCollapsed: s.sidebarCollapsed }),
    },
  ),
);
