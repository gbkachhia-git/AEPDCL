import { Box, Tab, Tabs } from '@mui/material';
import { useSearchParams } from 'react-router-dom';
import { EmptyState } from '@/components/States';
import { useAuth } from '@/stores/auth';
import { AdminPage } from '../components/AdminPage';
import { RolesTab } from './RolesTab';
import { UsersTab } from './UsersTab';

type TabKey = 'users' | 'roles';

/** `/admin/users` — user accounts (admin:users) and the roles → permissions matrix (view: either; edit: admin:roles). */
export default function UsersPage() {
  const canUsers = useAuth((s) => s.can('admin:users'));
  const canRoles = useAuth((s) => s.can('admin:roles'));
  const [params, setParams] = useSearchParams();

  const requested = params.get('tab') === 'roles' ? 'roles' : 'users';
  const tab: TabKey = requested === 'users' && !canUsers ? 'roles' : requested;

  if (!canUsers && !canRoles) return <EmptyState title="No access" description="User administration requires admin:users or admin:roles." />;

  return (
    <AdminPage
      title="Users & roles"
      subtitle="Accounts, data scope and role-based access. Every change is written to the audit log."
    >
      <Box sx={{ borderBottom: 1, borderColor: 'divider' }}>
        <Tabs
          value={tab}
          onChange={(_, v: TabKey) => setParams(v === 'users' ? {} : { tab: v }, { replace: true })}
          aria-label="User administration sections"
          variant="scrollable"
          scrollButtons="auto"
        >
          {canUsers && <Tab value="users" label="Users" id="tab-users" aria-controls="panel-users" />}
          <Tab value="roles" label="Roles & permissions" id="tab-roles" aria-controls="panel-roles" />
        </Tabs>
      </Box>
      <Box role="tabpanel" id={`panel-${tab}`} aria-labelledby={`tab-${tab}`} sx={{ minWidth: 0 }}>
        {tab === 'users' ? <UsersTab /> : <RolesTab canEdit={canRoles} />}
      </Box>
    </AdminPage>
  );
}
