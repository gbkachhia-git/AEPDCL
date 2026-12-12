import { render, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { beforeEach, describe, expect, it } from 'vitest';
import { HomeRedirect, ModuleRoute, NotFound, RequireAuth } from './guards';
import { useAuth, type AuthUser } from '@/stores/auth';
import type { ModuleDef } from '@/modules/types';

const user = (permissions: string[]): AuthUser => ({ id: 1, username: 'u', roles: ['r'], permissions });
const Page = () => <div>SECRET PAGE</div>;
const mod = (o: Partial<ModuleDef> = {}): ModuleDef => ({ id: 'm', path: '/m', title: 'M', component: async () => ({ default: Page }), ...o });

beforeEach(() => useAuth.setState({ accessToken: null, refreshToken: null, user: null, status: 'idle' }));

describe('ModuleRoute (permission gate)', () => {
  it('renders the page when the user holds the required permission', async () => {
    useAuth.setState({ user: user(['assets:read']), status: 'authenticated' });
    render(
      <MemoryRouter>
        <ModuleRoute module={mod({ id: 'ok1', permission: 'assets:read' })} />
      </MemoryRouter>,
    );
    expect(await screen.findByText('SECRET PAGE')).toBeInTheDocument();
  });

  it('shows a 403-style page naming the missing permission, and never loads the page component', () => {
    let loaded = false;
    useAuth.setState({ user: user(['dashboard:read']), status: 'authenticated' });
    render(
      <MemoryRouter>
        <ModuleRoute
          module={mod({
            id: 'denied1',
            permission: 'admin:users',
            component: async () => {
              loaded = true;
              return { default: Page };
            },
          })}
        />
      </MemoryRouter>,
    );
    expect(screen.getByText(/have access to this page/i)).toBeInTheDocument();
    expect(screen.getByText('admin:users')).toBeInTheDocument();
    expect(screen.queryByText('SECRET PAGE')).not.toBeInTheDocument();
    expect(loaded).toBe(false);
  });

  it('any-of permission arrays are honoured', async () => {
    useAuth.setState({ user: user(['loadflow:read']), status: 'authenticated' });
    render(
      <MemoryRouter>
        <ModuleRoute module={mod({ id: 'anyof1', permission: ['loadflow:run', 'loadflow:read'] })} />
      </MemoryRouter>,
    );
    expect(await screen.findByText('SECRET PAGE')).toBeInTheDocument();
  });
});

describe('RequireAuth', () => {
  const tree = () => (
    <MemoryRouter initialEntries={['/private']}>
      <Routes>
        <Route path="/login" element={<div>LOGIN PAGE</div>} />
        <Route
          path="/private"
          element={
            <RequireAuth>
              <div>PRIVATE</div>
            </RequireAuth>
          }
        />
      </Routes>
    </MemoryRouter>
  );

  it('redirects anonymous users to /login', () => {
    useAuth.setState({ status: 'anonymous' });
    render(tree());
    expect(screen.getByText('LOGIN PAGE')).toBeInTheDocument();
  });

  it('shows a loading state (not the page, not the login) while the session is being restored', () => {
    useAuth.setState({ status: 'loading' });
    render(tree());
    expect(screen.getByText(/restoring your session/i)).toBeInTheDocument();
    expect(screen.queryByText('PRIVATE')).not.toBeInTheDocument();
    expect(screen.queryByText('LOGIN PAGE')).not.toBeInTheDocument();
  });

  it('renders children when authenticated', () => {
    useAuth.setState({ status: 'authenticated', user: user([]) });
    render(tree());
    expect(screen.getByText('PRIVATE')).toBeInTheDocument();
  });
});

describe('HomeRedirect / NotFound', () => {
  it('"/" lands on the first module the user may open (System Status is open to every signed-in user)', async () => {
    useAuth.setState({ status: 'authenticated', user: user([]) });
    render(
      <MemoryRouter initialEntries={['/']}>
        <Routes>
          <Route path="/" element={<HomeRedirect />} />
          <Route path="/system" element={<div>SYSTEM PAGE</div>} />
          <Route path="*" element={<div>ELSEWHERE</div>} />
        </Routes>
      </MemoryRouter>,
    );
    expect(await screen.findByText('SYSTEM PAGE')).toBeInTheDocument();
  });

  it('NotFound names the missing path and offers real modules instead of a dead end', () => {
    useAuth.setState({ status: 'authenticated', user: user([]) });
    render(
      <MemoryRouter initialEntries={['/assets/DT-1']}>
        <Routes>
          <Route path="*" element={<NotFound />} />
        </Routes>
      </MemoryRouter>,
    );
    expect(screen.getByText('/assets/DT-1')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'System Status' })).toHaveAttribute('href', '/system');
  });
});
