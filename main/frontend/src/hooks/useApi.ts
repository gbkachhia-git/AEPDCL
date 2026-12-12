import { useMemo } from 'react';
import { useQuery, type QueryKey, type UseQueryOptions } from '@tanstack/react-query';
import { api, type Paged } from '@/lib/http';

type Params = Record<string, unknown> | undefined;

/** Thin typed helpers over the shared axios instance (bearer token + refresh handled by interceptors). */
export function useApi() {
  return useMemo(
    () => ({
      client: api,
      get: <T,>(url: string, params?: Params) => api.get<T>(url, { params }).then((r) => r.data),
      post: <T,>(url: string, body?: unknown, params?: Params) => api.post<T>(url, body, { params }).then((r) => r.data),
      put: <T,>(url: string, body?: unknown) => api.put<T>(url, body).then((r) => r.data),
      patch: <T,>(url: string, body?: unknown) => api.patch<T>(url, body).then((r) => r.data),
      del: <T,>(url: string, params?: Params) => api.delete<T>(url, { params }).then((r) => r.data),
    }),
    [],
  );
}

type QOpts<T> = Omit<UseQueryOptions<T, Error, T, QueryKey>, 'queryKey' | 'queryFn'>;

/** GET `url` with `params`; the query key is `[url, params]` so changing params refetches. */
export function useApiQuery<T>(url: string, params?: Params, options?: QOpts<T>) {
  return useQuery<T, Error, T, QueryKey>({
    queryKey: [url, params ?? null],
    queryFn: ({ signal }) => api.get<T>(url, { params, signal }).then((r) => r.data),
    ...options,
  });
}

export interface PagedQueryArgs {
  page: number; // 0-based in the UI; sent 1-based
  pageSize: number;
  sort?: { field: string; dir: 'asc' | 'desc' } | null;
  params?: Record<string, unknown>;
}

/**
 * Server-paged list (docs/02 §6 envelope `{items,total,page,page_size}`). `page` is sent 1-based.
 * Sort follows the MAIN-PLAT convention: a single `sort=<field>` param, prefixed with `-` for descending (`sort=-name`).
 */
export function usePagedQuery<T>(url: string, args: PagedQueryArgs, options?: QOpts<Paged<T>>) {
  const params = {
    ...args.params,
    page: args.page + 1,
    page_size: args.pageSize,
    ...(args.sort ? { sort: `${args.sort.dir === 'desc' ? '-' : ''}${args.sort.field}` } : {}),
  };
  return useApiQuery<Paged<T>>(url, params, { placeholderData: (prev) => prev, ...options });
}
