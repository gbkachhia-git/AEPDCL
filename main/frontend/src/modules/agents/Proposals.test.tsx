import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { stubApi } from '@/test/axiosStub';
import { useAuth } from '@/stores/auth';
import type { Proposal } from './api';

vi.mock('@/hooks/useLive', () => ({ useLive: () => ({ status: 'idle' }), useLiveStatus: () => ({ status: 'idle' }) }));

import { ProposalCard } from './Proposals';

const switching: Proposal = {
  id: 'PRP-1',
  type: 'restoration_plan',
  title: 'Restore FDR-SS01-02: open SW-FDR-SS01-02-03 → close CB-SS01-02 → close SW-TIE-001',
  summary: 'Plan restores 100% of consumers.',
  severity: 'critical',
  target_asset_id: 'FDR-SS01-02',
  status: 'pending',
  data_class: 'calculated',
  confidence: 0.9,
  confidence_basis: 'load-flow verified',
  required_permissions: ['ai:approve', 'ops:switch'],
  has_switching: true,
  action_count: 4,
  expires_at: null,
  payload: {
    actions: [
      { type: 'switching', args: { action: 'open', asset_id: 'SW-FDR-SS01-02-03' } },
      { type: 'switching', args: { action: 'close', asset_id: 'CB-SS01-02' } },
      { type: 'switching', args: { action: 'close', asset_id: 'SW-TIE-001' } },
      { type: 'publish', args: { kind: 'restoration_plan', targets: ['OMS', 'SCADA'] } },
    ],
    verify: { type: 'energised', asset_ids: ['DT-0003', 'DT-0004'] },
  },
  expected_impact: { restored_pct: 100, predicted_min_voltage_pu: 0.95, warnings: [] },
  alternatives: [],
};

function setPerms(perms: string[]) {
  useAuth.setState({ status: 'authenticated', user: { id: 1, username: 'u', full_name: 'U', email: null, roles: [], permissions: perms, scope: null } as never });
}

function renderCard(p: Proposal) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <ProposalCard proposalId={p.id} initial={p} defaultOpen />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

let stub: ReturnType<typeof stubApi>;
beforeEach(() => {
  stub = stubApi((req) => {
    if (req.method === 'POST' && req.url.endsWith('/approve')) return { status: 200, data: { proposal: { ...switching, status: 'executing' } } };
    return { status: 200, data: switching };
  });
});
afterEach(() => stub.restore());

describe('ProposalCard governance in the UI', () => {
  it('shows the actions in order, the impact and the verification target', async () => {
    setPerms(['ai:approve', 'ops:switch']);
    renderCard(switching);
    expect(await screen.findByText('Open SW-FDR-SS01-02-03')).toBeInTheDocument();
    expect(screen.getByText('Close CB-SS01-02')).toBeInTheDocument();
    expect(screen.getByText(/Publish "restoration_plan" to OMS \+ SCADA/)).toBeInTheDocument();
    expect(screen.getByText('Predicted min voltage (pu)')).toBeInTheDocument();
    expect(screen.getByText(/Verification after execution/)).toHaveTextContent('DT-0003, DT-0004');
  });

  it('disables Approve (with the reason) for a user without ops:switch', async () => {
    setPerms(['ai:approve']);
    renderCard(switching);
    const btn = await screen.findByRole('button', { name: /approve & execute/i });
    expect(btn).toBeDisabled();
    expect(screen.getByText(/You need the permission: ops:switch/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /reject/i })).toBeEnabled();
  });

  it('disables both decisions for a user without ai:approve', async () => {
    setPerms(['ai:agents:read']);
    renderCard(switching);
    expect(await screen.findByRole('button', { name: /approve & execute/i })).toBeDisabled();
    expect(screen.getByRole('button', { name: /reject/i })).toBeDisabled();
  });

  it('approving posts the decision with the comment — after an explicit confirmation dialog', async () => {
    setPerms(['ai:approve', 'ops:switch']);
    const user = userEvent.setup();
    renderCard(switching);
    await user.click(await screen.findByRole('button', { name: /approve & execute/i }));
    expect(await screen.findByText(/authorises the listed switching operations on the SIMULATED grid/)).toBeInTheDocument();
    expect(stub.seen.some((r) => r.method === 'POST')).toBe(false); // nothing is sent until confirmed
    await user.type(screen.getByLabelText(/comment/i), 'Reviewed the sequence');
    await user.click(screen.getAllByRole('button', { name: /approve & execute/i }).at(-1)!);
    await waitFor(() => expect(stub.seen.some((r) => r.method === 'POST' && r.url === '/agents/proposals/PRP-1/approve')).toBe(true));
  });

  it('rejecting requires a reason', async () => {
    setPerms(['ai:approve']);
    const user = userEvent.setup();
    renderCard(switching);
    await user.click(await screen.findByRole('button', { name: /^reject$/i }));
    const confirm = screen.getAllByRole('button', { name: /^reject$/i }).at(-1)!;
    expect(confirm).toBeDisabled();
    await user.type(screen.getByLabelText(/reason for rejection/i), 'Not today');
    expect(confirm).toBeEnabled();
  });

  it('offers no decision buttons on a decided proposal, and offers re-proposal for a failed one', async () => {
    setPerms(['ai:approve', 'ops:switch', 'ai:agents:run']);
    renderCard({ ...switching, status: 'executed', execution: { status: 'executed', approval_ref: 'APR-1', approved_by: 'operator', actions: [{ index: 0, type: 'switching', status: 'ok' }] } });
    expect(await screen.findByText(/Execution result — approval APR-1 by operator/)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /approve & execute/i })).not.toBeInTheDocument();
  });

  it('shows a re-propose action for failed proposals', async () => {
    setPerms(['ai:approve', 'ai:agents:run']);
    renderCard({ ...switching, status: 'failed', execution: { status: 'failed', actions: [{ index: 0, type: 'switching', status: 'failed', error: 'simulator rejected close CB: closing would energise a faulted section' }] } });
    expect(await screen.findByText(/closing would energise a faulted section/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /re-propose/i })).toBeInTheDocument();
  });
});
