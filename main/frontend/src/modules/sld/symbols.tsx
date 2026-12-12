/** IEC-style single-line symbols as SVG. Each symbol is drawn inside a (w x h) box; `color` is the overlay/status colour. */
import type { ReactNode } from 'react';
import type { SldType } from './types';

interface SymbolProps {
  type: SldType;
  w: number;
  h: number;
  color: string;
  /** Switching devices: closed = filled / bridged, open = hollow / broken. */
  closed?: boolean;
  /** Normally-open (tie) devices are drawn dashed. */
  dashed?: boolean;
  text?: string;
}

const SW = 2.2;

export function SldSymbol({ type, w, h, color, closed = true, dashed, text }: SymbolProps) {
  const cx = w / 2;
  const common = { stroke: color, strokeWidth: SW, fill: 'none', strokeLinecap: 'round' as const, strokeLinejoin: 'round' as const, strokeDasharray: dashed ? '4 3' : undefined };
  const t = (s: string, x = cx, y = h / 2 + 4, size = 11) => (
    <text x={x} y={y} textAnchor="middle" fontSize={size} fontWeight={700} fill={color} stroke="none" style={{ userSelect: 'none' }}>
      {s}
    </text>
  );
  let body: ReactNode = null;
  switch (type) {
    case 'busbar':
      body = <rect x={0} y={h / 2 - 3.5} width={w} height={7} rx={1.5} fill={color} stroke="none" />;
      break;
    case 'grid_source':
      body = (
        <>
          <circle cx={cx} cy={24} r={21} {...common} />
          <path d={`M ${cx - 12} 24 q 6 -12 12 0 t 12 0`} {...common} strokeWidth={1.8} />
          <line x1={cx} y1={45} x2={cx} y2={h} {...common} />
        </>
      );
      break;
    case 'power_transformer':
    case 'distribution_transformer': {
      const r = type === 'power_transformer' ? 18 : 16;
      body = (
        <>
          <line x1={cx} y1={0} x2={cx} y2={h / 2 - r * 0.45} {...common} />
          <circle cx={cx} cy={h / 2 - r * 0.55} r={r} {...common} />
          <circle cx={cx} cy={h / 2 + r * 0.55} r={r} {...common} />
          <line x1={cx} y1={h / 2 + r * 1.5} x2={cx} y2={h} {...common} />
          {type === 'distribution_transformer' && t('DT', cx + r + 8, h / 2 + 4, 9)}
        </>
      );
      break;
    }
    case 'circuit_breaker':
      body = (
        <>
          <line x1={cx} y1={0} x2={cx} y2={9} {...common} />
          <rect x={cx - 10} y={9} width={20} height={h - 18} {...common} fill={closed ? color : 'transparent'} fillOpacity={closed ? 0.9 : 0} />
          <line x1={cx} y1={h - 9} x2={cx} y2={h} {...common} />
          {!closed && <path d={`M ${cx - 6} 15 L ${cx + 6} ${h - 15} M ${cx + 6} 15 L ${cx - 6} ${h - 15}`} {...common} strokeWidth={1.4} />}
        </>
      );
      break;
    case 'isolator':
    case 'switch':
      body = (
        <>
          <line x1={cx} y1={0} x2={cx} y2={11} {...common} />
          <line x1={cx - 6} y1={11} x2={cx + 6} y2={11} {...common} />
          <line x1={cx} y1={closed ? h - 11 : h - 11} x2={closed ? cx : cx + 12} y2={closed ? 11 : 13} {...common} />
          <line x1={cx - 6} y1={h - 11} x2={cx + 6} y2={h - 11} {...common} />
          <line x1={cx} y1={h - 11} x2={cx} y2={h} {...common} />
          {type === 'switch' && <circle cx={cx} cy={h / 2} r={3} fill={color} stroke="none" />}
        </>
      );
      break;
    case 'feeder':
      body = (
        <>
          <line x1={cx} y1={0} x2={cx} y2={6} {...common} />
          <rect x={6} y={6} width={w - 12} height={h - 12} rx={8} {...common} />
          <path d={`M ${cx - 14} ${h / 2} H ${cx + 12} M ${cx + 6} ${h / 2 - 5} L ${cx + 12} ${h / 2} L ${cx + 6} ${h / 2 + 5}`} {...common} strokeWidth={1.8} />
          <line x1={cx} y1={h - 6} x2={cx} y2={h} {...common} />
        </>
      );
      break;
    case 'capacitor_bank':
      body = (
        <>
          <line x1={cx} y1={0} x2={cx} y2={h * 0.34} {...common} />
          <line x1={cx - 14} y1={h * 0.34} x2={cx + 14} y2={h * 0.34} {...common} />
          <line x1={cx - 14} y1={h * 0.34 + 9} x2={cx + 14} y2={h * 0.34 + 9} {...common} />
          <line x1={cx} y1={h * 0.34 + 9} x2={cx} y2={h * 0.72} {...common} />
          <path d={`M ${cx - 12} ${h * 0.72} h 24 M ${cx - 8} ${h * 0.72 + 5} h 16 M ${cx - 4} ${h * 0.72 + 10} h 8`} {...common} strokeWidth={1.8} />
        </>
      );
      break;
    case 'generator':
      body = (
        <>
          <line x1={cx} y1={0} x2={cx} y2={9} {...common} />
          <circle cx={cx} cy={h / 2 + 4} r={Math.min(w, h) / 2 - 6} {...common} />
          {t('G', cx, h / 2 + 9, 15)}
        </>
      );
      break;
    case 'solar_pv':
      body = (
        <>
          <line x1={cx} y1={0} x2={cx} y2={9} {...common} />
          <rect x={cx - 20} y={9} width={40} height={h - 14} {...common} />
          <line x1={cx - 20} y1={h - 5} x2={cx + 20} y2={9} {...common} strokeWidth={1.4} />
          {t('PV', cx - 8, 28, 10)}
          <path d={`M ${cx + 14} 14 l 4 -4 M ${cx + 18} 20 l 5 0`} {...common} strokeWidth={1.4} />
        </>
      );
      break;
    case 'battery':
      body = (
        <>
          <line x1={cx} y1={0} x2={cx} y2={11} {...common} />
          <rect x={cx - 20} y={11} width={40} height={h - 16} rx={3} {...common} />
          <path d={`M ${cx - 9} 22 v ${h - 38} M ${cx - 1} 26 v ${h - 46} M ${cx + 7} 22 v ${h - 38}`} {...common} strokeWidth={2.4} />
          {t('+', cx + 14, 22, 11)}
        </>
      );
      break;
    case 'load':
      body = (
        <>
          <line x1={cx} y1={0} x2={cx} y2={16} {...common} />
          <path d={`M ${cx - 15} 16 H ${cx + 15} L ${cx} ${h - 6} Z`} fill={color} fillOpacity={0.9} stroke={color} strokeWidth={1.5} />
        </>
      );
      break;
    case 'meter':
      body = (
        <>
          <line x1={cx} y1={0} x2={cx} y2={8} {...common} />
          <circle cx={cx} cy={h / 2 + 4} r={Math.min(w, h) / 2 - 8} {...common} />
          {t(text ?? 'M', cx, h / 2 + 8, 11)}
        </>
      );
      break;
  }
  return (
    <svg viewBox={`0 0 ${w} ${h}`} width="100%" height="100%" style={{ display: 'block', overflow: 'visible' }} aria-hidden>
      {body}
    </svg>
  );
}
