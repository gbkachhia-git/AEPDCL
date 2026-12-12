import { Box, Drawer, useMediaQuery, useTheme } from '@mui/material';
import { Outlet, useLocation } from 'react-router-dom';
import { useEffect } from 'react';
import { useUi } from '@/stores/ui';
import { SIDEBAR_WIDTH, SIDEBAR_WIDTH_COLLAPSED } from '@/theme/tokens';
import { Breadcrumbs } from './Breadcrumbs';
import { RouteErrorBoundary } from './RouteErrorBoundary';
import { Sidebar } from './Sidebar';
import { TopBar } from './TopBar';

/** Authenticated layout: collapsible sidebar (drawer on mobile), sticky top bar, breadcrumbs, routed content. */
export function AppShell() {
  const theme = useTheme();
  const isDesktop = useMediaQuery(theme.breakpoints.up('md'));
  const collapsed = useUi((s) => s.sidebarCollapsed);
  const mobileOpen = useUi((s) => s.mobileNavOpen);
  const setMobileNav = useUi((s) => s.setMobileNav);
  const { pathname } = useLocation();

  // close the mobile drawer on navigation
  useEffect(() => setMobileNav(false), [pathname, setMobileNav]);

  const width = collapsed ? SIDEBAR_WIDTH_COLLAPSED : SIDEBAR_WIDTH;

  return (
    <Box sx={{ display: 'flex', minHeight: '100%' }}>
      {isDesktop ? (
        <Box component="aside" sx={{ width, flexShrink: 0, transition: 'width 150ms ease' }}>
          <Box sx={{ position: 'fixed', top: 0, bottom: 0, left: 0, width, transition: 'width 150ms ease', zIndex: (t) => t.zIndex.drawer }}>
            <Sidebar collapsed={collapsed} />
          </Box>
        </Box>
      ) : (
        <Drawer open={mobileOpen} onClose={() => setMobileNav(false)} ModalProps={{ keepMounted: true }} PaperProps={{ sx: { width: SIDEBAR_WIDTH, border: 0 } }}>
          <Sidebar collapsed={false} showCollapseToggle={false} onNavigate={() => setMobileNav(false)} />
        </Drawer>
      )}
      <Box sx={{ flex: 1, minWidth: 0, display: 'flex', flexDirection: 'column' }}>
        <TopBar onMenu={() => setMobileNav(true)} />
        <Box component="main" id="main-content" sx={{ flex: 1, p: { xs: 2, md: 3 }, minWidth: 0 }}>
          <Breadcrumbs />
          <RouteErrorBoundary resetKey={pathname}>
            <Outlet />
          </RouteErrorBoundary>
        </Box>
      </Box>
    </Box>
  );
}
