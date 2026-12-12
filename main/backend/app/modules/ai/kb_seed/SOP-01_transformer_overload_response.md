---
key: SOP-01
title: Transformer Overload Response Procedure
category: operating_procedure
---
# Transformer Overload Response Procedure

> SYNTHETIC TRAINING MATERIAL — written for the demonstration platform. It is not an actual DISCOM standard operating procedure.

## 1. Purpose and scope
This procedure applies to distribution transformers (DT, 11/0.433 kV) and power transformers (PTR, 33/11 kV) whose loading exceeds the configured thresholds. Loading is the apparent power divided by the nameplate rating (kVA/MVA), or the winding current divided by rated current.

## 2. Loading classes
Normal below 80 %, warning 80–90 %, high 90–100 %, overloaded above 100 % of nameplate. The thresholds are configurable in the platform settings (`threshold.loading.*`). A transformer may carry short-time overloads, but sustained loading above 100 % accelerates insulation ageing (see GUIDE-06).

## 3. Immediate actions (overloaded DT, above 100 % for more than 15 minutes)
1. Confirm the reading: check the telemetry quality flag, the phase currents and the oil temperature. A single suspect sample is not an overload.
2. Check the feeder context: is the upstream feeder also loaded, and is the overload caused by a scenario such as a sudden load increase or a lost neighbouring DT?
3. Identify the consumers on the DT and any large new connections (consumer clusters, industrial loads).
4. Evaluate load transfer: can part of the LT network be shifted to a neighbouring DT with spare capacity, or can the DT be supplied through an alternate feeder using a normally-open tie switch?
5. Raise a work order for a capacity augmentation (a larger DT or an additional DT) if the loading has exceeded 90 % on more than three evening peaks in a month.
6. Record the action in the alert comments so the audit trail shows who decided what.

## 4. Power transformer (PTR) overload
Where a PTR exceeds 100 %, shift load to a parallel PTR on the same substation by operating the bus coupler, or transfer feeders to adjacent substations through tie switches. Never exceed the rated top-oil limit; if top-oil temperature passes the critical threshold, reduce load immediately.

## 5. Approval and safety
All switching is performed or explicitly approved by an authorised control-room operator (see SOP-05). The AI assistant may recommend options and estimate their impact; it never operates equipment.

## 6. Verification
After any load transfer confirm that the DT loading has dropped below 90 %, the receiving feeder remains below 80 %, and voltage at the far end stays within 0.95–1.05 pu.
