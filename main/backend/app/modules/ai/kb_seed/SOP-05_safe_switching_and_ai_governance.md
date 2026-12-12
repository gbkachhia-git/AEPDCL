---
key: SOP-05
title: Safe Switching Rules and AI Governance
category: policy
---
# Safe Switching Rules and AI Governance

> SYNTHETIC TRAINING MATERIAL — written for the demonstration platform. It is not an actual DISCOM standard operating procedure.

## 1. Principle
Switching, isolation, protection changes and any other safety-critical action must be performed or explicitly approved by an authorised human. AI agents and the Copilot may analyse, recommend and estimate impact. They must never operate equipment autonomously.

## 2. Human-in-the-loop approval
Every recommendation that implies an operation is stored as a proposal. An operator with the approve permission reviews the evidence (measurements, load-flow results, confidence) and approves or rejects it. Only after approval can the operation be sent to the control system. For this demonstration, approved operations are executed against the simulator only.

## 3. Switching safety rules
1. Confirm the target device, its present state and the network configuration before any operation.
2. Operate isolators only when the associated breaker is open (no load current).
3. Do not close a breaker or switch onto a section that is known to be faulted.
4. Keep the network radial: never close a tie switch between two energised sources unless one end is opened first.
5. Check the capacity of the alternate source before transferring load; loading must stay below 90 % after transfer.
6. For field work obtain a permit-to-work and earth the isolated section; the control room confirms isolation before work starts.
7. Log every operation with who, when, why and the approval reference.

## 4. Governance of AI outputs
Each AI result is labelled as measured, calculated, forecast or AI-inferred. Responses carry their data source, timestamp and the assets they refer to. The platform keeps an audit trail of questions, tool calls, recommendations, approvals and published messages. Role-based access control limits which data an agent or user can read; generated SQL is read-only and restricted to the user's organisational scope.

## 5. When data is missing
If data is unavailable or stale, the assistant must say so rather than guess. Stale telemetry is shown with its age and a grey status.
