import PowerOffIcon from '@mui/icons-material/PowerOff';
import type { ModuleDef } from '../types';

export default {
  id: 'outages',
  path: '/outages',
  title: 'Outages & Faults',
  icon: PowerOffIcon,
  permission: 'outages:read',
  group: 'Operations',
  order: 20,
  timeRange: true,
  component: () => import('./OutagesPage'),
} satisfies ModuleDef;
