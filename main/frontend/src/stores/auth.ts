import { create } from 'zustand';
import { persist, createJSONStorage } from 'zustand/middleware';
import { rawApi, api, setAuthBridge, toApiError } from '@/lib/http';
import { hasAnyPermission } from '@/lib/permissions';

export interface AuthUser {
  id: number | string;
  username: string;
  full_name?: string | null;
  email?: string | null;
  roles: string[];
  permissions: string[];
  scope?: { unit_id?: string; level?: string } | null;
}

export type AuthStatus = 'idle' | 'loading' | 'authenticated' | 'anonymous';

interface AuthState {
  accessToken: string | null;
  refreshToken: string | null;
  user: AuthUser | null;
  status: AuthStatus;
  login: (username: string, password: string) => Promise<void>;
  logout: () => Promise<void>;
  bootstrap: () => Promise<void>;
  refresh: () => Promise<string | null>;
  can: (required?: string | readonly string[]) => boolean;
}

interface LoginResponse {
  access_token: string;
  refresh_token?: string;
  token_type?: string;
  expires_in?: number;
  user?: Partial<AuthUser>;
}

function normaliseUser(raw: Partial<AuthUser> & Record<string, unknown>): AuthUser {
  return {
    id: (raw.id as number | string) ?? raw.username ?? 'unknown',
    username: String(raw.username ?? ''),
    full_name: (raw.full_name as string | null | undefined) ?? null,
    email: (raw.email as string | null | undefined) ?? null,
    roles: Array.isArray(raw.roles) ? (raw.roles as string[]) : [],
    permissions: Array.isArray(raw.permissions) ? (raw.permissions as string[]) : [],
    scope: (raw.scope as AuthUser['scope']) ?? null,
  };
}

let refreshInFlight: Promise<string | null> | null = null;

export const useAuth = create<AuthState>()(
  persist(
    (set, get) => ({
      accessToken: null,
      refreshToken: null,
      user: null,
      status: 'idle',

      async login(username, password) {
        const { data } = await rawApi.post<LoginResponse>('/auth/login', { username, password }).catch((e) => {
          throw toApiError(e);
        });
        set({ accessToken: data.access_token, refreshToken: data.refresh_token ?? null });
        try {
          const me = await api.get('/auth/me');
          set({ user: normaliseUser(me.data), status: 'authenticated' });
        } catch (e) {
          // Token was issued but the profile could not be loaded: do not leave a half-authenticated session.
          set({ accessToken: null, refreshToken: null, user: null, status: 'anonymous' });
          throw toApiError(e);
        }
      },

      async logout() {
        const token = get().accessToken;
        set({ accessToken: null, refreshToken: null, user: null, status: 'anonymous' });
        if (token) {
          // Best effort; the session is already cleared locally.
          rawApi.post('/auth/logout', null, { headers: { Authorization: `Bearer ${token}` } }).catch(() => undefined);
        }
      },

      async bootstrap() {
        if (!get().accessToken && !get().refreshToken) {
          set({ status: 'anonymous', user: null });
          return;
        }
        set({ status: 'loading' });
        try {
          if (!get().accessToken) await get().refresh();
          const me = await api.get('/auth/me');
          set({ user: normaliseUser(me.data), status: 'authenticated' });
        } catch {
          set({ accessToken: null, refreshToken: null, user: null, status: 'anonymous' });
        }
      },

      refresh() {
        // Single-flight: concurrent 401s share one refresh request.
        if (refreshInFlight) return refreshInFlight;
        const rt = get().refreshToken;
        if (!rt) return Promise.resolve(null);
        refreshInFlight = rawApi
          .post<LoginResponse>('/auth/refresh', { refresh_token: rt })
          .then(({ data }) => {
            set({ accessToken: data.access_token, refreshToken: data.refresh_token ?? rt });
            return data.access_token;
          })
          .catch(() => null)
          .finally(() => {
            refreshInFlight = null;
          });
        return refreshInFlight;
      },

      can(required) {
        return hasAnyPermission(get().user?.permissions, required);
      },
    }),
    {
      name: 'discom.auth',
      storage: createJSONStorage(() => localStorage),
      partialize: (s) => ({ accessToken: s.accessToken, refreshToken: s.refreshToken }),
    },
  ),
);

setAuthBridge({
  getAccessToken: () => useAuth.getState().accessToken,
  refresh: () => useAuth.getState().refresh(),
  onAuthFailure: () => {
    useAuth.setState({ accessToken: null, refreshToken: null, user: null, status: 'anonymous' });
  },
});
