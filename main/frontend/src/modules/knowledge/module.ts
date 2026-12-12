import MenuBookIcon from '@mui/icons-material/MenuBook';
import type { ModuleDef } from '../types';

const def: ModuleDef = {
  id: 'knowledge',
  path: '/knowledge',
  title: 'Knowledge Base',
  icon: MenuBookIcon,
  permission: 'knowledge:read',
  group: 'AI',
  order: 30,
  component: () => import('./KnowledgePage'),
};

export default def;
