import MapIcon from '@mui/icons-material/Map';
import type { ModuleDef } from '../types';

export default {
  id: 'gis',
  path: '/gis',
  title: 'GIS Map',
  icon: MapIcon,
  permission: 'gis:read',
  group: 'Network',
  order: 10,
  component: () => import('./GisPage'),
} satisfies ModuleDef;
