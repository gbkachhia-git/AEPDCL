---
key: POL-08
title: Alert Severity and Escalation Policy
category: policy
---
# Alert Severity and Escalation Policy

> SYNTHETIC TRAINING MATERIAL — written for the demonstration platform. It is not an actual DISCOM policy.

## 1. Severity levels
- **Critical:** loss of supply to many consumers, transformer failure or loading above 120 %, voltage outside 0.90–1.10 pu, feeder outage. Immediate attention.
- **High:** transformer loading 100–120 %, sustained over- or under-voltage in the warning band for more than 15 minutes, high upstream DER flow.
- **Medium:** loading 90–100 %, power factor below 0.90, phase imbalance, trend alerts, communication loss on a single asset.
- **Low:** early warnings, predictive maintenance notices and informational events.

## 2. Lifecycle
An alert is **open** when raised, **acknowledged** when an operator accepts it, **assigned** when an owner is named, **resolved** when the cause is addressed and **closed** after verification. An alert whose condition has ended is marked cleared automatically; it stays visible until a human resolves it.

## 3. Notification and escalation
Critical and High alerts are shown as pop-ups to the control room. If an alert is not acknowledged within 5 minutes a reminder is sent. If a Critical or High alert is still unacknowledged after 15 minutes it is escalated to senior management by e-mail and SMS. Delivery, acknowledgement and every action are recorded in the audit log.

## 4. De-duplication
One open alert exists per asset and category. Repeated occurrences increase the occurrence counter and do not create new alerts within the de-duplication window (default 5 minutes). Conditions use persistence and hysteresis so that an alert does not flicker around a threshold.

## 5. Service levels
Alerts must be delivered within two minutes of the issue being identified. Predictive-maintenance alerts are generated daily.

## 6. Publishing
Critical and High alerts can be published to external systems such as SCADA and OMS so that field teams act on them. The receiving system acknowledges each message and the acknowledgement is recorded.
