import type { ModuleDef } from '../types';

/** Detail route for any asset (`/assets/:assetId`) — linked from the map, search, alerts, SLD and the asset registry. */
export default {
  id: 'asset-detail',
  path: '/assets/:assetId',
  title: 'Asset',
  permission: ['assets:read', 'gis:read'],
  group: 'Network',
  nav: false,
  component: () => import('./AssetPage'),
} satisfies ModuleDef;
