import WidgetsIcon from '@mui/icons-material/Widgets';
import type { ModuleDef } from '../types';

/** Component gallery — registered ONLY in `npm run dev` (devOnly). Uses obviously-labelled sample data. */
const def: ModuleDef = {
  id: 'ui-kit',
  path: '/dev/ui-kit',
  title: 'UI Kit (dev)',
  icon: WidgetsIcon,
  group: 'System',
  order: 990,
  devOnly: true,
  // `import.meta.env.DEV` is replaced by `false` in production builds, so this dynamic import (and the 1.4 MB chunk it
  // would emit for charts/maps/flow) is dead-code-eliminated from `dist`.
  component: import.meta.env.DEV ? () => import('./UiKitPage') : () => Promise.reject(new Error('UI kit is dev-only')),
};

export default def;
