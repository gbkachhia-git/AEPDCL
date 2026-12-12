/** Types for the GIS backend (`/api/v1/gis/*`). Server classes use snake_case (`no_comms`, `de_energised`). */

export type Cls = 'normal' | 'warning' | 'high' | 'critical' | 'no_comms' | 'de_energised' | 'unknown' | 'static';
export type Metric = 'status' | 'loading' | 'voltage' | 'comms' | 'losses' | 'outage';
export type Comm = 'ok' | 'stale' | 'none' | 'n/a';

export interface LegendItem {
  label: string;
  color: string;
  dashed?: boolean;
}

export interface LayerDef {
  key: string;
  name: string;
  group: 'Assets' | 'DER' | 'Analysis' | 'Operations' | string;
  kind: 'asset' | 'overlay';
  geometry: 'point' | 'line' | 'mixed';
  types: string[];
  detail_types: string[];
  default_visible: boolean;
  min_zoom: number;
  cluster_below_zoom: number;
  metric: Metric | null;
  description: string;
  order: number;
  feature_count: number | null;
  legend: LegendItem[];
  available: boolean;
  availability_note: string | null;
}

export interface LayersResponse {
  layers: LayerDef[];
  colour_by: { key: Metric; label: string; legend: LegendItem[] }[];
  metrics: Metric[];
  colors: Record<string, string>;
  stale_after_s: number;
  total_assets: number;
}

export type Geometry =
  | { type: 'Point'; coordinates: [number, number] }
  | { type: 'LineString'; coordinates: [number, number][] };

export interface FeatureProps {
  asset_id: string;
  asset_type: string;
  name: string;
  status?: string;
  substation_id?: string | null;
  feeder_id?: string | null;
  voltage_kv?: number | null;
  rated_kva?: number | null;
  rated_a?: number | null;
  health_score?: number | null;
  synthetic?: boolean;
  cls: Cls;
  status_class?: Cls;
  color: string;
  metric?: Metric;
  value?: number | null;
  unit?: string | null;
  comm?: Comm;
  de?: boolean;
  loading_pct?: number | null;
  v_pu?: number | null;
  p_kw?: number | null;
  ts?: string | null;
  position?: 'open' | 'closed' | null;
  abnormal_position?: boolean;
  // clusters
  cluster?: boolean;
  count?: number;
  classes?: Record<string, number>;
  bbox?: [number, number, number, number];
  sample?: string[];
  // overlays
  label?: string | null;
  root?: boolean;
  seg_index?: number;
  serving_dt?: string | null;
  from_node?: string | null;
  loss_kw?: number | null;
  loss_pct?: number | null;
  input_kw?: number | null;
  output_kw?: number | null;
  partial?: boolean;
  basis?: string;
  fault_id?: string;
  kind?: string;
  severity?: string;
  message?: string;
  inferred?: boolean;
  [k: string]: unknown;
}

export interface Feature {
  type: 'Feature';
  id: string;
  geometry: Geometry;
  properties: FeatureProps;
}

export interface FeatureCollection {
  type: 'FeatureCollection';
  features: Feature[];
  layer: string;
  metric: Metric | null;
  zoom?: number;
  returned: number;
  truncated: boolean;
  clustered?: boolean;
  below_min_zoom?: boolean;
  min_zoom?: number;
  as_of: string;
  data_class: string;
  meta?: Record<string, any>;
}

export interface StatusItem {
  c: Cls; // class for the requested metric
  sc: Cls; // composite class
  v: number | null;
  m: Comm;
  de: boolean;
  l: number | null; // loading %
  u: number | null; // voltage pu
  p: number | null; // kW
  pos: 'open' | 'closed' | null;
  t: string | null;
}

export interface StatusResponse {
  as_of: string;
  metric: Metric;
  count: number;
  items: Record<string, StatusItem>;
}

export interface AttentionItem {
  asset_id: string;
  name: string;
  asset_type: string;
  cls: Cls;
  color: string;
  reason: string;
  value: number | null;
  feeder_id: string | null;
  substation_id: string | null;
  lat: number | null;
  lon: number | null;
  ts: string | null;
}

export interface AttentionResponse {
  counts: Record<string, number>;
  items: AttentionItem[];
  total: number;
  as_of: string;
}

