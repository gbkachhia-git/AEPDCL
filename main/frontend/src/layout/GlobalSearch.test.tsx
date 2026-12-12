import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';
import { afterEach, describe, expect, it } from 'vitest';
import { stubApi } from '@/test/axiosStub';
import { GlobalSearch } from './GlobalSearch';

// Shape of the real MAIN-PLAT `GET /assets/search` rows (kind/id/asset_id/asset_type/name/feeder_id/substation_id/lat/lon).
const HITS = [
  { kind: 'asset', id: 'DT-0042', asset_id: 'DT-0042', asset_type: 'distribution_transformer', name: 'Mock DT 0042', feeder_id: 'FDR-SS01-01', substation_id: 'SS01', lat: 23.0, lon: 72.5 },
  { kind: 'asset', id: 'DT-0043', asset_id: 'DT-0043', asset_type: 'distribution_transformer', name: 'Mock DT 0043', feeder_id: 'FDR-SS01-01', substation_id: 'SS01', lat: 23.0, lon: 72.5 },
];
const PAGE = { items: HITS, query: 'DT' };

const Where = () => <div data-testid="where">{useLocation().pathname}</div>;
const setup = () =>
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter initialEntries={['/start']}>
        <GlobalSearch />
        <Routes>
          <Route path="*" element={<Where />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );

let restore: () => void = () => undefined;
afterEach(() => restore());

describe('GlobalSearch', () => {
  it('does not query until 2 characters are typed, then calls /assets/search?q=&limit= and lists hits', async () => {
    const stub = stubApi(() => ({ status: 200, data: PAGE }));
    restore = stub.restore;
    const user = userEvent.setup();
    setup();
    const box = screen.getByRole('combobox', { name: /search assets/i });
    await user.type(box, 'D');
    await new Promise((r) => setTimeout(r, 400));
    expect(stub.seen).toHaveLength(0);

    await user.type(box, 'T');
    expect(await screen.findByText('DT-0042')).toBeInTheDocument();
    expect(screen.getByText('DT-0043')).toBeInTheDocument();
    expect(stub.seen).toHaveLength(1); // debounced: one request for "DT", not one per keystroke
    expect(stub.seen[0]).toMatchObject({ method: 'GET', url: '/assets/search', params: { q: 'DT', limit: 8 } });
  });

  it('selecting a hit deep-links to /assets/:asset_id', async () => {
    restore = stubApi(() => ({ status: 200, data: PAGE })).restore;
    const user = userEvent.setup();
    setup();
    await user.type(screen.getByRole('combobox', { name: /search assets/i }), 'DT');
    await user.click(await screen.findByText('DT-0042'));
    await waitFor(() => expect(screen.getByTestId('where')).toHaveTextContent('/assets/DT-0042'));
  });

  it('consumer hits show the consumer id and open the linked meter/DT asset', async () => {
    restore = stubApi(() => ({ status: 200, data: { query: 'CON', items: [{ kind: 'consumer', id: 'CON-000007', asset_id: 'MTR-000007', asset_type: 'consumer', name: 'Society 7' }] } })).restore;
    const user = userEvent.setup();
    setup();
    await user.type(screen.getByRole('combobox', { name: /search assets/i }), 'CON');
    expect(await screen.findByText('CON-000007')).toBeInTheDocument();
    expect(screen.getByText(/Consumer → MTR-000007/)).toBeInTheDocument();
    await user.click(screen.getByText('CON-000007'));
    await waitFor(() => expect(screen.getByTestId('where')).toHaveTextContent('/assets/MTR-000007'));
  });

  it('accepts a bare array response as well as the {items} envelope', async () => {
    restore = stubApi(() => ({ status: 200, data: HITS })).restore;
    const user = userEvent.setup();
    setup();
    await user.type(screen.getByRole('combobox', { name: /search assets/i }), 'DT');
    expect(await screen.findByText('DT-0043')).toBeInTheDocument();
  });

  it('shows an honest message when the search endpoint fails (e.g. 404 while the module is not deployed)', async () => {
    restore = stubApi(() => ({ status: 404, data: { error: { code: 'not_found', message: 'Not Found' } } })).restore;
    const user = userEvent.setup();
    setup();
    await user.type(screen.getByRole('combobox', { name: /search assets/i }), 'DT');
    expect(await screen.findByText('Search is unavailable right now')).toBeInTheDocument();
  });

  it('shows "No assets found" for an empty result', async () => {
    restore = stubApi(() => ({ status: 200, data: { items: [], total: 0, page: 1, page_size: 8 } })).restore;
    const user = userEvent.setup();
    setup();
    await user.type(screen.getByRole('combobox', { name: /search assets/i }), 'zz');
    expect(await screen.findByText('No assets found')).toBeInTheDocument();
  });
});
