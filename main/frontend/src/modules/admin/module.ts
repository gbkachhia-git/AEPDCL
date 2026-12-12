import FactCheckOutlinedIcon from '@mui/icons-material/FactCheckOutlined';
import ManageAccountsOutlinedIcon from '@mui/icons-material/ManageAccountsOutlined';
import TuneOutlinedIcon from '@mui/icons-material/TuneOutlined';
import type { ModuleDef } from '../types';

/**
 * Administration slice (ADMIN-UI). All three routes live in the "Administration" nav group and are permission-gated:
 *  - /admin/users   users + roles & permissions matrix  (admin:users | admin:roles)
 *  - /admin/audit   audit trail                           (audit:read)
 *  - /admin/config  platform settings & thresholds        (admin:config)
 */
const defs: ModuleDef[] = [
  {
    id: 'admin-users',
    path: '/admin/users',
    title: 'Users & Roles',
    icon: ManageAccountsOutlinedIcon,
    permission: ['admin:users', 'admin:roles'],
    group: 'Administration',
    order: 10,
    component: () => import('./users/UsersPage'),
  },
  {
    id: 'admin-audit',
    path: '/admin/audit',
    title: 'Audit Log',
    icon: FactCheckOutlinedIcon,
    permission: 'audit:read',
    group: 'Administration',
    order: 20,
    timeRange: true,
    component: () => import('./audit/AuditPage'),
  },
  {
    id: 'admin-config',
    path: '/admin/config',
    title: 'Configuration',
    icon: TuneOutlinedIcon,
    permission: 'admin:config',
    group: 'Administration',
    order: 30,
    component: () => import('./config/ConfigPage'),
  },
];

export default defs;
