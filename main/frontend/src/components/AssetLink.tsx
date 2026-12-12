import { Link as MuiLink, Tooltip } from '@mui/material';
import ElectricalServicesIcon from '@mui/icons-material/ElectricalServices';
import TimelineIcon from '@mui/icons-material/Timeline';
import TransformIcon from '@mui/icons-material/Transform';
import ElectricMeterIcon from '@mui/icons-material/ElectricMeter';
import WbSunnyIcon from '@mui/icons-material/WbSunny';
import BatteryChargingFullIcon from '@mui/icons-material/BatteryChargingFull';
import ToggleOnIcon from '@mui/icons-material/ToggleOn';
import HubIcon from '@mui/icons-material/Hub';
import BoltIcon from '@mui/icons-material/Bolt';
import HomeWorkIcon from '@mui/icons-material/HomeWork';
import AirIcon from '@mui/icons-material/Air';
import PowerIcon from '@mui/icons-material/Power';
import type { ElementType } from 'react';
import { Link as RouterLink } from 'react-router-dom';

export interface AssetRef {
  asset_id: string;
  asset_type?: string | null;
  name?: string | null;
}

const ICONS: Record<string, ElementType> = {
  substation: ElectricalServicesIcon,
  grid_source: PowerIcon,
  power_transformer: TransformIcon,
  distribution_transformer: TransformIcon,
  busbar: HubIcon,
  circuit_breaker: ToggleOnIcon,
  isolator: ToggleOnIcon,
  switch: ToggleOnIcon,
  feeder: TimelineIcon,
  lt_feeder: TimelineIcon,
  smart_meter: ElectricMeterIcon,
  consumer: HomeWorkIcon,
  capacitor_bank: BoltIcon,
  solar_pv: WbSunnyIcon,
  wind: AirIcon,
  bess: BatteryChargingFullIcon,
  other_der: BoltIcon,
};

export const assetTypeIcon = (type?: string | null): ElementType => (type && ICONS[type]) || BoltIcon;
export const assetTypeLabel = (type?: string | null): string =>
  (type ?? 'asset').replace(/_/g, ' ').replace(/\b\w/g, (c) => c.toUpperCase());

interface Props {
  asset: AssetRef | string;
  showName?: boolean;
  showIcon?: boolean;
}

/** Deep link to `/assets/:asset_id` (the asset detail module registers that route). */
export function AssetLink({ asset, showName = false, showIcon = true }: Props) {
  const a: AssetRef = typeof asset === 'string' ? { asset_id: asset } : asset;
  const Icon = assetTypeIcon(a.asset_type);
  return (
    // describeChild: the tooltip is a *description*; without it MUI replaces the link's accessible name (the asset id).
    <Tooltip describeChild title={[assetTypeLabel(a.asset_type), a.name].filter(Boolean).join(' · ')}>
      <MuiLink
        component={RouterLink}
        to={`/assets/${encodeURIComponent(a.asset_id)}`}
        underline="hover"
        sx={{ display: 'inline-flex', alignItems: 'center', gap: 0.5, fontWeight: 600 }}
      >
        {showIcon && <Icon sx={{ fontSize: 15, opacity: 0.8 }} />}
        <span className="mono">{a.asset_id}</span>
        {showName && a.name && <span style={{ fontWeight: 400 }}>— {a.name}</span>}
      </MuiLink>
    </Tooltip>
  );
}
