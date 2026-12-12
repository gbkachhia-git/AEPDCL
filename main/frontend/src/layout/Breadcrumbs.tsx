import { Breadcrumbs as MuiBreadcrumbs, Link as MuiLink, Typography } from '@mui/material';
import NavigateNextIcon from '@mui/icons-material/NavigateNext';
import { Link as RouterLink, useLocation } from 'react-router-dom';
import { findModuleForPath, getModules } from '@/modules/registry';
import { useBreadcrumbStore } from '@/stores/breadcrumbs';

const pretty = (seg: string) => decodeURIComponent(seg).replace(/[-_]/g, ' ').replace(/\b\w/g, (c) => c.toUpperCase());

/** Trail derived from the URL + registry titles; detail pages can override a label via `useBreadcrumbLabel`. */
export function Breadcrumbs() {
  const { pathname } = useLocation();
  const labels = useBreadcrumbStore((s) => s.labels);
  const mods = getModules();
  const segs = pathname.split('/').filter(Boolean);
  if (segs.length === 0) return null;

  const crumbs = segs.map((seg, i) => {
    const path = '/' + segs.slice(0, i + 1).join('/');
    const mod = findModuleForPath(path, mods);
    return { path, label: labels[path] ?? mod?.title ?? pretty(seg), linkable: Boolean(mod) };
  });

  return (
    <MuiBreadcrumbs separator={<NavigateNextIcon sx={{ fontSize: 16 }} />} aria-label="Breadcrumb" sx={{ mb: 2, fontSize: '0.8rem' }}>
      <MuiLink component={RouterLink} to="/" underline="hover" color="text.secondary">
        Home
      </MuiLink>
      {crumbs.map((c, i) =>
        i === crumbs.length - 1 || !c.linkable ? (
          <Typography key={c.path} variant="body2" color={i === crumbs.length - 1 ? 'text.primary' : 'text.secondary'} sx={{ fontWeight: i === crumbs.length - 1 ? 600 : 400 }}>
            {c.label}
          </Typography>
        ) : (
          <MuiLink key={c.path} component={RouterLink} to={c.path} underline="hover" color="text.secondary">
            {c.label}
          </MuiLink>
        ),
      )}
    </MuiBreadcrumbs>
  );
}
