---
key: REF-14
title: Platform Data Dictionary — Telemetry Fields and Tables
category: reference
---
# Platform Data Dictionary — Telemetry Fields and Tables

> SYNTHETIC TRAINING MATERIAL — written for the demonstration platform.

## 1. Main tables
- **assets:** every network element (substation, power transformer, busbar, breaker, isolator, feeder, distribution transformer, switch, smart meter, capacitor bank, solar, battery). Key columns: asset_id, asset_type, name, org_unit_id, substation_id, feeder_id, voltage_kv, rated_kva, lat, lon, status, health_score.
- **asset_connections:** electrical connectivity (from_asset_id, to_asset_id, connection_type, state, length_km, conductor data).
- **org_units:** hierarchy DISCOM → region → zone → circle → division → subdivision (MSEDCL structure; users may say "Zone 1" for the 1st zone by unit id or use names such as "Pune Zone").
- **consumers:** consumer master with category, tariff, connected load and the DT, feeder and meter they connect to.
- **telemetry:** time series of measurements per asset (one row per asset and timestamp). **telemetry_latest:** the most recent row per asset. **telemetry_hourly / telemetry_daily:** rollups with averages, maxima and energy deltas.
- **alerts:** alarms with severity, category, state and the asset concerned. **outages:** interruptions with start, restoration and affected assets.

## 2. Telemetry fields and units
v_r, v_y, v_b phase voltage in volts. v_ll_kv line voltage in kV. v_pu voltage in per unit. i_r, i_y, i_b phase currents in amperes; i_avg_a average current. freq_hz frequency. p_kw active power; q_kvar reactive power; s_kva apparent power; pf power factor. energy_kwh cumulative active energy register. demand_kw rolling demand. loading_pct loading percentage of rating. temp_c oil temperature. tap_pos tap position. soc_pct battery state of charge. irradiance_wm2 solar irradiance. thd_v_pct, thd_i_pct harmonic distortion.

## 3. Sign convention
Load-side assets report import as positive power. Reverse flow caused by DER appears as negative net power. For solar and battery assets power is positive when generating or discharging.

## 4. Data classes
Each value is classified as measured (from SCADA or AMI interface), calculated (for example a load-flow result), forecast, AI-inferred, or simulator-generated.

## 5. Time
Timestamps are stored in UTC. Daily boundaries for reports and questions use the Asia/Kolkata time zone.
