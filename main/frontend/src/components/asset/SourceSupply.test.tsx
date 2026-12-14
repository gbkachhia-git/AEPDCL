import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { stubApi } from '@/test/axiosStub';
import { pluralLabel } from './AssetDetailPanel';
import { SourceSupply, type SourceSupplyData } from './SourceSupply';

function mount(assetType: string, data: Partial<SourceSupplyData> | 422) {
  const stub = stubApi((req) => {
    if (!req.url.includes('/loadflow/asset-sources')) return { status: 200, data: {} };
    return data === 422
      ? { status: 422, data: { error: { code: 'not_converged', message: 'did not converge' } } }
      : { status: 200, data: { asset_id: 'DT-0079', asset_type: assetType, basis: 'load', p_mw: 0.35, sources: [], note: null, ...data } };
  });
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={qc}><SourceSupply assetId="DT-0079" assetType={assetType} /></QueryClientProvider>);
  return stub;
}

afterEach(() => undefined);

describe('SourceSupply', () => {
  it('shows each source with its share, kind and the calculated label', async () => {
    const stub = mount('distribution_transformer', {
      sources: [{ source: 'GRID-SS04', kind: 'grid', p_mw: 0.2366, share_pct: 66.7 }, { source: 'SOL-01', kind: 'solar', p_mw: 0.1183, share_pct: 33.3 }],
    });
    expect(await screen.findByText(/GRID-SS04/)).toBeInTheDocument();
    expect(screen.getByText(/SOL-01 · solar/)).toBeInTheDocument();
    expect(screen.getByText(/66\.7 %/)).toBeInTheDocument();
    expect(screen.getByText(/33\.3 %/)).toBeInTheDocument();
    expect(screen.getAllByText(/calculated/i).length).toBeGreaterThan(0);
    expect(stub.seen.some((r) => r.url.includes('/loadflow/asset-sources') && r.params?.asset_id === 'DT-0079')).toBe(true);
    stub.restore();
  });

  it('explains an open tie by listing the source on each side', async () => {
    const stub = mount('switch', {
      basis: 'open_point', p_mw: 0, note: 'Open point: no power crosses it now.', tie: { feeder_a: 'FDR-SS01-02', feeder_b: 'FDR-SS01-03' },
      ends: [{ bus: 'DT-0008.HV', sources: [{ source: 'GRID-SS01', kind: 'grid', p_mw: null, share_pct: 100 }] }, { bus: 'DT-0012.HV', sources: [{ source: 'GRID-SS02', kind: 'grid', p_mw: null, share_pct: 100 }] }],
    });
    expect(await screen.findByText(/Tie point between/)).toBeInTheDocument();
    expect(screen.getByText(/GRID-SS01/)).toBeInTheDocument();
    expect(screen.getByText(/GRID-SS02/)).toBeInTheDocument();
    expect(screen.getByText(/Open point: no power crosses it now/)).toBeInTheDocument();
    stub.restore();
  });

  it('lists the tie points of a feeder as alternate supply', async () => {
    const stub = mount('feeder', {
      basis: 'flow', sources: [{ source: 'GRID-SS01', kind: 'grid', p_mw: 0.7, share_pct: 100 }],
      alternates: [{ tie_id: 'SW-TIE-001', state: 'open', other_feeder: 'FDR-SS01-03', other_feeder_p_mw: 0.5, other_feeder_sources: [{ source: 'GRID-SS01', kind: 'grid', p_mw: 0.5, share_pct: 100 }] }],
    });
    expect(await screen.findByText('SW-TIE-001')).toBeInTheDocument();
    expect(screen.getByText(/Back-feed would come from: GRID-SS01 100 %/)).toBeInTheDocument();
    stub.restore();
  });

  it('degrades to a plain message when the load flow is unavailable, and skips unsupported types', async () => {
    const stub = mount('distribution_transformer', 422);
    expect(await screen.findByText(/not available for this asset right now/)).toBeInTheDocument();
    stub.restore();
    const s2 = mount('weather_station', {});
    expect(s2.seen.length).toBe(0);
    s2.restore();
  });
});

describe('pluralLabel', () => {
  it('pluralises asset type words properly', () => {
    expect(pluralLabel('switch', 3)).toBe('switches');
    expect(pluralLabel('smart meter', 40)).toBe('smart meters');
    expect(pluralLabel('busbar', 1)).toBe('busbar');
  });
});