export interface SearchItem {
  kind: 'asset' | 'org_unit' | 'consumer';
  id: string;
  asset_id: string | null;
  asset_type: string;
  name: string;
  feeder_id: string | null;
  substation_id: string | null;
  lat: number | null;
  lon: number | null;
  bbox: [number, number, number, number] | null;
  geometry_type: string | null;
  zoom: number | null;
  rank: number;
  label: string;
}

export interface TraceNode {
  asset_id: string;
  asset_type: string;
  name: string;
  depth: number;
  parent: string | null;
  lon: number | null;
  lat: number | null;
  state?: string | null;
  blocked?: boolean;
}

export interface TraceSide {
  nodes: TraceNode[];
  edges: { from: string; to: string; type: string | null; state: string | null; coords: [number, number][]; depth: number }[];
  count_by_type: Record<string, number>;
  boundary: unknown[];
}

export interface TraceResponse {
  asset: { asset_id: string; asset_type: string; name: string; lat: number | null; lon: number | null };
  upstream: TraceSide;
  downstream: TraceSide;
  feeder_ids: string[];
}

export interface PanelData {
  asset_id: string;
  name: string;
  asset_type: string;
  status: string;
  synthetic: boolean;
  substation: { asset_id: string; asset_type: string | null; name: string | null } | null;
  feeder: { asset_id: string; asset_type: string | null; name: string | null } | null;
  org_path: { unit_id: string; name: string; level: string }[] | null;
  voltage_kv: number | null;
  rated_kva: number | null;
  rated_a: number | null;
  rated_kw: number | null;
  phases: number | null;
  lat: number | null;
  lon: number | null;
  health_score: number | null;
  commissioned_on: string | null;
  attrs: Record<string, unknown>;
  upstream: { asset_id: string; asset_type: string; name: string; connection_type: string; state: string }[];
  downstream: { asset_id: string; asset_type: string; name: string; depth: number }[];
  downstream_counts: Record<string, number>;
  downstream_total: number;
  consumer_count: number | null;
  live: {
    ts: string;
    last_seen_at: string;
    age_s: number | null;
    stale: boolean;
    quality: string | null;
    origin: string | null;
    values: Record<string, number | boolean | string | null>;
    source_asset_id?: string;
    data_class: string;
  } | null;
  status_snapshot: {
    cls: Cls;
    comm: Comm;
    de: boolean;
    loading_pct: number | null;
    v_pu: number | null;
    loading_class: Cls;
    voltage_class: Cls;
    p_kw: number | null;
    ts: string | null;
    age_s: number | null;
    position: 'open' | 'closed' | null;
    color: string;
    switch_state: string | null;
  };
  alarms: { id: number; category: string; severity: string; title: string; state: string; raised_at: string; value?: number | null; threshold?: number | null; unit?: string | null }[];
  alarms_available: boolean;
  outage: { outage_id: string; source: string; since?: string | null; cause?: string | null; affected_consumers?: number | null } | null;
  open_maintenance: number | null;
  next_maintenance_due: string | null;
  consumer?: { consumer_id: string; name: string | null; category: string | null; tariff: string | null; connected_load_kw: number | null; meter_id: string | null; dt_id: string | null; status: string } | null;
  links: Record<string, string>;
  data_class: string;
  as_of: string;
}

export interface TopologyNode {
  id: string;
  asset_type: string;
  name: string;
  voltage_kv: number | null;
  rated_kva: number | null;
  feeder_id: string | null;
  substation_id: string | null;
  cls: Cls;
  color: string;
  loading_pct: number | null;
  v_pu: number | null;
  position: 'open' | 'closed' | null;
  de: boolean;
  comm: Comm;
  ghost: boolean;
  x: number;
  y: number;
}

export interface TopologyEdge {
  id: string;
  source: string;
  target: string;
  type: string;
  state: 'open' | 'closed';
  normally_open: boolean;
  energised: boolean;
  length_km: number | null;
}

export interface TopologyResponse {
  scope: { asset_id: string; asset_type: string; name: string };
  nodes: TopologyNode[];
  ghosts: TopologyNode[];
  edges: TopologyEdge[];
  counts: Record<string, number>;
  layout: { width: number; height: number; x_step: number; y_step: number };
  truncated: boolean;
  as_of: string;
}

/** Bounding box as `minLon,minLat,maxLon,maxLat`. */
export type BBox = [number, number, number, number];
