import NotificationsActiveIcon from '@mui/icons-material/NotificationsActive';
import type { ModuleDef } from '../types';
import { mountAlertPopups } from './mountPopups';

mountAlertPopups(); // global Critical/High pop-ups (own React root; no shell file edited)

export default {
  id: 'alerts',
  path: '/alerts',
  title: 'Alerts & Events',
  icon: NotificationsActiveIcon,
  permission: 'alerts:read',
  group: 'Operations',
  order: 10,
  timeRange: true,
  component: () => import('./AlertsPage'),
} satisfies ModuleDef;
