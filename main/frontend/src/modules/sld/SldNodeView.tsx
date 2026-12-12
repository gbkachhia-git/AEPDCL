import { Box, useTheme } from '@mui/material';
import { Handle, NodeResizer, useInternalNode, useUpdateNodeInternals, type NodeProps } from '@xyflow/react';
import { memo, useEffect, useRef } from 'react';
import { STATUS_COLORS } from '@/lib/status';
import { levelColor } from './levels';
import { FALLBACK_SIZE } from './patch';
import { PORT_SIDES, rotatedSide, toPosition } from './ports';
import { useSld } from './store';
import { SldSymbol } from './symbols';
import { SWITCHING, type SldNodeData, type SldType } from './types';

const PULSE_CSS = '@keyframes sldPulse{0%,100%{opacity:1}50%{opacity:.25}} @media (prefers-reduced-motion: reduce){.sld-pulse{animation:none!important}}';
if (typeof document !== 'undefined' && !document.getElementById('sld-keyframes')) {
  const el = document.createElement('style');
  el.id = 'sld-keyframes';
  el.textContent = PULSE_CSS;
  document.head.appendChild(el);
}

function SldNodeViewImpl({ id, type, data, selected, width, height }: NodeProps) {
  const theme = useTheme();
  const t = type as SldType;
  const d = data as SldNodeData;
  const internal = useInternalNode(id);
  const updateInternals = useUpdateNodeInternals();
  const rotation = ((internal?.internals.userNode as unknown as { rotation?: number })?.rotation ?? 0) as number;
  const live = useSld((s) => (s.overlayOn ? s.live[id] : undefined));
  const change = useSld((s) => s.changeStatus[id]);
  const invalid = useSld((s) => s.invalid.has(id));
  const gapsOn = useSld((s) => s.gapsOn);
  const readOnly = useSld((s) => s.readOnly);
  const [dw, dh] = FALLBACK_SIZE[t] ?? [40, 40];
  const w = (width as number | undefined) ?? internal?.measured?.width ?? dw;
  const h = (height as number | undefined) ?? internal?.measured?.height ?? dh;

  const first = useRef(true);
  useEffect(() => {
    if (first.current) { first.current = false; return; } // initial measurement is done by React Flow itself
    updateInternals(id);
  }, [id, rotation, w, h, updateInternals]);

  const base = theme.palette.mode === 'dark' ? '#cbd5e1' : '#1f2937';
  const color = levelColor(live?.level, base);
  const state = SWITCHING.includes(t) ? (live?.state ?? d.state ?? 'closed') : undefined;
  const dashed = t === 'switch' && !!d.normally_open;
  const stub = !!d.stub;
  const text = d.virtual || t === 'load' ? d.label : d.asset_id || d.label;
  const v = live?.values ?? {};
  const loading = typeof v.loading_pct === 'number' ? `${Math.round(v.loading_pct)}%` : null;
  const vpu = typeof v.v_pu === 'number' ? `${v.v_pu.toFixed(2)} pu` : null;
  const badge = [loading, vpu].filter(Boolean).join(' · ');
  const ring = invalid ? STATUS_COLORS.critical : change === 'new' ? STATUS_COLORS.normal : selected ? theme.palette.primary.main : gapsOn && live?.gap ? STATUS_COLORS.warning : null;
  const ports = PORT_SIDES[t] ?? {};
  const isBus = t === 'busbar';

  return (
    <Box
      title={`${d.label ?? ''} · ${t.replace(/_/g, ' ')}${d.asset_id ? ` · ${d.asset_id}` : ''}${live ? ` · ${live.level.replace('_', ' ')}` : ''}`}
      sx={{ position: 'relative', width: '100%', height: '100%', opacity: stub ? 0.55 : 1, '& .react-flow__handle': { opacity: selected ? 1 : 0.55 } }}
    >
      {isBus && (
        <NodeResizer
          isVisible={!!selected && !readOnly}
          minWidth={80}
          minHeight={14}
          maxHeight={14}
          lineStyle={{ borderColor: theme.palette.primary.main }}
          handleStyle={{ width: 9, height: 9 }}
          onResizeEnd={() => useSld.getState().commit(`Resize ${d.asset_id ?? id}`)}
        />
      )}
      {ring && (
        <Box sx={{ position: 'absolute', inset: -5, border: `2px ${change === 'new' || (gapsOn && live?.gap && !invalid && !selected) ? 'dashed' : 'solid'} ${ring}`, borderRadius: isBus ? 1 : 2, pointerEvents: 'none' }} />
      )}
      <Box sx={{ position: 'absolute', inset: 0, transform: isBus ? undefined : `rotate(${rotation}deg)`, transformOrigin: '50% 50%' }}>
        <SldSymbol type={t} w={w} h={h} color={color} closed={state !== 'open'} dashed={dashed} />
      </Box>
      {Object.entries(ports).map(([hid, side]) => {
        const pos = toPosition(isBus ? side : rotatedSide(side, rotation));
        const style = isBus
          ? { width: '100%', height: 10, left: 0, borderRadius: 3, transform: side === 'top' ? 'translate(0,-65%)' : 'translate(0,65%)', background: 'transparent', border: 'none', opacity: 1 }
          : { width: 9, height: 9, background: theme.palette.background.paper, border: `2px solid ${color}` };
        return <Handle key={hid} id={hid} type="source" position={pos} style={style} isConnectable={!readOnly} />;
      })}
      <Box sx={{ position: 'absolute', top: '100%', left: '50%', transform: 'translateX(-50%)', mt: isBus ? 0.5 : 0.25, textAlign: 'center', pointerEvents: 'none', lineHeight: 1.15, whiteSpace: 'nowrap' }}>
        <Box component="div" sx={{ fontSize: 11, fontWeight: 600, color: theme.palette.text.primary, textShadow: `0 0 3px ${theme.palette.background.default}` }}>
          {stub ? `↗ ${text}` : text}
        </Box>
        {badge && <Box component="div" sx={{ fontSize: 10, color, fontWeight: 700, textShadow: `0 0 3px ${theme.palette.background.default}` }}>{badge}</Box>}
        {gapsOn && live?.gap && <Box component="div" sx={{ fontSize: 9, color: STATUS_COLORS.warning, fontWeight: 700 }}>no telemetry</Box>}
        {live?.state === 'open' && <Box component="div" sx={{ fontSize: 9, color: STATUS_COLORS.warning, fontWeight: 700 }}>OPEN</Box>}
      </Box>
      {change && (
        <Box sx={{ position: 'absolute', top: -14, left: -6, px: 0.5, borderRadius: 0.75, fontSize: 9, fontWeight: 800, color: '#fff', background: change === 'new' ? STATUS_COLORS.normal : '#b8860b', pointerEvents: 'none' }}>
          {change === 'new' ? 'NEW' : 'MOD'}
        </Box>
      )}
      {live?.alarm && (
        <Box className="sld-pulse" title={`${live.alarm.count} active alert(s), worst: ${live.alarm.severity}`}
          sx={{ position: 'absolute', top: -8, right: -8, width: 14, height: 14, borderRadius: '50%', background: STATUS_COLORS.critical, border: '2px solid #fff', animation: 'sldPulse 1.1s ease-in-out infinite' }} />
      )}
    </Box>
  );
}

export const SldNodeView = memo(SldNodeViewImpl);

export const nodeTypes = Object.fromEntries(
  ['grid_source', 'busbar', 'power_transformer', 'circuit_breaker', 'isolator', 'switch', 'feeder', 'distribution_transformer', 'capacitor_bank', 'generator', 'solar_pv', 'battery', 'load', 'meter'].map((t) => [t, SldNodeView]),
);
