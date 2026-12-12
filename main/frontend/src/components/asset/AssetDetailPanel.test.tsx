import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { PanelData } from '@/modules/gis/api';
import { stubApi } from '@/test/axiosStub';

// ECharts and the WebSocket are not what is under test here
vi.mock('@/components/EChart', () => ({ EChart: ({ ariaLabel }: { ariaLabel?: string }) => <div data-testid="chart" aria-label={ariaLabel} /> }));
vi.mock('@/hooks/useLive', () => ({ useLive: () => ({ status: 'idle' }), useLiveStatus: () => ({ status: 'idle' }) }));
// only the SLD module "exists" in this test: links to modules that are not registered must not be offered (no dead buttons)
vi.mock('@/modules/registry', () => ({ isRegistered: (p: string) => p === '/sld' }));

import { AssetDetailPanel } from './AssetDetailPanel';

const base: PanelData = {
  asset_id: 'DT-0042',
  name: 'DT-0042 500 kVA residential DT',
  asset_type: 'distribution_transformer',
  status: 'in_service',
  synthetic: true,
  substation: { asset_id: 'SS04', asset_type: 'substation', name: 'SS04 Naroda' },
  feeder: { asset_id: 'FDR-SS04-02', asset_type: 'feeder', name: 'Feeder 02' },
  org_path: [{ unit_id: 'Z1', name: 'Zone 1', level: 'zone' }, { unit_id: 'Z1-C2', name: 'Circle 1.2', level: 'circle' }],
  voltage_kv: 11,
  rated_kva: 500,
  rated_a: 656,
  rated_kw: null,
  phases: 3,
  lat: 23.1,
  lon: 72.6,
  health_score: 74,
  commissioned_on: null,
  attrs: {},
  upstream: [{ asset_id: 'FDR-SS04-02', asset_type: 'feeder', name: 'Feeder 02', connection_type: 'feeds', state: 'closed' }],
  downstream: [{ asset_id: 'MTR-000421', asset_type: 'smart_meter', name: 'Meter 421', depth: 1 }],
  downstream_counts: { smart_meter: 10 },
  downstream_total: 10,
  consumer_count: 10,
  live: {
    ts: '2026-11-12T10:00:00Z',
    last_seen_at: '2026-11-12T10:00:02Z',
    age_s: 4,
    stale: false,
    quality: 'good',
    origin: 'SIM-SCADA',
    data_class: 'measured',
    values: { v_r: 229.4, v_y: 228.1, v_b: 230.2, i_r: 640.2, p_kw: 412.5, q_kvar: 120.3, pf: 0.96, v_pu: 0.987, loading_pct: 92.4, temp_c: 71.3, energy_kwh: 1234567 },
  },
  status_snapshot: { cls: 'high', comm: 'ok', de: false, loading_pct: 92.4, v_pu: 0.987, loading_class: 'high', voltage_class: 'normal', p_kw: 412.5, ts: null, age_s: 4, position: null, color: '#f08a24', switch_state: null },
  alarms: [],
  alarms_available: true,
  outage: null,
  open_maintenance: 0,
  next_maintenance_due: null,
  links: { gis: '/gis?select=DT-0042', sld: '/sld?asset=DT-0042', loadflow: '/loadflow?asset=DT-0042', rms: '/rms?asset=DT-0042', asset: '/assets/DT-0042' },
  data_class: 'measured',
  as_of: '2026-11-12T10:00:05Z',
};

function mount(panel: Partial<PanelData> | 404, props: Partial<React.ComponentProps<typeof AssetDetailPanel>> = {}) {
  const stub = stubApi((req) => {
    if (req.url.includes('/gis/asset/')) return panel === 404 ? { status: 404, data: { error: { code: 'not_found', message: 'nope' } } } : { status: 200, data: { ...base, ...panel } };
    if (req.url.includes('/telemetry/series')) {
      const f = String(req.params?.fields ?? 'loading_pct');   // answer with the requested measurement, like the real API
      return { status: 200, data: { points: [{ ts: '2026-11-12T09:00:00Z', [f]: 80 }, { ts: '2026-11-12T10:00:00Z', [f]: 92 }], bucket: '1m', data_class: 'measured' } };
    }
    return { status: 200, data: {} };
  });
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const utils = render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <AssetDetailPanel assetId="DT-0042" {...props} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return { ...utils, stub };
}

afterEach(() => vi.restoreAllMocks());

