import { lazy, useEffect } from 'react';
import { Route, Routes } from 'react-router-dom';
import { AppShell } from '@/layout/AppShell';
import { getModules } from '@/modules/registry';
import { HomeRedirect, ModuleRoute, NotFound, RequireAuth } from '@/routes/guards';
import { useAuth } from '@/stores/auth';

const Login = lazy(() => import('@/pages/Login'));

export default function App() {
  const bootstrap = useAuth((s) => s.bootstrap);
  useEffect(() => {
    void bootstrap();
  }, [bootstrap]);

  // The registry is populated at import time (module.ts discovery), so the route table is static for a build.
  const modules = getModules();
  const hasHome = modules.some((m) => m.path === '/');

  return (
    <Routes>
      <Route path="/login" element={<Login />} />
      <Route
        element={
          <RequireAuth>
            <AppShell />
          </RequireAuth>
        }
      >
        {!hasHome && <Route path="/" element={<HomeRedirect />} />}
        {modules.map((m) => (
          <Route key={m.id} path={m.path} element={<ModuleRoute module={m} />} />
        ))}
        <Route path="*" element={<NotFound />} />
      </Route>
    </Routes>
  );
}
