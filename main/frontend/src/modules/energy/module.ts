import BoltIcon from '@mui/icons-material/Bolt';
import type { ModuleDef } from '../types';

export default {
  id: 'energy',
  path: '/energy',
  title: 'Source-wise Energy',
  icon: BoltIcon,
  permission: ['dashboard:read', 'telemetry:read'],
  group: 'Analysis',
  order: 40,
  timeRange: true,
  component: () => import('./EnergyPage'),
} satisfies ModuleDef;
