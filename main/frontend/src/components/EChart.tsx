import { Box } from '@mui/material';
import { useEffect, useRef } from 'react';
import { echarts, type EChartsOption } from '@/lib/echarts';
import { useUi } from '@/stores/ui';

interface Props {
  option: EChartsOption;
  height?: number | string;
  loading?: boolean;
  /** e.g. { click: (params) => ... } */
  onEvents?: Record<string, (params: any) => void>;
  /** Replace instead of merge options (use when series are removed between updates). */
  notMerge?: boolean;
  ariaLabel?: string;
}

/**
 * Theme-aware ECharts wrapper (dark/light re-initialises the chart), auto-resizes with its container, and keeps
 * option updates incremental. Import from '@/components/EChart' (kept out of the barrel to keep the bundle lean).
 */
export function EChart({ option, height = 300, loading, onEvents, notMerge, ariaLabel }: Props) {
  const mode = useUi((s) => s.mode);
  const host = useRef<HTMLDivElement>(null);
  const chart = useRef<echarts.ECharts | null>(null);
  const eventsRef = useRef(onEvents);
  eventsRef.current = onEvents;

  // (re)create the chart when the theme changes
  useEffect(() => {
    const el = host.current;
    if (!el) return;
    const c = echarts.init(el, mode === 'dark' ? 'discom-dark' : 'discom-light', { renderer: 'canvas' });
    chart.current = c;
    const ro = new ResizeObserver(() => c.resize());
    ro.observe(el);
    // forward events through a ref so handlers can change without re-init
    const forward = (name: string) => c.on(name, (p) => eventsRef.current?.[name]?.(p));
    ['click', 'dblclick', 'mouseover', 'mouseout', 'legendselectchanged', 'datazoom', 'brushselected'].forEach(forward);
    return () => {
      ro.disconnect();
      c.dispose();
      chart.current = null;
    };
  }, [mode]);

  useEffect(() => {
    chart.current?.setOption(option, { notMerge: !!notMerge, lazyUpdate: true });
  }, [option, mode, notMerge]);

  useEffect(() => {
    const c = chart.current;
    if (!c) return;
    if (loading) c.showLoading('default', { text: '', color: '#3b9dff', maskColor: 'rgba(0,0,0,0)', spinnerRadius: 12 });
    else c.hideLoading();
  }, [loading, mode]);

  return <Box ref={host} role="img" aria-label={ariaLabel ?? 'Chart'} sx={{ width: '100%', height }} />;
}
