import { create } from 'zustand'

export type SimRole = 'sim_admin' | 'sim_operator' | 'sim_viewer'

export interface SimUser {
  id?: number | string
  username: string
  role: SimRole | string
  full_name?: string
}

const KEY = 'sim-portal-session'

function load(): { token: string | null; user: SimUser | null } {
  try {
    const raw = localStorage.getItem(KEY)
    if (raw) {
      const p = JSON.parse(raw)
      if (p?.token && p?.user) return { token: p.token, user: p.user }
    }
  } catch {
    /* storage unavailable — fine */
  }
  return { token: null, user: null }
}

interface AuthState {
  token: string | null
  user: SimUser | null
  setSession: (token: string, user: SimUser) => void
  setUser: (user: SimUser) => void
  logout: () => void
}

export const useAuth = create<AuthState>((set, get) => ({
  ...load(),
  setSession: (token, user) => {
    try {
      localStorage.setItem(KEY, JSON.stringify({ token, user }))
    } catch {
      /* ignore */
    }
    set({ token, user })
  },
  setUser: (user) => {
    const token = get().token
    if (token) {
      try {
        localStorage.setItem(KEY, JSON.stringify({ token, user }))
      } catch {
        /* ignore */
      }
    }
    set({ user })
  },
  logout: () => {
    try {
      localStorage.removeItem(KEY)
    } catch {
      /* ignore */
    }
    set({ token: null, user: null })
  },
}))

/** RBAC: sim_admin = everything · sim_operator = run/scenarios/switching/history · sim_viewer = read-only. */
export function permissionsFor(role: string | undefined) {
  const admin = role === 'sim_admin'
  const operator = role === 'sim_operator'
  return {
    isAdmin: admin,
    canControl: admin || operator, // sim start/stop, scenarios, switching, history, ack, receiver-config
    canConfigure: admin, // network config / regenerate
    canAdmin: admin, // users, api keys
  }
}

export function usePermissions() {
  const role = useAuth((s) => s.user?.role)
  return permissionsFor(role)
}
