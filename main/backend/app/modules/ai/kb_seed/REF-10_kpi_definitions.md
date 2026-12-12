---
key: REF-10
title: KPI Definitions — Reliability, Losses and Load
category: reference
---
# KPI Definitions — Reliability, Losses and Load

> SYNTHETIC TRAINING MATERIAL — written for the demonstration platform. Formulas follow common industry practice; confirm against the regulator's order before official reporting.

## Reliability indices
- **SAIFI** (System Average Interruption Frequency Index) = total number of customer interruptions ÷ total number of customers served. Unit: interruptions per customer per period.
- **SAIDI** (System Average Interruption Duration Index) = sum of customer interruption durations ÷ total customers served. Unit: minutes per customer per period.
- **CAIDI** (Customer Average Interruption Duration Index) = SAIDI ÷ SAIFI. It is the average time to restore service for an interrupted customer.
- **MTTR** = mean time to restore, the average duration of an outage from start to restoration.
- **Customer-minutes lost** = customers affected × duration in minutes, summed over outages.

## Energy and loss KPIs
- **Energy input** = energy measured at the feeder head or substation. **Energy billed** = energy billed to consumers on the same network.
- **Distribution loss %** = (energy input − energy billed) ÷ energy input × 100.
- **Billing efficiency** = energy billed ÷ energy input. **Collection efficiency** = revenue collected ÷ amount billed.
- **AT&C loss %** = 1 − (billing efficiency × collection efficiency), expressed as a percentage.
- **Technical loss** = I²R and no-load losses (estimated); **commercial loss** = total loss − technical loss.

## Load KPIs
- **Peak demand** = highest demand (kW or MW) in the period. **Load factor** = average load ÷ peak load.
- **Loss load factor** = average loss ÷ peak loss; used to convert peak loss to energy loss.
- **Transformer utilisation** = peak loading ÷ rating. **Capacity headroom** = rating minus peak load.
- **Power factor** = kW ÷ kVA, expected above 0.90.

## Voltage quality
- **Voltage violation** = a measured voltage outside 0.95–1.05 pu (warning) or 0.90–1.10 pu (critical).
- **Voltage unbalance** = maximum deviation from the average phase voltage ÷ average voltage.
