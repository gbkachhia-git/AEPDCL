import { useCallback, useRef, useState } from 'react';
import { api, ApiError } from '@/lib/http';
import { filenameFromDisposition } from './helpers';
import type { ReportFormat, ReportParams, RunRow } from './types';

export interface FileResult {
  blob: Blob;
  filename: string;
  runId: string | null;
  checksum: string | null;
}

/** Authenticated binary request. Error bodies are JSON even for blob requests — surface the server's message and code. */
async function requestFile(method: 'get' | 'post', url: string, body?: unknown, retry = true): Promise<FileResult> {
  const res = await api.request<Blob>({ url, method, data: body, responseType: 'blob', validateStatus: () => true, timeout: 300_000 });
  if (res.status === 401 && retry) {
    await api.get('/auth/me'); // triggers the shared token refresh
    return requestFile(method, url, body, false);
  }
  if (res.status >= 400) {
    let message = `Request failed (HTTP ${res.status})`;
    let code = 'http_error';
    try {
      const j = JSON.parse(await res.data.text());
      message = j?.error?.message ?? message;
      code = j?.error?.code ?? code;
    } catch {
      /* not JSON */
    }
    throw new ApiError(res.status, code, message);
  }
  const h = res.headers as Record<string, string | undefined>;
  return { blob: res.data, filename: filenameFromDisposition(h['content-disposition'], 'report'), runId: h['x-report-run-id'] ?? null, checksum: h['x-report-checksum'] ?? null };
}

export function saveBlob(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 10_000);
}

export const downloadRun = async (runId: string): Promise<FileResult> => {
  const f = await requestFile('get', `/reports/runs/${encodeURIComponent(runId)}/download`);
  saveBlob(f.blob, f.filename);
  return f;
};

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

export type GenState = { phase: 'idle' } | { phase: 'working'; message: string } | { phase: 'done'; message: string; runId: string | null; filename: string; checksum: string | null } | { phase: 'error'; message: string };

/**
 * Generate + download a report. Heavy reports (or `forceAsync`) use the async API: the run is queued server-side, polled until
 * finished, then the stored file (checksum-verified by the server) is downloaded.
 */
export function useGenerate() {
  const [state, setState] = useState<GenState>({ phase: 'idle' });
  const busy = useRef(false);
  const generate = useCallback(async (reportId: string, params: ReportParams, format: ReportFormat, asyncMode: boolean) => {
    if (busy.current) return;
    busy.current = true;
    try {
      setState({ phase: 'working', message: asyncMode ? 'Queued on the server…' : 'Generating…' });
      let f: FileResult;
      if (asyncMode) {
        const run = (await api.post<RunRow>('/reports/generate', { report_id: reportId, params, format, async: true })).data;
        let cur = run;
        for (let i = 0; i < 400 && (cur.status === 'queued' || cur.status === 'running'); i++) {
          setState({ phase: 'working', message: cur.status === 'queued' ? 'Queued on the server…' : 'Building report on the server…' });
          await sleep(1500);
          cur = (await api.get<RunRow>(`/reports/runs/${run.run_id}`)).data;
        }
        if (cur.status !== 'done') throw new ApiError(500, 'report_failed', cur.error || 'The report did not finish in time.');
        f = await requestFile('get', `/reports/runs/${encodeURIComponent(cur.run_id)}/download`);
      } else {
        f = await requestFile('post', '/reports/generate', { report_id: reportId, params, format });
      }
      saveBlob(f.blob, f.filename);
      setState({ phase: 'done', message: `Downloaded ${f.filename}`, runId: f.runId, filename: f.filename, checksum: f.checksum });
    } catch (e) {
      setState({ phase: 'error', message: e instanceof Error ? e.message : String(e) });
    } finally {
      busy.current = false;
    }
  }, []);
  return { state, generate, reset: () => setState({ phase: 'idle' }) };
}
