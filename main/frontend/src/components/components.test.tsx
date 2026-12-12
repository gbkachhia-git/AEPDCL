import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, it, vi } from 'vitest';
import { AssetLink } from './AssetLink';
import { ConfirmDialog } from './ConfirmDialog';
import { DataClassBadge } from './DataClassBadge';
import { JsonViewer } from './JsonViewer';
import { StatCard } from './StatCard';
import { StatusChip } from './StatusChip';

describe('StatCard', () => {
  it('shows an em dash (never a fake zero) when there is no value', () => {
    render(<StatCard label="Active demand" value={null} />);
    expect(screen.getByText('—')).toBeInTheDocument();
    expect(screen.queryByText('0')).not.toBeInTheDocument();
  });

  it('renders value + unit, and a real 0 is shown as 0 (not hidden)', () => {
    const { rerender } = render(<StatCard label="Outages" value={0} unit="active" />);
    expect(screen.getByText('0')).toBeInTheDocument();
    rerender(<StatCard label="Demand" value="42.7" unit="MW" />);
    expect(screen.getByText('42.7')).toBeInTheDocument();
    expect(screen.getByText('MW')).toBeInTheDocument();
  });

  it('with `to` becomes a link (drill-down); with onClick becomes a button; otherwise is not interactive', async () => {
    const { rerender } = render(
      <MemoryRouter>
        <StatCard label="Overloaded" value={3} to="/alerts?type=overload" />
      </MemoryRouter>,
    );
    expect(screen.getByRole('link', { name: /Overloaded: open details/ })).toHaveAttribute('href', '/alerts?type=overload');

    const onClick = vi.fn();
    rerender(
      <MemoryRouter>
        <StatCard label="Overloaded" value={3} onClick={onClick} />
      </MemoryRouter>,
    );
    await userEvent.click(screen.getByRole('button', { name: /Overloaded: open details/ }));
    expect(onClick).toHaveBeenCalledTimes(1);

    rerender(
      <MemoryRouter>
        <StatCard label="Static" value={1} />
      </MemoryRouter>,
    );
    expect(screen.queryByRole('link')).not.toBeInTheDocument();
    expect(screen.queryByRole('button')).not.toBeInTheDocument();
  });
});

describe('StatusChip / DataClassBadge', () => {
  it('status is conveyed by text, not colour alone', () => {
    render(
      <>
        <StatusChip level="critical" />
        <StatusChip severity="medium" />
        <StatusChip level="nocomms" label="Stale" />
      </>,
    );
    expect(screen.getByText('Critical')).toBeInTheDocument();
    expect(screen.getByText('MEDIUM')).toBeInTheDocument();
    expect(screen.getByText('Stale')).toBeInTheDocument();
  });

  it('labels every provenance class, with a distinct label for simulator-origin measurements', () => {
    render(
      <>
        <DataClassBadge dataClass="measured" />
        <DataClassBadge dataClass="calculated" />
        <DataClassBadge dataClass="forecast" />
        <DataClassBadge dataClass="ai_inferred" />
        <DataClassBadge dataClass="simulator" />
        <DataClassBadge dataClass="measured" origin="simulator" />
      </>,
    );
    for (const t of ['Measured', 'Calculated', 'Forecast', 'AI-inferred', 'Simulator', 'Measured · Sim']) expect(screen.getByText(t)).toBeInTheDocument();
  });
});

describe('ConfirmDialog', () => {
  it('requireText gates the confirm button; a failing async action keeps the dialog open and shows the error', async () => {
    const user = userEvent.setup();
    const onClose = vi.fn();
    const onConfirm = vi.fn().mockRejectedValue(new Error('Delete refused by server'));
    render(<ConfirmDialog open title="Delete asset?" danger requireText="DT-0042" confirmLabel="Delete" onConfirm={onConfirm} onClose={onClose} />);
    const btn = screen.getByRole('button', { name: 'Delete' });
    expect(btn).toBeDisabled();
    await user.type(screen.getByLabelText(/type "DT-0042" to confirm/i), 'DT-0042');
    expect(btn).toBeEnabled();
    await user.click(btn);
    expect(onConfirm).toHaveBeenCalledTimes(1);
    expect(await screen.findByText('Delete refused by server')).toBeInTheDocument();
    expect(onClose).not.toHaveBeenCalled();
  });

  it('closes after a successful confirm', async () => {
    const onClose = vi.fn();
    render(<ConfirmDialog open title="Sure?" onConfirm={async () => undefined} onClose={onClose} />);
    await userEvent.click(screen.getByRole('button', { name: 'Confirm' }));
    await vi.waitFor(() => expect(onClose).toHaveBeenCalled());
  });
});

describe('AssetLink / JsonViewer', () => {
  it('AssetLink deep-links to /assets/:id and encodes unusual ids', () => {
    render(
      <MemoryRouter>
        <AssetLink asset={{ asset_id: 'FDR-SS01-01', asset_type: 'feeder', name: 'Feeder 1' }} />
        <AssetLink asset="SW/TIE 001" />
      </MemoryRouter>,
    );
    expect(screen.getByRole('link', { name: /FDR-SS01-01/ })).toHaveAttribute('href', '/assets/FDR-SS01-01');
    expect(screen.getByRole('link', { name: /SW\/TIE 001/ })).toHaveAttribute('href', '/assets/SW%2FTIE%20001');
  });

  it('JsonViewer shows scalars, collapses beyond the expand depth, and expands on click', async () => {
    render(<JsonViewer data={{ id: 'A1', values: { p_kw: 12.5, deep: { x: 1 } }, tags: [] }} defaultExpandDepth={1} />);
    expect(screen.getByText('"A1"')).toBeInTheDocument();
    expect(screen.queryByText(/p_kw:/)).not.toBeInTheDocument(); // depth 1 collapsed
    await userEvent.click(screen.getByRole('button', { name: /values/ }));
    expect(screen.getByText(/p_kw:/)).toBeInTheDocument();
    expect(screen.getByText('12.5')).toBeInTheDocument();
  });
});
