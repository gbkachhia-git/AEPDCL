---
key: SOP-03
title: Voltage Regulation and Capacitor Bank Switching
category: operating_procedure
---
# Voltage Regulation and Capacitor Bank Switching

> SYNTHETIC TRAINING MATERIAL — written for the demonstration platform. It is not an actual DISCOM standard operating procedure.

## 1. Statutory and platform limits
Normal voltage band is 0.95–1.05 per unit. Warning band is 0.90–0.95 and 1.05–1.10 pu. Outside 0.90–1.10 pu is critical. The limits are configurable (`threshold.voltage.*`). At 11 kV nominal, 0.95 pu is about 10.45 kV; at 433 V it is about 411 V.

## 2. Why voltage drops
Voltage drop along a feeder is approximately ΔV = (R·P + X·Q) / V. Long, heavily loaded feeders with low power factor show the largest drop at the far end. High solar generation at the end of a feeder can push voltage above 1.05 pu.

## 3. Options for low voltage (in order)
1. Raise the on-load tap changer (OLTC) of the supplying power transformer by one step (about 1.25 % per step), observing the dead-band and the upper limit for customers close to the substation.
2. Switch in a shunt capacitor bank near the load centre. A capacitor injects reactive power, reduces current and raises voltage. Typical bank sizes are 300, 600 or 1200 kVAr.
3. Transfer load to a feeder with a shorter electrical distance or a stronger source.
4. Plan a conductor upgrade or a new feeder if low voltage persists.

## 4. Options for high voltage
Lower the OLTC tap by one step, disconnect capacitor banks during light load (night), or request solar inverters to absorb reactive power (volt-var mode).

## 5. Capacitor switching rules
Never switch a capacitor bank back on within five minutes of switching it off (discharge time). Do not switch capacitors when the power factor is already near unity at light load, to avoid overvoltage and resonance. Check that switching will not push the power factor leading.

## 6. Expected improvement and verification
Estimate the voltage rise with a load-flow study before approval. After the action confirm that every bus on the feeder lies between 0.95 and 1.05 pu and that losses did not increase. All tap and capacitor operations need operator approval (SOP-05).
