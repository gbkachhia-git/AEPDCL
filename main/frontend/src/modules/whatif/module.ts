import ScienceIcon from '@mui/icons-material/Science';
import type { ModuleDef } from '../types';

export default {
  id: 'whatif',
  path: '/whatif',
  title: 'What-If Simulation',
  icon: ScienceIcon,
  permission: 'loadflow:read',
  group: 'Analysis',
  order: 20,
  component: () => import('./WhatIfPage'),
} satisfies ModuleDef;
