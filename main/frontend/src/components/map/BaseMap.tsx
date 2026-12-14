import { Box, Typography } from '@mui/material';
import L from 'leaflet';
import 'leaflet/dist/leaflet.css';
import iconRetinaUrl from 'leaflet/dist/images/marker-icon-2x.png';
import iconUrl from 'leaflet/dist/images/marker-icon.png';
import shadowUrl from 'leaflet/dist/images/marker-shadow.png';
import { useState, type ReactNode } from 'react';
import { MapContainer, TileLayer } from 'react-leaflet';
import { TILE_ATTRIBUTION, TILE_URL } from '@/lib/config';
import { useUi } from '@/stores/ui';

// Bundler-safe default marker icons (Leaflet otherwise resolves them relative to the CSS and 404s).
L.Icon.Default.mergeOptions({ iconRetinaUrl, iconUrl, shadowUrl });

/** Centre of the synthetic demo network (Pune area, MSEDCL-style placeholder). Real deployments should derive this from the asset extent. */
export const DEFAULT_MAP_CENTER: [number, number] = [18.5204, 73.8567];

interface Props {
  center?: [number, number];
  zoom?: number;
  height?: number | string;
  children?: ReactNode;
}

/**
 * Leaflet map pre-configured for the platform: tile URL from `VITE_TILE_URL`, theme-aware tile dimming, and a graceful
 * fallback — when the tile server is unreachable the map shows a plain grid and assets/layers keep rendering.
 */
export function BaseMap({ center = DEFAULT_MAP_CENTER, zoom = 10, height = 520, children }: Props) {
  const mode = useUi((s) => s.mode);
  const [tilesFailed, setTilesFailed] = useState(false);
  return (
    <Box
      sx={{
        position: 'relative',
        height,
        borderRadius: 1,
        overflow: 'hidden',
        border: 1,
        borderColor: 'divider',
        backgroundColor: mode === 'dark' ? '#0d1626' : '#e8edf5',
        ...(tilesFailed && {
          backgroundImage:
            'linear-gradient(var(--grid-line,rgba(128,140,160,.18)) 1px, transparent 1px), linear-gradient(90deg, var(--grid-line,rgba(128,140,160,.18)) 1px, transparent 1px)',
          backgroundSize: '48px 48px',
        }),
        '& .leaflet-tile-pane': { filter: mode === 'dark' ? 'brightness(0.62) invert(1) contrast(0.9) hue-rotate(200deg) saturate(0.35) brightness(1.1)' : 'none' },
      }}
    >
      <MapContainer center={center} zoom={zoom} style={{ height: '100%', width: '100%', background: 'transparent' }} preferCanvas>
        <TileLayer url={TILE_URL} attribution={TILE_ATTRIBUTION} eventHandlers={{ tileerror: () => setTilesFailed(true), tileload: () => setTilesFailed(false) }} />
        {children}
      </MapContainer>
      {tilesFailed && (
        <Typography variant="caption" sx={{ position: 'absolute', left: 8, bottom: 8, zIndex: 1000, px: 1, py: 0.25, borderRadius: 1, bgcolor: 'background.paper', border: 1, borderColor: 'divider' }}>
          Base map tiles unavailable — showing assets only
        </Typography>
      )}
    </Box>
  );
}
