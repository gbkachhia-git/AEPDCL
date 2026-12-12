import SmartToyIcon from '@mui/icons-material/SmartToy';
import type { ModuleDef } from '../types';

const def: ModuleDef = {
  id: 'copilot',
  path: '/copilot',
  title: 'AI Copilot',
  icon: SmartToyIcon,
  permission: 'ai:copilot',
  group: 'AI',
  order: 10,
  component: () => import('./CopilotPage'),
};

export default def;
