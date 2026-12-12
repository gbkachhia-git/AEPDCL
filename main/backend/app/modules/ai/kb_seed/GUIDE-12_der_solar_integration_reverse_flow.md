---
key: GUIDE-12
title: DER and Rooftop Solar Integration, Reverse Power Flow
category: planning
---
# DER and Rooftop Solar Integration, Reverse Power Flow

> SYNTHETIC TRAINING MATERIAL — written for the demonstration platform. It is not an actual DISCOM standard.

## 1. Why DER changes operation
Distributed energy resources such as rooftop solar (SRT), wind and battery storage inject power at the distribution level. During sunny hours local generation can exceed local demand, so power flows upstream through the distribution transformer and feeder. This reverse flow raises voltage, can overload equipment designed for one-way flow and affects protection.

## 2. Generation profile
Solar output follows irradiance: zero at night, rising after sunrise, peaking around noon and falling by evening. Output also depends on module temperature (about −0.4 % per °C above 25 °C), cloud cover and inverter availability. The evening demand peak occurs after solar output has fallen, which is where battery storage is useful.

## 3. Hosting capacity
Hosting capacity is the DER capacity a feeder can accept before a limit is breached: usually voltage above 1.05 pu, thermal overload or reverse flow through the transformer above its rating. It can be estimated with repeated load-flow runs while increasing DER size at candidate locations.

## 4. High upstream DER power flow alert
The alert is raised when DER power exceeds local demand and net import becomes negative beyond a threshold. It reports the DER asset, the power flow, an estimated financial impact and control options such as curtailment, volt-var control or battery charging.

## 5. Mitigation
Raise or lower the OLTC set-point, enable inverter volt-var or volt-watt functions, place storage close to generation, curtail temporarily within agreed limits, or reinforce the network. Any control action requires operator approval.

## 6. Data labels
Generation values from SCADA or inverters are measured; forecasts of generation are labelled forecast and use irradiance and weather inputs.
