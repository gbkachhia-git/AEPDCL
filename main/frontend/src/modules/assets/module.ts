import InventoryIcon from '@mui/icons-material/Inventory2';
import type { ModuleDef } from '../types';

const def: ModuleDef = {
  id: 'assets',
  path: '/assets',
  title: 'Assets',
  icon: InventoryIcon,
  permission: 'assets:read',
  group: 'Network',
  order: 10,
  component: () => import('./AssetsPage'),
};

export default def;
