# Screenshots (captured from the running local stack on 2026-11-12)

Taken from the production builds served by `scripts/run_local_stack.py` (main UI `:3000`, simulator portal `:3001`) against the live simulator, at a 1366×850 emulated viewport. Data is simulator-generated and synthetic.
Only six clean captures were obtained: the embedded browser pane resized between calls, so many captures came out cropped or timed out; those were discarded and the other pages were verified structurally instead (see `docs/status/QA-UI.md`).

| File | App / page / theme | What it shows |
|---|---|---|
| `main-dashboard-operational-light.jpg` | Main · Dashboard (Operational view) · light | Infrastructure strip (10 substations, 50 feeders, 200 DTs, 2 000 consumers/meters, 12 DER, 178 MVA), live KPIs (79 MW demand, 49.99 Hz, 1.002 pu), attention cards with drill-down arrows |
| `main-dashboard-executive-dark.jpg` | Main · Dashboard (Executive view, viewer role) · dark | Daily demand/generation curve (≈40 MW night trough → 86.8 MW peak), energy 1 652 MWh, network losses 4.99 %, available transformer capacity 92.8 MVA, role-limited navigation |
| `main-gis-light.jpg` | Main · GIS map · light | Leaflet map around Ahmedabad/Gandhinagar, 15-layer panel with live counts (Consumers now 2 000), colour legend, clustered markers with worst-status colouring, live "Warning" chip |
| `main-rms-light.jpg` | Main · RMS Monitoring · light | Live per-feeder table: voltage pu / kV, current, P, Q, S, status chips, asset-type tabs, refresh selector, status filters |
| `main-alerts-dark.jpg` | Main · Alerts & Events · dark | Severity KPIs, unacknowledged/escalated counts, live alert table with categories, states and values vs limits |
| `sim-dashboard-light.jpg` | Simulator portal · Dashboard · light | 10 substations / 50 feeders / 230 transformers / 2 000 meters, live demand & generation, connected-main-app status, MQTT publishing counters, synthetic-data disclaimer |
