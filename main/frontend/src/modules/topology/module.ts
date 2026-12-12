import AccountTreeIcon from '@mui/icons-material/AccountTree';
import type { ModuleDef } from '../types';

export default {
  id: 'topology',
  path: '/topology',
  title: 'Network Topology',
  icon: AccountTreeIcon,
  permission: ['gis:read', 'assets:read'],
  group: 'Network',
  order: 30,
  component: () => import('./TopologyPage'),
} satisfies ModuleDef;
