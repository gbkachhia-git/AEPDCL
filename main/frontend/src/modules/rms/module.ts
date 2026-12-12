import MonitorHeartIcon from '@mui/icons-material/MonitorHeart';
import type { ModuleDef } from '../types';

export default {
  id: 'rms',
  path: '/rms',
  title: 'RMS Monitoring',
  icon: MonitorHeartIcon,
  permission: ['telemetry:read', 'dashboard:read'],
  group: 'Operations',
  order: 20,
  timeRange: true,
  component: () => import('./RmsPage'),
} satisfies ModuleDef;
