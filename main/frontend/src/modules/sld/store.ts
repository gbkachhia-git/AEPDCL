/**
 * SLD editor state (zustand). Working copy = React Flow nodes/edges; `committed` = the last state sent to the server.
 * Every user action ends in `commit(label)`: the difference between the working copy and `committed` becomes ONE
 * undoable operation (do/undo patches) that is appended to the server-side draft — so the history survives closing the
 * browser. Undo/redo are executed by the server (it owns the log) and the returned patch is applied locally.
 */
import { applyEdgeChanges, applyNodeChanges, type Connection, type Edge, type EdgeChange, type Node, type NodeChange } from '@xyflow/react';
import { create } from 'zustand';
import { useAuth } from '@/stores/auth';
import { errorMessage } from '@/lib/http';
import { sldApi, type DiagramResponse } from './api';
import { docToFlow, flowToDoc, EDGE_RENDER_TYPE } from './convert';
import { reclassify } from './levels';
import { applyPatch, downstreamIds, edgeId, isEmptyPatch, makeNode, makePatch, companionLoad } from './patch';
import { checkConnectionLocal } from './rules';
import type { DiagramMeta, DraftInfo, Level, NodeLive, Overlay, Patch, Rules, SldDoc, SldNode, SldType, ValidationReport, VersionMeta } from './types';

type FlowDoc = Pick<SldDoc, 'nodes' | 'edges'>;
export interface Toast {
  severity: 'success' | 'info' | 'warning' | 'error';
  message: string;
  key: number;
}
interface SldState {
  diagramId: number | null;
  meta: DiagramMeta | null;
  version: (VersionMeta & { doc?: SldDoc }) | null;
  versions: VersionMeta[];
  rules: Rules | null;
  nodes: Node[];
  edges: Edge[];
  committed: FlowDoc;
  baseline: FlowDoc | null;
  loading: boolean;
  error: string | null;
  loadMs: number | null;
  readOnly: boolean;
  // history (server owned)
  cursor: number;
  canUndo: boolean;
  canRedo: boolean;
  history: NonNullable<DraftInfo['history']>;
  sync: 'saved' | 'saving' | 'offline';
  dirty: boolean;
  draftNote: string | null;
  // validation / overlay
  validation: ValidationReport | null;
  invalid: Set<string>;
  changeStatus: Record<string, 'new' | 'modified'>;
  newEdges: Set<string>;
  overlayOn: boolean;
  gapsOn: boolean;
  overlay: Overlay | null;
  live: Record<string, NodeLive>;
  overlayBusy: boolean;
  selection: { nodes: string[]; edges: string[] };
  toast: Toast | null;
  focusTick: { id: string; n: number } | null;

  load: (id: number) => Promise<void>;
  reset: () => void;
  say: (severity: Toast['severity'], message: string) => void;
  onNodesChange: (c: NodeChange[]) => void;
  onEdgesChange: (c: EdgeChange[]) => void;
  setSelection: (nodes: string[], edges: string[]) => void;
  currentDoc: () => FlowDoc;
  commit: (label: string) => boolean;
  scheduleCommit: (label: string) => void;
  flush: () => Promise<void>;
  undo: () => Promise<void>;
  redo: () => Promise<void>;
  connect: (c: Connection) => Promise<void>;
  addNode: (type: SldType, pos: { x: number; y: number }) => string;
  editNode: (id: string, data: Partial<SldNode['data']>, label?: string) => void;
  editEdge: (id: string, data: Record<string, unknown>) => void;
  deleteSelection: () => void;
  rotateSelected: (deg: number) => void;
  selectDownstream: (id: string) => void;
  insertOnEdge: (edgeId: string, type: SldType) => Promise<void>;
  moveCircuit: (id: string, dx: number, dy: number) => Promise<void>;
  rotateCircuit: (id: string, deg: number, rotateNodes: boolean) => Promise<void>;
  refreshValidation: () => Promise<void>;
  refreshOverlay: () => Promise<void>;
  setOverlayOn: (on: boolean) => void;
  setGapsOn: (on: boolean) => void;
  applyTelemetry: (assetId: string, values: Record<string, number | boolean | null>, c: ClassifierFns) => void;
  refreshVersions: () => Promise<void>;
  saveVersion: (comment: string) => Promise<VersionMeta | null>;
  openVersion: (n: number) => Promise<void>;
  focusNode: (id: string) => void;
  loadHistory: () => Promise<void>;
  replaceDoc: (doc: FlowDoc, label: string) => void;
}

