import InsightsIcon from '@mui/icons-material/Insights';
import type { ModuleDef } from '../types';

export default {
  id: 'forecast',
  path: '/forecast',
  title: 'Forecast & Predictive',
  icon: InsightsIcon,
  permission: ['dashboard:read', 'telemetry:read'],
  group: 'Analysis',
  order: 50,
  component: () => import('./ForecastPage'),
} satisfies ModuleDef;
