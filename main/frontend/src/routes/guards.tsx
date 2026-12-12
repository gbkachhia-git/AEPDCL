import { Box, Button, Typography } from '@mui/material';
import BlockIcon from '@mui/icons-material/Block';
import ExploreOffIcon from '@mui/icons-material/ExploreOff';
import { lazy, Suspense, type ComponentType, type LazyExoticComponent, type ReactNode } from 'react';
import { Link as RouterLink, Navigate, useLocation } from 'react-router-dom';
import { EmptyState, LoadingState } from '@/components/States';
import { accessibleModules, defaultLanding, getModules, type ModuleDef } from '@/modules/registry';
import { useAuth } from '@/stores/auth';

/** Blocks the app until the session is resolved; redirects anonymous users to /login (remembering where they were). */
export function RequireAuth({ children }: { children: ReactNode }) {
  const status = useAuth((s) => s.status);
  const location = useLocation();
  if (status === 'idle' || status === 'loading') {
    return (
      <Box sx={{ height: '100vh', display: 'grid', placeItems: 'center' }}>
        <LoadingState message="Restoring your session…" />
      </Box>
    );
  }
  if (status === 'anonymous') return <Navigate to="/login" state={{ from: location }} replace />;
  return <>{children}</>;
}

const lazyCache = new Map<string, LazyExoticComponent<ComponentType<any>>>();
function lazyFor(m: ModuleDef) {
  let c = lazyCache.get(m.id);
  if (!c) {
    c = lazy(m.component);
    lazyCache.set(m.id, c);
  }
  return c;
}

export function Forbidden({ required }: { required?: string | readonly string[] }) {
  return (
    <EmptyState
      icon={BlockIcon}
      title="You don't have access to this page"
      description={
        <>
          Your role does not include the required permission
          {required ? (
            <>
              {' '}
              (<span className="mono">{Array.isArray(required) ? required.join(' or ') : String(required)}</span>)
            </>
          ) : null}
          . Ask an administrator if you need it.
        </>
      }
      action={
        <Button component={RouterLink} to="/" variant="outlined">
          Back to home
        </Button>
      }
    />
  );
}

/** Permission-checks a module, then renders its lazy page. */
export function ModuleRoute({ module: m }: { module: ModuleDef }) {
  const allowed = useAuth((s) => s.can(m.permission));
  if (!allowed) return <Forbidden required={m.permission} />;
  const Page = lazyFor(m);
  return (
    <Suspense fallback={<LoadingState message={`Loading ${m.title}…`} />}>
      <Page />
    </Suspense>
  );
}

/** `/` when no module owns it: land on the first module the user may open. */
export function HomeRedirect() {
  const permissions = useAuth((s) => s.user?.permissions);
  const target = defaultLanding(getModules(), permissions);
  if (!target) return <EmptyState title="No modules available" description="Your account has no permissions for any installed module." />;
  return <Navigate to={target} replace />;
}

export function NotFound() {
  const { pathname } = useLocation();
  const permissions = useAuth((s) => s.user?.permissions);
  const available = accessibleModules(getModules(), permissions).filter((m) => m.nav !== false);
  return (
    <EmptyState
      icon={ExploreOffIcon}
      title="Page not available"
      description={
        <>
          <span className="mono">{pathname}</span> is not part of this build or has not been installed yet.
        </>
      }
      action={
        available.length > 0 ? (
          <Box sx={{ display: 'flex', gap: 1, flexWrap: 'wrap', justifyContent: 'center' }}>
            {available.slice(0, 6).map((m) => (
              <Button key={m.id} component={RouterLink} to={m.path} size="small" variant="outlined">
                {m.title}
              </Button>
            ))}
          </Box>
        ) : (
          <Typography variant="body2" color="text.secondary">
            No modules are available for your role.
          </Typography>
        )
      }
    />
  );
}
