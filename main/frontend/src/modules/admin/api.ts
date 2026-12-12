/** Typed access to the MAIN-PLAT admin / settings / audit endpoints (docs/05 §7) used by the Administration pages. */
import { useMutation, useQueryClient, type UseMutationOptions } from '@tanstack/react-query';
import { api, ApiError } from '@/lib/http';
import type { PermissionDef } from './lib/permissions';
import type { ConfigSetting, OrderRule } from './lib/settings';

export interface OrgScope {
  unit_id: string;
  level: string;
  name: string;
}

export interface AdminUser {
  id: number;
  username: string;
  email: string | null;
  full_name: string | null;
  is_active: boolean;
  roles: string[];
  scope: OrgScope | null;
  last_login_at: string | null;
  created_at: string | null;
  locked_until: string | null;
}

export interface AdminRole {
  name: string;
  description: string | null;
  is_system: boolean;
  permissions: string[];
  user_count: number;
}

export interface OrgUnit {
  unit_id: string;
  name: string;
  level: string;
  parent_unit_id: string | null;
}

export interface AuditRow {
  id: number;
  ts: string;
  actor_id: number | null;
  actor_name: string | null;
  action: string;
  entity_type: string | null;
  entity_id: string | null;
  before: unknown;
  after: unknown;
  ip: string | null;
  outcome: 'success' | 'failure' | 'denied' | string;
  request_id: string | null;
  detail: unknown;
}

export interface AuditFacets {
  actions: string[];
  entity_types: string[];
  actors?: string[];
  outcomes?: string[];
}

export interface ConfigResponse {
  items: ConfigSetting[];
  order_rules?: OrderRule[];
  mask?: string;
}

export interface RolesResponse {
  items: AdminRole[];
}
export interface PermissionsResponse {
  items: PermissionDef[];
}

export type AuditFilters = {
  actor?: string;
  action?: string;
  entity_type?: string;
  entity_id?: string;
  outcome?: string;
  q?: string;
  from?: string;
  to?: string;
};

/** Drop empty filter values so they never reach the query string. */
export function cleanParams<T extends Record<string, unknown>>(p: T): Partial<T> {
  const out: Record<string, unknown> = {};
  for (const [k, v] of Object.entries(p)) if (v !== undefined && v !== null && v !== '') out[k] = v;
  return out as Partial<T>;
}

/**
 * Download a server-generated file (audit export) through the authenticated axios client.
 * The browser cannot attach the bearer token to a plain <a href>, so the bytes are fetched as a Blob first.
 */
export async function downloadFile(url: string, params: Record<string, unknown>, fallbackName: string): Promise<{ filename: string; bytes: number }> {
  // 401 stays an error so the shared interceptor can refresh the token and retry; other statuses are decoded here
  const res = await api.get<Blob>(url, { params, responseType: 'blob', validateStatus: (st) => st !== 401 });
  if (res.status >= 400) {
    let code = 'http_error';
    let message = `Export failed (HTTP ${res.status}).`;
    try {
      const body = JSON.parse(await res.data.text());
      if (body?.error) {
        code = body.error.code ?? code;
        message = body.error.message ?? message;
      }
    } catch {
      /* body was not JSON */
    }
    throw new ApiError(res.status, code, message);
  }
  const dispo = String(res.headers['content-disposition'] ?? '');
  const filename = /filename="?([^";]+)"?/i.exec(dispo)?.[1] ?? fallbackName;
  const href = URL.createObjectURL(res.data);
  const a = document.createElement('a');
  a.href = href;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(href), 10_000);
  return { filename, bytes: res.data.size };
}

/**
 * Mutation + cache invalidation: after success every query whose key starts with one of `invalidate`
 * (the URL strings used by `useApiQuery`) is refetched.
 */
export function useAdminMutation<TVars, TData = unknown>(
  fn: (vars: TVars) => Promise<TData>,
  invalidate: string[],
  options?: Omit<UseMutationOptions<TData, Error, TVars>, 'mutationFn'>,
) {
  const qc = useQueryClient();
  return useMutation<TData, Error, TVars>({
    ...options,
    mutationFn: fn,
    onSuccess: async (...args) => {
      await Promise.all(invalidate.map((k) => qc.invalidateQueries({ queryKey: [k] })));
      return options?.onSuccess?.(...args);
    },
  });
}

export const adminApi = {
  createUser: (body: Record<string, unknown>) => api.post<AdminUser>('/admin/users', body).then((r) => r.data),
  updateUser: (id: number, body: Record<string, unknown>) => api.put<AdminUser>(`/admin/users/${id}`, body).then((r) => r.data),
  setUserRoles: (id: number, roles: string[]) => api.put<AdminUser>(`/admin/users/${id}/roles`, { roles }).then((r) => r.data),
  deleteUser: (id: number) => api.delete(`/admin/users/${id}`).then((r) => r.data),
  activateUser: (id: number) => api.post<AdminUser>(`/admin/users/${id}/activate`).then((r) => r.data),
  deactivateUser: (id: number) => api.post<AdminUser>(`/admin/users/${id}/deactivate`).then((r) => r.data),
  unlockUser: (id: number) => api.post<AdminUser>(`/admin/users/${id}/unlock`).then((r) => r.data),
  revokeSessions: (id: number) => api.post(`/admin/users/${id}/revoke-sessions`).then((r) => r.data),
  resetPassword: (id: number, new_password: string) => api.post(`/admin/users/${id}/reset-password`, { new_password }).then((r) => r.data),
  createRole: (body: { name: string; description?: string; permissions: string[]; note?: string }) => api.post<AdminRole>('/admin/roles', body).then((r) => r.data),
  updateRole: (name: string, body: { description?: string; permissions?: string[]; note?: string }) => api.put<AdminRole>(`/admin/roles/${name}`, body).then((r) => r.data),
  deleteRole: (name: string, note?: string) => api.delete(`/admin/roles/${name}`, { params: note ? { note } : undefined }).then((r) => r.data),
  saveSettings: (values: Record<string, unknown>) => api.put('/settings', { values }).then((r) => r.data),
};
