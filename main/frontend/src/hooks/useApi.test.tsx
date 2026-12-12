import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { renderHook, waitFor } from '@testing-library/react';
import type { ReactNode } from 'react';
import { afterEach, describe, expect, it } from 'vitest';
import { stubApi } from '@/test/axiosStub';
import { usePagedQuery } from './useApi';

const wrapper = ({ children }: { children: ReactNode }) => (
  <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>{children}</QueryClientProvider>
);

let restore: () => void = () => undefined;
afterEach(() => restore());

describe('usePagedQuery', () => {
  it('sends 1-based page, page_size, filters and the MAIN-PLAT sort convention (sort=[-]field)', async () => {
    const stub = stubApi(() => ({ status: 200, data: { items: [{ asset_id: 'A' }], total: 1, page: 3, page_size: 25 } }));
    restore = stub.restore;
    const { result } = renderHook(() => usePagedQuery<{ asset_id: string }>('/assets', { page: 2, pageSize: 25, sort: { field: 'name', dir: 'desc' }, params: { type: 'feeder' } }), { wrapper });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(stub.seen[0]).toMatchObject({ url: '/assets', params: { type: 'feeder', page: 3, page_size: 25, sort: '-name' } });
    expect(result.current.data?.items[0].asset_id).toBe('A');
  });

  it('ascending sort has no prefix; no sort sends no sort param', async () => {
    const stub = stubApi(() => ({ status: 200, data: { items: [], total: 0, page: 1, page_size: 10 } }));
    restore = stub.restore;
    const a = renderHook(() => usePagedQuery('/x', { page: 0, pageSize: 10, sort: { field: 'asset_id', dir: 'asc' } }), { wrapper });
    await waitFor(() => expect(a.result.current.isSuccess).toBe(true));
    expect(stub.seen[0].params).toMatchObject({ page: 1, sort: 'asset_id' });

    const b = renderHook(() => usePagedQuery('/y', { page: 0, pageSize: 10 }), { wrapper });
    await waitFor(() => expect(b.result.current.isSuccess).toBe(true));
    expect(stub.seen[1].params).not.toHaveProperty('sort');
  });
});
