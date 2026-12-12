/** ECharts option builders for the dashboard (pure; no React). Colours of status classes come from the shared STATUS_COLORS. */
import type { EChartsOption } from '@/lib/echarts';
import { chartPalette } from '@/lib/echarts';
import { STATUS_COLORS } from '@/lib/status';
import type { Bin, Timeseries } from './types';

const num = (v: number | null | undefined, d = 2) => (v === null || v === undefined || !Number.isFinite(v) ? null : Number(v.toFixed(d)));
const timeAxis = { type: 'time' as const, axisLabel: { hideOverlap: true } };
const grid = { left: 52, right: 20, top: 58, bottom: 30, containLabel: false };

export function demandOption(rows: Timeseries['demand_generation']): EChartsOption {
  const pts = (k: 'demand_mw' | 'generation_mw' | 'solar_mw') => rows.map((r) => [r.ts, num(r[k], 3)]);
  return {
    color: [chartPalette[0], chartPalette[1], chartPalette[2]],
    grid,
    tooltip: { trigger: 'axis', valueFormatter: (v: any) => (v == null ? '—' : `${Number(v).toFixed(2)} MW`) },
    legend: { top: 0, data: ['Demand (net import)', 'DER generation', 'Solar'] },
    xAxis: timeAxis,
    yAxis: { type: 'value', name: 'MW', nameLocation: 'end', nameGap: 12 },
    dataZoom: [{ type: 'inside' }],
    series: [
      { name: 'Demand (net import)', type: 'line', showSymbol: false, smooth: false, areaStyle: { opacity: 0.12 }, lineStyle: { width: 2 }, data: pts('demand_mw') },
      { name: 'DER generation', type: 'line', showSymbol: false, lineStyle: { width: 2 }, data: pts('generation_mw') },
      { name: 'Solar', type: 'line', showSymbol: false, lineStyle: { width: 1.5, type: 'dashed' }, data: pts('solar_mw') },
    ],
  };
}

export function energySourceOption(rows: Timeseries['energy_by_source']): EChartsOption {
  const pts = (k: 'grid_mwh' | 'solar_mwh' | 'bess_mwh') => rows.map((r) => [r.ts, num(r[k], 3)]);
  return {
    color: [chartPalette[0], chartPalette[2], chartPalette[3]],
    grid,
    tooltip: { trigger: 'axis', valueFormatter: (v: any) => (v == null ? '—' : `${Number(v).toFixed(2)} MWh`) },
    legend: { top: 0 },
    xAxis: timeAxis,
    yAxis: { type: 'value', name: 'MWh per bucket', nameLocation: 'end', nameGap: 12 },
    series: [
      { name: 'Grid import', type: 'bar', stack: 'e', data: pts('grid_mwh'), barMaxWidth: 18 },
      { name: 'Solar', type: 'bar', stack: 'e', data: pts('solar_mwh'), barMaxWidth: 18 },
      { name: 'BESS discharge', type: 'bar', stack: 'e', data: pts('bess_mwh'), barMaxWidth: 18 },
    ],
  };
}

export function distributionOption(bins: Bin[], unit: string): EChartsOption {
  return {
    grid: { left: 44, right: 12, top: 14, bottom: 42 },
    tooltip: { trigger: 'axis', axisPointer: { type: 'shadow' }, valueFormatter: (v: any) => `${v} assets` },
    xAxis: { type: 'category', data: bins.map((b) => b.label), name: unit, nameLocation: 'middle', nameGap: 28, axisLabel: { interval: 0, fontSize: 10 } },
    yAxis: { type: 'value', name: 'assets', minInterval: 1 },
    series: [{
      type: 'bar', barMaxWidth: 30,
      data: bins.map((b) => ({ value: b.count, itemStyle: { color: STATUS_COLORS[b.class] } })),
      label: { show: true, position: 'top', fontSize: 10, formatter: (p: any) => (p.value ? String(p.value) : '') },
    }],
  };
}

const SEV_COLORS: Record<string, string> = { critical: STATUS_COLORS.critical, high: STATUS_COLORS.high, medium: STATUS_COLORS.warning, low: STATUS_COLORS.nocomms };

export function alarmsOption(points: Timeseries['alarms_over_time']['points']): EChartsOption {
  const sev = ['critical', 'high', 'medium', 'low'];
  return {
    grid: { ...grid, top: 58 },
    tooltip: { trigger: 'axis', axisPointer: { type: 'shadow' } },
    legend: { top: 0 },
    xAxis: timeAxis,
    yAxis: { type: 'value', name: 'alerts', minInterval: 1 },
    series: sev.map((s) => ({
      name: s[0].toUpperCase() + s.slice(1), type: 'bar', stack: 'a', itemStyle: { color: SEV_COLORS[s] }, barMaxWidth: 16,
      data: points.map((p) => [p.ts, Number(p[s] ?? 0)]),
    })),
  };
}
