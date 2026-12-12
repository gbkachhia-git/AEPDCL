"""AI Copilot (M9): conversational utility assistant — deterministic intent router + whitelisted tools (+ optional LLM tool-calling).

The Copilot can read data, run analyses and *start* agent investigations. It can never execute an operational action:
approvals go through the Agents API by a human holding `ai:approve`. See docs/status/COPILOT.md.
"""
