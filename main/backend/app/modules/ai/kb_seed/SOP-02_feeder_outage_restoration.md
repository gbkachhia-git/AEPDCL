---
key: SOP-02
title: Feeder Outage Detection and Restoration Procedure
category: operating_procedure
---
# Feeder Outage Detection and Restoration Procedure

> SYNTHETIC TRAINING MATERIAL — written for the demonstration platform. It is not an actual DISCOM standard operating procedure.

## 1. Detection
A feeder outage is declared when the feeder head circuit breaker is open or tripped, or when feeder voltage and current are both near zero while neighbouring feeders are healthy, and downstream distribution transformers report loss of supply (`supply_ok = false`) or last-gasp messages from smart meters. The platform raises a Critical feeder-outage alert and creates an outage record.

## 2. Impact assessment
Use the connectivity model to list every downstream asset: distribution transformers, smart meters and consumers. Report the number of consumers affected and the outage start time. Distinguish a feeder fault (protection trip) from a planned shutdown.

## 3. Fault isolation
1. Identify the likely faulted section from relay indications, fault current records and the last-known sectionalising switch states.
2. Open the sectionalising switch on the downstream side of the suspected faulted section and the upstream isolator. Isolators are operated only with the breaker open (no-load operation).
3. Do not re-close the head breaker onto a faulted section. After isolation, a test charge may be given only by an authorised operator.

## 4. Restoration options (in order of preference)
1. Re-energise the healthy upstream section by closing the head breaker once the fault is isolated.
2. Supply the healthy downstream section through an alternate path: close a normally-open tie switch to an adjacent feeder that has spare capacity (loading after transfer must stay below 90 % and voltage above 0.95 pu).
3. Use a battery storage unit or distributed solar plant on the isolated section only if island operation is permitted.
Operate in radial configuration: never close a tie between two energised sources without first opening the other end (no loop closure).

## 5. Approval
Restoration switching is a safety-critical action. It requires explicit approval from an authorised control-room operator and a recorded permit where field work is involved (SOP-05). The platform's recommendation engine only proposes steps and estimates their effect.

## 6. After restoration
Confirm voltage and loading on the receiving feeder, close the outage record with the restoration time, compute the interruption duration, and note the cause. Outage statistics feed the reliability indices (SAIFI, SAIDI, CAIDI in REF-10).
