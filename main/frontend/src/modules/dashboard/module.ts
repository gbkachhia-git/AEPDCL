import DashboardIcon from '@mui/icons-material/SpaceDashboard';
import type { ModuleDef } from '../types';

const def: ModuleDef = {
  id: 'dashboard',
  path: '/',
  title: 'Dashboard',
  icon: DashboardIcon,
  permission: 'dashboard:read',
  group: 'Overview',
  order: 0,
  timeRange: true,
  component: () => import('./DashboardPage'),
};

export default def;
