/** PNG / PDF export of the current diagram (viewport-independent: the whole diagram is rendered, not just what is on screen). */
import { getNodesBounds, getViewportForBounds, type Node } from '@xyflow/react';
import { toPng } from 'html-to-image';
import { jsPDF } from 'jspdf';

export interface ExportMeta {
  title: string;
  version: number | string;
  status: string;
  user: string;
  legend: { label: string; color: string }[];
}

const MAX_SIDE = 4096;

export async function renderPng(nodes: Node[], dark: boolean): Promise<{ dataUrl: string; width: number; height: number }> {
  const el = document.querySelector<HTMLElement>('.sld-canvas .react-flow__viewport');
  if (!el) throw new Error('Diagram canvas not found');
  if (!nodes.length) throw new Error('The diagram is empty');
  const bounds = getNodesBounds(nodes.filter((n) => !n.hidden));
  const pad = 60;
  let width = Math.ceil(bounds.width + pad * 2);
  let height = Math.ceil(bounds.height + pad * 2 + 30);
  const k = Math.min(1, MAX_SIDE / Math.max(width, height));
  width = Math.round(width * k);
  height = Math.round(height * k);
  const vp = getViewportForBounds(bounds, width, height, 0.05, 4, 0.08);
  const dataUrl = await toPng(el, {
    backgroundColor: dark ? '#0f172a' : '#ffffff',
    width,
    height,
    pixelRatio: 2,
    style: { width: `${width}px`, height: `${height}px`, transform: `translate(${vp.x}px, ${vp.y}px) scale(${vp.zoom})` },
    cacheBust: false,
  });
  return { dataUrl, width, height };
}

export function download(href: string, filename: string): void {
  const a = document.createElement('a');
  a.href = href;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
}

export const safeName = (s: string) => s.replace(/[^A-Za-z0-9._-]+/g, '_').replace(/^_+|_+$/g, '').slice(0, 80) || 'sld';

export async function exportPng(nodes: Node[], dark: boolean, meta: ExportMeta): Promise<void> {
  const { dataUrl } = await renderPng(nodes, dark);
  download(dataUrl, `${safeName(meta.title)}_v${meta.version}.png`);
}

/** PDF: A3 landscape with a title block (diagram, version, status, user, date) and the colour legend; image scaled to fit. */
export async function exportPdf(nodes: Node[], dark: boolean, meta: ExportMeta): Promise<void> {
  const { dataUrl, width, height } = await renderPng(nodes, false); // print on white regardless of theme
  void dark;
  const pdf = new jsPDF({ orientation: 'landscape', unit: 'mm', format: 'a3' });
  const pw = pdf.internal.pageSize.getWidth();
  const ph = pdf.internal.pageSize.getHeight();
  const m = 10;
  pdf.setFontSize(16).setFont('helvetica', 'bold').text(meta.title, m, m + 6);
  pdf.setFontSize(9).setFont('helvetica', 'normal').text(`Version ${meta.version} (${meta.status})  ·  exported ${new Date().toLocaleString()} by ${meta.user}  ·  DISCOM Grid Intelligence Platform`, m, m + 12);
  let lx = m;
  meta.legend.forEach((l) => {
    pdf.setFillColor(l.color).rect(lx, m + 16, 4, 4, 'F');
    pdf.setTextColor(60).setFontSize(8).text(l.label, lx + 5.5, m + 19.2);
    lx += 8 + pdf.getTextWidth(l.label);
  });
  pdf.setTextColor(0);
  const top = m + 24;
  const aw = pw - m * 2;
  const ah = ph - top - m - 6;
  const s = Math.min(aw / width, ah / height);
  pdf.addImage(dataUrl, 'PNG', m + (aw - width * s) / 2, top, width * s, height * s, undefined, 'FAST');
  pdf.setFontSize(7).setTextColor(110).text('Single-line diagram generated from the registered network topology. Colours reflect the operating status at export time.', m, ph - 6);
  pdf.save(`${safeName(meta.title)}_v${meta.version}.pdf`);
}
