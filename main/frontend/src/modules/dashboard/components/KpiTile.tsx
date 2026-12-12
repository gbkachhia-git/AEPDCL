import { Tooltip } from '@mui/material';
import { StatCard } from '@/components';
import { isRegistered } from '@/modules/registry';
import { kpiCaption, kpiDisplayValue, resolveDrilldown, statusToLevel } from '../helpers';
import type { Kpi } from '../types';

/** One KPI from the backend payload → StatCard. Clickable only when its drill-down resolves to a registered page. */
export function KpiTile({ kpi, loading }: { kpi: Kpi | undefined; loading?: boolean }) {
  if (!kpi) return <StatCard label="…" value={null} loading={loading ?? true} />;
  const to = resolveDrilldown(kpi.drilldown, isRegistered) ?? undefined;
  const caption = kpiCaption(kpi);
  const card = (
    <StatCard
      label={kpi.label}
      value={kpiDisplayValue(kpi)}
      unit={kpi.unit ?? undefined}
      caption={[caption, kpi.stale ? 'last-known value (no live data)' : null].filter(Boolean).join(' · ') || undefined}
      status={statusToLevel(kpi.status)}
      dataClass={kpi.data_class}
      to={to}
      loading={loading}
    />
  );
  return kpi.method ? (
    <Tooltip describeChild arrow placement="top" title={kpi.method}>
      <span style={{ display: 'block' }}>{card}</span>
    </Tooltip>
  ) : (
    card
  );
}
