---
key: SOP-13
title: Communication Failure and Stale Telemetry Handling
category: operating_procedure
---
# Communication Failure and Stale Telemetry Handling

> SYNTHETIC TRAINING MATERIAL — written for the demonstration platform. It is not an actual DISCOM standard operating procedure.

## 1. Detection
Each asset has a last-communication timestamp. An asset is **stale** when no message has arrived for longer than the configured period (default 120 seconds for SCADA assets). Smart meters report on a slower cycle, so a meter is flagged as not communicating when no reading has arrived for 24 hours. Stale assets are shown in grey on the map and diagram and the last known values are shown with their age.

## 2. Classify the cause
- **Single asset silent:** possible RTU, modem or SIM failure, power loss at the site, or a meter fault.
- **Many assets of one substation silent:** gateway or communication link failure at that substation.
- **All assets silent:** a failure of the integration link or the source system; check the Integration Hub status and the broker connection first.
- **Silent plus zero current at neighbours:** possibly a real outage rather than a communication failure; confirm with the OMS and last-gasp messages.

## 3. Actions
1. Check the integration dashboard for connector errors and the last successful synchronisation time.
2. If the platform is healthy, raise a communication-failure alert and a field task to inspect the device.
3. Do not take operational decisions on stale values; use alternative evidence (neighbouring feeders, AMI data).
4. When communication returns, verify the data quality flag and fill any gaps from the history API.

## 4. Data quality flags
Each message carries a quality flag: good, suspect, bad or stale. Suspect values (for example spikes) are stored but excluded from alerts that require sustained conditions. Gaps in the message sequence number indicate lost messages and are counted by the integration hub.