describe('AssetDetailPanel', () => {
  it('shows identity, connectivity, rating, status class and the loading value', async () => {
    const { stub } = mount({});
    expect((await screen.findAllByText('DT-0042 500 kVA residential DT')).length).toBeGreaterThan(0); // header + identity row
    expect(screen.getByText('High')).toBeInTheDocument(); // status chip uses the server class
    expect(screen.getByRole('meter', { name: /loading percentage/i })).toHaveAttribute('aria-valuenow', '92');
    expect(screen.getByText('92.4 %')).toBeInTheDocument();
    expect(screen.getByText('SS04')).toBeInTheDocument();
    for (const link of screen.getAllByRole('link', { name: 'FDR-SS04-02' })) expect(link).toHaveAttribute('href', '/assets/FDR-SS04-02');
    expect(screen.getByText(/500 kVA · 656 A/)).toBeInTheDocument();
    expect(screen.getByText(/10 smart meters/)).toBeInTheDocument();
    expect(screen.getByText('Synthetic')).toBeInTheDocument();
    stub.restore();
  });

  it('renders every live measurement group with units, and labels the data class', async () => {
    const { stub } = mount({});
    await screen.findByText('Live measurements');
    for (const label of ['Voltage', 'Current', 'Power', 'Energy & quality', 'Equipment']) expect(screen.getByText(label)).toBeInTheDocument();
    expect(screen.getByText('229.4')).toBeInTheDocument();
    expect(screen.getByText('0.987')).toBeInTheDocument();
    expect(screen.getByText('412.5')).toBeInTheDocument();
    expect(screen.getByText('Measured · Sim')).toBeInTheDocument();
    stub.restore();
  });

  it('never invents numbers for an asset that has not reported', async () => {
    const { stub } = mount({ live: null, status_snapshot: { ...base.status_snapshot, cls: 'no_comms', comm: 'none', loading_pct: null, v_pu: null, color: '#8b95a1' } });
    expect(await screen.findByText(/No telemetry has been received/)).toBeInTheDocument();
    expect(screen.getByText('No communication')).toBeInTheDocument();
    expect(screen.getByText('Never reported')).toBeInTheDocument();
    expect(screen.queryByRole('meter')).not.toBeInTheDocument();
    expect(screen.queryByTestId('chart')).not.toBeInTheDocument();
    stub.restore();
  });

  it('shows an outage banner and active alarms; says so when the alert feed is unavailable', async () => {
    const { stub, unmount } = mount({
      outage: { outage_id: 'DERIVED-FDR-SS04-02', source: 'telemetry (supply state)', since: '2026-11-12T09:41:00Z', affected_consumers: 40 },
      alarms: [{ id: 7, category: 'overloading', severity: 'critical', title: 'DT-0042 loading 118 %', state: 'open', raised_at: '2026-11-12T09:50:00Z', value: 118, threshold: 100, unit: '%' }],
    });
    expect(await screen.findByText(/Outage/)).toBeInTheDocument();
    expect(screen.getByText(/40 consumers affected/)).toBeInTheDocument();
    expect(screen.getByText('DT-0042 loading 118 %')).toBeInTheDocument();
    expect(screen.getByText(/Active alarms \(1\)/)).toBeInTheDocument();
    unmount();
    stub.restore();
    const second = mount({ alarms_available: false });
    expect(await screen.findByText(/Alert feed not available yet/)).toBeInTheDocument();
    second.stub.restore();
  });

  it('colours a switch by position and offers the trend only when there is history', async () => {
    const { stub } = mount({
      asset_type: 'switch',
      name: 'SW-TIE-001',
      live: null,
      status_snapshot: { ...base.status_snapshot, cls: 'warning', comm: 'n/a', position: 'closed', loading_pct: null, v_pu: null, color: '#e6c229', switch_state: 'closed' },
    });
    expect(await screen.findByText('Position: closed')).toBeInTheDocument();
    expect(screen.getByText('Warning')).toBeInTheDocument();
    expect(screen.getByText(/No history/)).toBeInTheDocument();
    stub.restore();
  });

  it('fetches the trend for the selected measurement and range', async () => {
    const user = userEvent.setup();
    const { stub } = mount({});
    await screen.findByText('Historical trend');
    await waitFor(() => expect(stub.seen.some((r) => r.url.includes('/telemetry/series') && r.params?.fields === 'loading_pct' && r.params?.range === '6h')).toBe(true));
    await user.click(screen.getByRole('button', { name: '24h' }));
    await waitFor(() => expect(stub.seen.some((r) => r.url.includes('/telemetry/series') && r.params?.range === '24h')).toBe(true));
    await user.click(screen.getByRole('button', { name: 'Voltage pu' }));
    await waitFor(() => expect(stub.seen.some((r) => r.params?.fields === 'v_pu')).toBe(true));
    expect(screen.getAllByTestId('chart').length).toBeGreaterThan(0);
    stub.restore();
  });

  it('uses onNavigate for linked assets (map selection) instead of routing away', async () => {
    const onNavigate = vi.fn();
    const user = userEvent.setup();
    const { stub } = mount({}, { onNavigate });
    const feeders = await screen.findAllByRole('button', { name: 'FDR-SS04-02' });   // feeder row + upstream list
    expect(feeders.length).toBeGreaterThanOrEqual(2);
    await user.click(feeders[0]);
    expect(onNavigate).toHaveBeenCalledWith('FDR-SS04-02');
    stub.restore();
  });

  it('shows the supply-path toggle and close button only when handlers are supplied', async () => {
    const onClose = vi.fn();
    const onToggleTrace = vi.fn();
    const user = userEvent.setup();
    const { stub } = mount({}, { onClose, onToggleTrace, showTrace: false });
    const toggle = await screen.findByRole('checkbox', { name: /highlight supply path/i });
    await user.click(toggle);
    expect(onToggleTrace).toHaveBeenCalledWith(true);
    await user.click(screen.getByRole('button', { name: /close panel/i }));
    expect(onClose).toHaveBeenCalled();
    stub.restore();
  });

  it('offers cross-module links only for modules that are registered', async () => {
    const { stub } = mount({});
    await screen.findByText('Historical trend');
    expect(screen.getByRole('link', { name: 'Single-line diagram' })).toHaveAttribute('href', '/sld?asset=DT-0042');
    expect(screen.queryByRole('link', { name: 'Load flow' })).not.toBeInTheDocument();
    expect(screen.queryByRole('link', { name: 'RMS monitor' })).not.toBeInTheDocument();
    expect(screen.getByRole('link', { name: /Full details/ })).toHaveAttribute('href', '/assets/DT-0042');
    stub.restore();
  });

  it('explains a 404 instead of showing a blank panel', async () => {
    const { stub } = mount(404);
    expect(await screen.findByText(/was not found/)).toBeInTheDocument();
    expect(within(document.body).queryByTestId('asset-detail-panel')).not.toBeInTheDocument();
    stub.restore();
  });
});
