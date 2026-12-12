import AccountTreeIcon from '@mui/icons-material/AccountTree';
import type { ModuleDef } from '../types';

export default {
  id: 'loadflow',
  path: '/loadflow',
  title: 'Load Flow',
  icon: AccountTreeIcon,
  permission: 'loadflow:read',
  group: 'Analysis',
  order: 10,
  component: () => import('./LoadFlowPage'),
} satisfies ModuleDef;
