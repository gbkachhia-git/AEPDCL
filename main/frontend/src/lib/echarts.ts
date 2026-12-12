/**
 * ECharts, tree-shaken: only the chart types / components the platform uses are registered.
 * Slices import `echarts` from here, never from 'echarts' directly, so the bundle stays predictable.
 */
import * as echarts from 'echarts/core';
import { LineChart, BarChart, PieChart, ScatterChart, GaugeChart, HeatmapChart, SankeyChart, CandlestickChart } from 'echarts/charts';
import {
  GridComponent,
  TooltipComponent,
  LegendComponent,
  DataZoomComponent,
  TitleComponent,
  ToolboxComponent,
  MarkLineComponent,
  MarkAreaComponent,
  MarkPointComponent,
  VisualMapComponent,
  DatasetComponent,
  TransformComponent,
  AriaComponent,
} from 'echarts/components';
import { CanvasRenderer } from 'echarts/renderers';
import { palette } from '@/theme/tokens';

echarts.use([
  LineChart, BarChart, PieChart, ScatterChart, GaugeChart, HeatmapChart, SankeyChart, CandlestickChart,
  GridComponent, TooltipComponent, LegendComponent, DataZoomComponent, TitleComponent, ToolboxComponent,
  MarkLineComponent, MarkAreaComponent, MarkPointComponent, VisualMapComponent, DatasetComponent, TransformComponent, AriaComponent,
  CanvasRenderer,
]);

/** Categorical series palette (distinguishable in light and dark; not reused for status colours). */
export const chartPalette = ['#3b9dff', '#22c7b8', '#f59e0b', '#a78bfa', '#e879b9', '#84cc16', '#fb7185', '#38bdf8'];

function themeFor(mode: 'dark' | 'light') {
  const p = palette[mode];
  const axis = {
    axisLine: { lineStyle: { color: p.border } },
    axisTick: { lineStyle: { color: p.border } },
    axisLabel: { color: p.textMuted },
    splitLine: { lineStyle: { color: p.border, opacity: 0.6 } },
    nameTextStyle: { color: p.textMuted },
  };
  return {
    color: chartPalette,
    backgroundColor: 'transparent',
    textStyle: { fontFamily: 'Inter, system-ui, sans-serif', color: p.text },
    title: { textStyle: { color: p.text }, subtextStyle: { color: p.textMuted } },
    legend: { textStyle: { color: p.textMuted }, inactiveColor: p.border },
    categoryAxis: axis,
    valueAxis: axis,
    timeAxis: axis,
    logAxis: axis,
    tooltip: {
      backgroundColor: p.paperAlt,
      borderColor: p.border,
      textStyle: { color: p.text },
      axisPointer: { lineStyle: { color: p.textMuted }, crossStyle: { color: p.textMuted } },
    },
    dataZoom: { textStyle: { color: p.textMuted }, borderColor: p.border },
    toolbox: { iconStyle: { borderColor: p.textMuted } },
  };
}

echarts.registerTheme('discom-dark', themeFor('dark'));
echarts.registerTheme('discom-light', themeFor('light'));

export { echarts };
export type { EChartsCoreOption as EChartsOption } from 'echarts/core';
