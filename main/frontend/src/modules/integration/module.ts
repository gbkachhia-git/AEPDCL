import HubIcon from '@mui/icons-material/Hub';
import type { ModuleDef } from '../types';

export default {
  id: 'integration',
  path: '/integration',
  title: 'Integration Hub',
  icon: HubIcon,
  permission: 'integration:read',
  group: 'Integration',
  order: 10,
  component: () => import('./IntegrationPage'),
} satisfies ModuleDef;
