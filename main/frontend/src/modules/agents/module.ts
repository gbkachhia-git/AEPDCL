import SmartToyIcon from '@mui/icons-material/SmartToy';
import type { ModuleDef } from '../types';

export default {
  id: 'agents',
  path: '/agents',
  title: 'AI Agents',
  icon: SmartToyIcon,
  permission: 'ai:agents:read',
  group: 'AI',
  order: 10,
  component: () => import('./AgentsPage'),
} satisfies ModuleDef;
