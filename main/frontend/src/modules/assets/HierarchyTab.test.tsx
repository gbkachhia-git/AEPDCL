import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it } from 'vitest';
import { stubApi } from '@/test/axiosStub';
import { HierarchyTab } from './HierarchyTab';

// Shape of GET /hierarchy/tree and /org-units after the Region level was added (DISCOM → Region → Zone → …).
const counts = { substations: 10, feeders: 50, distribution_transformers: 200 };
const node = (node_id: string, type: string, label: string, child_count = 1, children: unknown = null) => ({ node_id, kind: 'org', type, label, counts, child_count, children });
const ROOT = node('DISCOM-01', 'discom', 'MSEDCL (synthetic demo)', 1, [node('R1', 'region', 'Pune Region')]);
const LABELS = { discom: 'DISCOM', region: 'Region', zone: 'Zone (MSEDCL)', circle: 'Circle', division: 'Division', subdivision: 'Sub-division' };

let restore: () => void = () => undefined;
afterEach(() => restore());

describe('HierarchyTab', () => {
  it('shows the Region level (with the API label) and lazily expands region → zone', async () => {
    const stub = stubApi((req) => {
      if (req.url === '/org-units') return { status: 200, data: { items: [], level_labels: LABELS } };
      if (req.url === '/hierarchy/tree' && req.params?.root === 'R1') return { status: 200, data: { nodes: [{ ...node('R1', 'region', 'Pune Region', 2), children: [node('Z1', 'zone', 'Pune Zone'), node('Z2', 'zone', 'Baramati Zone')] }] } };
      if (req.url === '/hierarchy/tree') return { status: 200, data: { nodes: [ROOT], level_labels: LABELS } };
      return { status: 404 };
    });
    restore = stub.restore;
    const user = userEvent.setup();
    render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><HierarchyTab onOpen={() => undefined} /></QueryClientProvider>);
    expect(await screen.findByText('Pune Region')).toBeTruthy();
    expect((await screen.findAllByText('Region')).length).toBeGreaterThan(0); // level chip on the node
    await user.click(screen.getByRole('button', { name: /expand/i }));
    await waitFor(() => expect(screen.getByText('Pune Zone')).toBeTruthy());
    expect(screen.getByText('Baramati Zone')).toBeTruthy();
    expect((await screen.findAllByText('Zone (MSEDCL)')).length).toBeGreaterThan(0); // label from level_labels, not the constant
    expect(stub.seen.some((r) => r.url === '/hierarchy/tree' && r.params?.root === 'R1')).toBe(true);
  });
});
