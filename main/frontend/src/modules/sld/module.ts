import AccountTreeIcon from '@mui/icons-material/AccountTree';
import type { ModuleDef } from '../types';

/** M4 Digital Single-Line Diagram: list/generate (`/sld`) and the interactive editor (`/sld/:diagramId`). */
const defs: ModuleDef[] = [
  {
    id: 'sld',
    path: '/sld',
    title: 'Single-Line Diagrams',
    icon: AccountTreeIcon,
    permission: 'sld:read',
    group: 'Network',
    order: 30,
    component: () => import('./SldListPage'),
  },
  {
    id: 'sld-editor',
    path: '/sld/:diagramId',
    title: 'SLD editor',
    icon: AccountTreeIcon,
    permission: 'sld:read',
    group: 'Network',
    nav: false,
    component: () => import('./SldEditorPage'),
  },
];

export default defs;