export type ClassifierFns = Parameters<typeof reclassify>[2];

let queue: Promise<unknown> = Promise.resolve();
let commitTimer: ReturnType<typeof setTimeout> | null = null;
let commitLabel = 'Edit';
let validateTimer: ReturnType<typeof setTimeout> | null = null;
let overlayTimer: ReturnType<typeof setTimeout> | null = null;
let toastN = 0;

const emptyDoc = (): FlowDoc => ({ nodes: [], edges: [] });
const norm = (doc: FlowDoc): FlowDoc => {
  const f = docToFlow(doc);
  return flowToDoc(f.nodes, f.edges);
};
const key = (n: SldNode) => n.data.asset_id || n.id;
const nodeSig = (n: SldNode) => JSON.stringify({ t: n.type, d: { ...n.data, layer: undefined } });

function indexAssets(nodes: Node[]): Map<string, string[]> {
  const m = new Map<string, string[]>();
  for (const n of nodes) {
    const a = (n.data as SldNode['data']).asset_id;
    if (a) (m.get(a) ?? m.set(a, []).get(a)!).push(n.id);
  }
  return m;
}
let assetIndex = new Map<string, string[]>();

export const useSld = create<SldState>((set, get) => {
  const enqueue = <T,>(fn: () => Promise<T>): Promise<T | undefined> => {
    set({ sync: 'saving' });
    const p = queue.then(fn).then(
      (r) => {
        set({ sync: 'saved' });
        return r;
      },
      (e) => {
        set({ sync: 'offline' });
        get().say('error', `Could not sync with the server: ${errorMessage(e)}`);
        return undefined;
      },
    );
    queue = p.catch(() => undefined);
    return p;
  };

  const setDoc = (doc: FlowDoc, keepSelection = true) => {
    const cur = get();
    const f = docToFlow(doc, keepSelection ? cur.nodes : undefined);
    assetIndex = indexAssets(f.nodes);
    set({ nodes: f.nodes, edges: f.edges });
  };

  const afterEdit = () => {
    if (validateTimer) clearTimeout(validateTimer);
    validateTimer = setTimeout(() => void get().refreshValidation(), 600);
    if (get().overlayOn) {
      if (overlayTimer) clearTimeout(overlayTimer);
      overlayTimer = setTimeout(() => void get().refreshOverlay(), 900);
    }
    recomputeChange();
  };

  const recomputeChange = () => {
    const { baseline, nodes, edges } = get();
    if (!baseline) return set({ changeStatus: {}, newEdges: new Set() });
    const base = new Map(baseline.nodes.map((n) => [key(n), nodeSig(n)]));
    const cur = flowToDoc(nodes, edges);
    const cs: Record<string, 'new' | 'modified'> = {};
    for (const n of cur.nodes) {
      if (n.data.stub || n.data.virtual || n.data.junction) continue;
      const b = base.get(key(n));
      if (b === undefined) cs[n.id] = 'new';
      else if (b !== nodeSig(n)) cs[n.id] = 'modified';
    }
    const pair = (s: string, t: string) => (s < t ? `${s}|${t}` : `${t}|${s}`);
    const bn = new Map(baseline.nodes.map((n) => [n.id, key(n)]));
    const bp = new Set(baseline.edges.map((e) => pair(bn.get(e.source) ?? e.source, bn.get(e.target) ?? e.target)));
    const cn = new Map(cur.nodes.map((n) => [n.id, key(n)]));
    const ne = new Set(cur.edges.filter((e) => !bp.has(pair(cn.get(e.source) ?? e.source, cn.get(e.target) ?? e.target))).map((e) => e.id));
    set({ changeStatus: cs, newEdges: ne });
  };

  return {
    diagramId: null, meta: null, version: null, versions: [], rules: null, nodes: [], edges: [], committed: emptyDoc(), baseline: null, loading: false, error: null, loadMs: null,
    readOnly: true, cursor: 0, canUndo: false, canRedo: false, history: [], sync: 'saved', dirty: false, draftNote: null, validation: null, invalid: new Set(),
    changeStatus: {}, newEdges: new Set(), overlayOn: true, gapsOn: false, overlay: null, live: {}, overlayBusy: false, selection: { nodes: [], edges: [] }, toast: null, focusTick: null,

    say: (severity, message) => set({ toast: { severity, message, key: ++toastN } }),
    reset: () => {
      queue = Promise.resolve();
      assetIndex = new Map();
      set({ diagramId: null, meta: null, version: null, versions: [], nodes: [], edges: [], committed: emptyDoc(), baseline: null, validation: null, invalid: new Set(), overlay: null, live: {}, history: [], cursor: 0,
        canUndo: false, canRedo: false, dirty: false, error: null, draftNote: null, selection: { nodes: [], edges: [] }, loadMs: null });
    },

    load: async (id) => {
      const t0 = performance.now();
      get().reset();
      set({ loading: true, diagramId: id });
      try {
        const canEdit = useAuth.getState().can('sld:edit');
        const [rules, resp] = await Promise.all([get().rules ? Promise.resolve(get().rules as Rules) : sldApi.rules(), sldApi.get(id)]);
        let doc: SldDoc = resp.version.doc;
        let cursor = 0;
        let history: DraftInfo['history'] = [];
        let can = { undo: false, redo: false };
        let note: string | null = null;
        let dirty = false;
        if (canEdit && resp.draft?.exists) {
          const dr = await sldApi.draft(id);
          if (dr.doc) {
            doc = dr.doc;
            cursor = dr.cursor ?? 0;
            history = dr.history ?? [];
            can = { undo: !!dr.can_undo, redo: !!dr.can_redo };
            dirty = JSON.stringify(norm(dr.doc)) !== JSON.stringify(norm(resp.version.doc));
            if ((dr.base_version ?? 0) < resp.diagram.current_version) note = `Your working draft is based on v${dr.base_version}, but v${resp.diagram.current_version} exists now.`;
          }
        }
        const pub = resp.diagram.published_version;
        let baseline: FlowDoc | null = null;
        if (pub != null) baseline = pub === resp.version.version ? resp.version.doc : (await sldApi.version(id, pub)).doc;
        const f = docToFlow(doc);
        assetIndex = indexAssets(f.nodes);
        set({ meta: resp.diagram, version: resp.version, rules, nodes: f.nodes, edges: f.edges, committed: flowToDoc(f.nodes, f.edges), baseline, readOnly: !canEdit, cursor, history: history ?? [],
          canUndo: can.undo, canRedo: can.redo, dirty, draftNote: note, loading: false, loadMs: Math.round(performance.now() - t0) });
        recomputeChange();
        void get().refreshVersions();
        void get().refreshValidation();
        void get().refreshOverlay();
      } catch (e) {
        set({ loading: false, error: errorMessage(e) });
      }
    },

    currentDoc: () => flowToDoc(get().nodes, get().edges),

    onNodesChange: (changes) => {
      const ro = get().readOnly;
      const allowed = ro ? changes.filter((c) => c.type === 'select' || c.type === 'dimensions') : changes;
      set({ nodes: applyNodeChanges(allowed, get().nodes) });
    },
    onEdgesChange: (changes) => {
      const ro = get().readOnly;
      set({ edges: applyEdgeChanges(ro ? changes.filter((c) => c.type === 'select') : changes, get().edges) });
    },
    setSelection: (nodes, edges) => {
      const s = get().selection;
      if (s.nodes.join() === nodes.join() && s.edges.join() === edges.join()) return;
      set({ selection: { nodes, edges } });
    },

    commit: (label) => {
      if (commitTimer) {
        clearTimeout(commitTimer);
        commitTimer = null;
      }
      const { diagramId, committed, nodes, edges, readOnly } = get();
      if (diagramId == null || readOnly) return false;
      const after = flowToDoc(nodes, edges);
      const doP = makePatch(committed, after);
      if (isEmptyPatch(doP)) return false;
      const undoP = makePatch(after, committed);
      set({ committed: after, dirty: true });
      assetIndex = indexAssets(nodes);
      void enqueue(() =>
        sldApi.pushOp(diagramId, label, doP, undoP).then((info) => {
          set({ cursor: info.cursor ?? 0, canUndo: !!info.can_undo, canRedo: !!info.can_redo });
        }),
      );
      afterEdit();
      return true;
    },
    scheduleCommit: (label) => {
      commitLabel = label;
      if (commitTimer) clearTimeout(commitTimer);
      commitTimer = setTimeout(() => {
        commitTimer = null;
        get().commit(commitLabel);
      }, 650);
    },
    flush: async () => {
      if (commitTimer) get().commit(commitLabel);
      await queue;
    },

    undo: async () => {
      await get().flush();
      const id = get().diagramId;
      if (id == null || !get().canUndo) return;
      await enqueue(async () => {
        const r = await sldApi.undo(id);
        const doc = applyPatch(get().currentDoc(), r.patch);
        setDoc(doc);
        set({ committed: doc, cursor: r.cursor ?? 0, canUndo: !!r.can_undo, canRedo: !!r.can_redo });
        get().say('info', `Undid: ${r.label}`);
      });
      afterEdit();
    },
    redo: async () => {
      await get().flush();
      const id = get().diagramId;
      if (id == null || !get().canRedo) return;
      await enqueue(async () => {
        const r = await sldApi.redo(id);
        const doc = applyPatch(get().currentDoc(), r.patch);
        setDoc(doc);
        set({ committed: doc, cursor: r.cursor ?? 0, canUndo: !!r.can_undo, canRedo: !!r.can_redo });
        get().say('info', `Redid: ${r.label}`);
      });
      afterEdit();
    },

    connect: async (c) => {
      const s = get();
      if (s.readOnly || !s.rules || !c.source || !c.target) return;
      const doc = s.currentDoc();
      const src = doc.nodes.find((n) => n.id === c.source);
      const tgt = doc.nodes.find((n) => n.id === c.target);
      if (!src || !tgt) return;
      const bothFeeders = src.type === 'feeder' && tgt.type === 'feeder';
      const local = checkConnectionLocal(s.rules, doc, c, bothFeeders);
      if (!local.ok) return get().say('error', `Connection refused: ${local.reasons.filter((r) => r.severity === 'error').map((r) => r.message).join('; ')}`);
      try {
        const server = await sldApi.checkConnection({ ...doc, nodes: doc.nodes }, src, tgt, c.sourceHandle, c.targetHandle, bothFeeders);
        if (!server.ok) return get().say('error', `Connection refused by the grid rules: ${server.reasons.filter((r) => r.severity === 'error').map((r) => r.message).join('; ')}`);
      } catch {
        get().say('warning', 'Grid-rule service unreachable - connection checked locally only');
      }
      const volt = (rulesPort: string | undefined, n: SldNode) => (rulesPort ? (n.data[rulesPort] as number | undefined) : undefined);
      const sv = volt(s.rules.ports[src.type]?.[c.sourceHandle ?? '']?.v, src);
      const e: Edge = {
        id: edgeId(c.source, c.sourceHandle, c.target, c.targetHandle), source: c.source, target: c.target, sourceHandle: c.sourceHandle ?? undefined, targetHandle: c.targetHandle ?? undefined,
        type: EDGE_RENDER_TYPE, data: { connection_type: bothFeeders ? 'tie' : 'line', normally_open: bothFeeders, voltage_kv: sv ?? null },
      };
      set({ edges: [...s.edges.filter((x) => x.id !== e.id), e] });
      get().commit(`Connect ${src.data.asset_id ?? src.id} to ${tgt.data.asset_id ?? tgt.id}`);
      get().say('success', `Connected ${src.data.asset_id ?? src.id} → ${tgt.data.asset_id ?? tgt.id}`);
    },

    addNode: (type, pos) => {
      const s = get();
      if (s.readOnly) return '';
      const doc = s.currentDoc();
      const node = makeNode(type, doc, pos, s.rules ?? undefined, s.overlay?.summary.unregistered ?? []);
      const nn: Node[] = [{ ...(node as unknown as Node), selected: true } as Node];
      let ne: Edge[] = [];
      if (type === 'distribution_transformer') {
        const { node: ln, edge } = companionLoad(node, s.rules ?? undefined);
        nn.push(ln as unknown as Node);
        ne = [{ ...edge, type: EDGE_RENDER_TYPE, sourceHandle: 'lv', targetHandle: 'conn' } as unknown as Edge];
      }
      set({ nodes: [...s.nodes.map((n) => ({ ...n, selected: false })), ...nn], edges: [...s.edges, ...ne] });
      get().commit(`Add ${node.data.asset_id}`);
      return node.id;
    },

    editNode: (id, data, label) => {
      if (get().readOnly) return;
      set({ nodes: get().nodes.map((n) => (n.id === id ? ({ ...n, data: { ...n.data, ...data } } as Node) : n)) });
      get().scheduleCommit(label ?? `Edit ${id}`);
    },
    editEdge: (id, data) => {
      if (get().readOnly) return;
      set({ edges: get().edges.map((e) => (e.id === id ? ({ ...e, data: { ...e.data, ...data } } as Edge) : e)) });
      get().scheduleCommit(`Edit link ${id}`);
    },

    deleteSelection: () => {
      const s = get();
      if (s.readOnly) return;
      const gone = new Set(s.nodes.filter((n) => n.selected && !(n.data as SldNode['data']).stub).map((n) => n.id));
      const goneE = new Set(s.edges.filter((e) => e.selected).map((e) => e.id));
      if (!gone.size && !goneE.size) return;
      set({ nodes: s.nodes.filter((n) => !gone.has(n.id)), edges: s.edges.filter((e) => !goneE.has(e.id) && !gone.has(e.source) && !gone.has(e.target)) });
      get().commit(gone.size ? `Delete ${gone.size} element${gone.size > 1 ? 's' : ''}` : 'Delete link');
    },

    rotateSelected: (deg) => {
      const s = get();
      if (s.readOnly) return;
      const sel = s.nodes.filter((n) => n.selected);
      if (!sel.length) return;
      const ids = new Set(sel.map((n) => n.id));
      set({ nodes: s.nodes.map((n) => (ids.has(n.id) ? ({ ...n, rotation: ((((n as unknown as { rotation?: number }).rotation ?? 0) + deg) % 360 + 360) % 360 } as unknown as Node) : n)) });
      get().commit(`Rotate ${deg > 0 ? '+' : ''}${deg}°`);
    },

    selectDownstream: (id) => {
      const ids = downstreamIds(get().currentDoc(), id);
      set({ nodes: get().nodes.map((n) => ({ ...n, selected: ids.has(n.id) })) });
      get().say('info', `Selected the circuit downstream of ${id} (${ids.size} elements) - drag any selected element to move them together`);
    },

    insertOnEdge: async (eid, type) => {
      const s = get();
      if (s.readOnly) return;
      const doc = s.currentDoc();
      const e = doc.edges.find((x) => x.id === eid);
      if (!e) return;
      const a = doc.nodes.find((n) => n.id === e.source)!;
      const b = doc.nodes.find((n) => n.id === e.target)!;
      const node = makeNode(type, doc, { x: (a.position.x + (b.position.x + (b.width ?? 40))) / 2, y: (a.position.y + (a.height ?? 40) + b.position.y) / 2 }, s.rules ?? undefined);
      try {
        const r = await sldApi.insertNode(doc, eid, node);
        await applyServerOp(`Insert ${node.data.asset_id} on link`, r.patch, r.undo_patch);
        get().say('success', `Inserted ${node.data.asset_id} between ${a.data.asset_id ?? a.id} and ${b.data.asset_id ?? b.id}`);
      } catch (err) {
        get().say('error', errorMessage(err));
      }
    },
    moveCircuit: async (id, dx, dy) => {
      try {
        const r = await sldApi.moveCircuit(get().currentDoc() as SldDoc, id, dx, dy);
        await applyServerOp(`Move circuit of ${id}`, r.patch, r.undo_patch);
      } catch (err) {
        get().say('error', errorMessage(err));
      }
    },
    rotateCircuit: async (id, deg, rotateNodes) => {
      try {
        const r = await sldApi.rotateCircuit(get().currentDoc() as SldDoc, id, deg, rotateNodes);
        await applyServerOp(`Rotate circuit of ${id} by ${deg}°`, r.patch, r.undo_patch);
      } catch (err) {
        get().say('error', errorMessage(err));
      }
    },

    replaceDoc: (doc, label) => {
      const before = get().committed;
      setDoc(doc, false);
      void label;
      set({ committed: before });
      get().commit(label);
    },

    refreshValidation: async () => {
      const id = get().diagramId;
      if (id == null) return;
      try {
        const v = await sldApi.validate(get().currentDoc() as SldDoc);
        const bad = new Set<string>();
        v.issues.filter((i) => i.severity === 'error').forEach((i) => i.nodes.forEach((n) => bad.add(n)));
        set({ validation: v, invalid: bad });
      } catch {
        /* validation is advisory; the server re-validates on save/submit */
      }
    },

    refreshOverlay: async () => {
      if (get().overlayBusy || get().diagramId == null) return;
      set({ overlayBusy: true });
      try {
        const o = await sldApi.live(get().currentDoc() as SldDoc);
        set({ overlay: o, live: o.nodes });
      } catch {
        /* keep the last overlay; the badge shows its age */
      } finally {
        set({ overlayBusy: false });
      }
    },
    setOverlayOn: (on) => {
      set({ overlayOn: on });
      if (on) void get().refreshOverlay();
    },
    setGapsOn: (on) => set({ gapsOn: on }),

    applyTelemetry: (assetId, values, c) => {
      const ids = assetIndex.get(assetId);
      if (!ids?.length) return;
      const live = { ...get().live };
      for (const id of ids) {
        const prev = live[id];
        if (prev) live[id] = reclassify(prev, values, c);
      }
      set({ live });
    },

    refreshVersions: async () => {
      const id = get().diagramId;
      if (id == null) return;
      try {
        const r = await sldApi.versions(id);
        set({ versions: r.items, meta: r.diagram });
      } catch {
        /* ignore */
      }
    },

    saveVersion: async (comment) => {
      const id = get().diagramId;
      if (id == null) return null;
      await get().flush();
      try {
        const r = await sldApi.saveVersion(id, comment || undefined);
        set({ dirty: false, meta: r.diagram });
        await get().refreshVersions();
        get().say('success', `Saved as version ${r.version.version}${r.validation && !r.validation.valid ? ` - ${r.validation.errors} validation error(s) must be fixed before approval` : ''}`);
        return r.version;
      } catch (e) {
        get().say('error', errorMessage(e));
        return null;
      }
    },

    openVersion: async (n) => {
      const id = get().diagramId;
      if (id == null || get().readOnly) return;
      try {
        const v = await sldApi.version(id, n);
        await get().flush();
        const doc = norm(v.doc);
        const before = get().committed;
        setDoc(doc, false);
        set({ committed: before });
        get().commit(`Load version ${n}`);
        get().say('info', `Loaded version ${n} into the editor (undoable)`);
      } catch (e) {
        get().say('error', errorMessage(e));
      }
    },

    loadHistory: async () => {
      const id = get().diagramId;
      if (id == null || get().readOnly) return;
      try {
        const d = await sldApi.draft(id);
        if (d.exists) set({ history: d.history ?? [], cursor: d.cursor ?? 0, canUndo: !!d.can_undo, canRedo: !!d.can_redo });
      } catch {
        /* ignore */
      }
    },

    focusNode: (id) => {
      set({ nodes: get().nodes.map((n) => ({ ...n, selected: n.id === id })), focusTick: { id, n: (get().focusTick?.n ?? 0) + 1 } });
    },
  };

  /** Apply a patch computed by the server (insert / move / rotate): update local state and log it as one undoable step. */
  async function applyServerOp(label: string, doP: Patch, undoP: Patch): Promise<void> {
    const id = get().diagramId;
    if (id == null) return;
    await get().flush();
    const doc = applyPatch(get().currentDoc(), doP);
    setDoc(doc);
    set({ committed: doc, dirty: true });
    await enqueue(() => sldApi.pushOp(id, label, doP, undoP).then((info) => set({ cursor: info.cursor ?? 0, canUndo: !!info.can_undo, canRedo: !!info.can_redo })));
    afterEdit();
  }
});

export type { DiagramResponse };
export type { Level };
