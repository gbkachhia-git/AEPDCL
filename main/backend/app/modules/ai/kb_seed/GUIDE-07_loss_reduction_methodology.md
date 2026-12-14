---
key: GUIDE-07
title: Distribution Loss Reduction Methodology
category: energy_audit
---
# Distribution Loss Reduction Methodology

> SYNTHETIC TRAINING MATERIAL — written for the demonstration platform. It is not an actual DISCOM standard.

## 1. Definitions
Energy loss = energy input to a network element minus energy billed or delivered by it. Technical loss arises from conductor resistance (I²R), transformer copper and iron losses and reactive current. Commercial loss arises from theft, metering errors, unmetered supply and billing or collection gaps. AT&C loss combines technical and commercial loss with collection inefficiency.

## 2. Energy balance
For each feeder compare the energy measured at the feeder head with the sum of energy measured at the downstream distribution transformers. The difference is the line (technical) loss on the 11 kV network. For each distribution transformer compare the energy at the transformer with the sum of consumer meter readings. The difference is the LT network loss plus any commercial loss. Compare all values over the same period and the same time basis.

## 3. Typical indicators and thresholds
A feeder loss above 10 % deserves attention and above 15 % is critical (configurable: `threshold.loss.feeder_warn_pct`, `feeder_critical_pct`). A distribution transformer loss above 8 % combined with a stable technical profile points to commercial loss. Loss that jumps suddenly points to a metering fault or theft event.

## 4. Technical loss reduction
Raise the voltage level, balance phase loads, improve power factor with capacitors, reconductor overloaded sections, shorten long LT lines by adding a transformer closer to load, and keep transformers loaded between 40 and 70 % where possible.

## 5. Commercial loss reduction
Replace faulty meters, prioritise smart-meter installation on high-loss DTs, perform inspections where the energy balance fails repeatedly, and match billing data with meter data.

## 6. Prioritisation
Rank feeders and DTs by loss energy (kWh) rather than percentage alone, because a high percentage on a small asset has little financial effect. Show hotspots on the map and report them by region, zone, circle and division.
