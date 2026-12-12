---
key: SOP-04
title: Distribution Protection Basics
category: operating_procedure
---
# Distribution Protection Basics

> SYNTHETIC TRAINING MATERIAL — written for the demonstration platform. It is not an actual DISCOM standard operating procedure.

## 1. Purpose
Protection isolates faults quickly so that equipment is not damaged and the smallest possible section of the network loses supply. The principle is selectivity: the protective device nearest to the fault operates first.

## 2. Devices on an 11 kV feeder
- **Circuit breaker (CB):** interrupts load and fault current; controlled by a relay.
- **Overcurrent relay (50/51):** instantaneous and time-delayed elements for phase faults.
- **Earth-fault relay (50N/51N):** detects ground faults, important on feeders with low earth-fault current.
- **Auto-recloser:** tries re-closing after a transient fault; most overhead faults are temporary.
- **Sectionaliser and load-break switch:** isolate a faulted section after the recloser has operated.
- **Isolator:** visible isolation for maintenance; operated only with no load current.
- **Fuse (drop-out, HRC):** protects distribution transformers and spurs.

## 3. Coordination
Settings are graded so that downstream devices (fuse, recloser) operate before upstream ones (feeder breaker, then power-transformer breaker). A typical grading margin between time-overcurrent devices is 0.3–0.4 s. After any change of network configuration, such as closing a tie switch, protection settings must be rechecked because fault level and load direction change.

## 4. Transformer protection
Distribution transformers use HT fuses and, on larger units, Buchholz and temperature trips. Power transformers use differential protection, Buchholz, oil and winding temperature trips and a pressure-relief device.

## 5. What the platform shows
The platform displays breaker and isolator states on the SLD and GIS, flags trips as events, and lists the downstream assets that lose supply. It does not change protection settings and cannot operate protective devices autonomously.
