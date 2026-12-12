import AssessmentIcon from '@mui/icons-material/Assessment';
import type { ModuleDef } from '../types';

export default {
  id: 'reports',
  path: '/reports',
  title: 'Reports',
  icon: AssessmentIcon,
  permission: 'reports:read',
  group: 'Reports',
  order: 10,
  timeRange: true,
  component: () => import('./ReportsPage'),
} satisfies ModuleDef;
