import MonitorHeartIcon from '@mui/icons-material/MonitorHeart';
import type { ModuleDef } from '../types';

const def: ModuleDef = {
  id: 'system-status',
  path: '/system',
  title: 'System Status',
  icon: MonitorHeartIcon,
  group: 'System',
  order: 900,
  component: () => import('./SystemStatusPage'),
};

export default def;
