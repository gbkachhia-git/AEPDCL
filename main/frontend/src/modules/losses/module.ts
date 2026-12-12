import TrendingDownIcon from '@mui/icons-material/TrendingDown';
import type { ModuleDef } from '../types';

export default {
  id: 'losses',
  path: '/losses',
  title: 'Power Loss Analytics',
  icon: TrendingDownIcon,
  permission: ['dashboard:read', 'telemetry:read'],
  group: 'Analysis',
  order: 30,
  timeRange: true,
  component: () => import('./LossesPage'),
} satisfies ModuleDef;
