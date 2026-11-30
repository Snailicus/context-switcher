---
name: jenkins-triage
description: Diagnose failing Jenkins pipeline runs from console logs and classify code, environment, or credential root causes. Use when the user asks to investigate a failed Jenkins build or CI stage.
---

# Skill: Jenkins Pipeline Triage

## Purpose
Rapidly diagnose failing Jenkins pipeline runs using the configured Jenkins MCP server and
classify root causes cleanly.

## Workflow
1. **Gather Failure Context**
   - Retrieve the failing job name, build number, Git commit SHA, and failing stage name.
   - Fetch the console output around the first non-zero exit code (avoid stopping at cascade
     errors printed during `post` cleanup blocks).
2. **Classify the Failure**
   - **Code / Test Regression:** Deterministic compiler, lint, or unit-test failure tied to the
     change set.
   - **Environment / Agent Issue:** OOM kill, disk exhaustion, container pull timeout, or
     transient network outage.
   - **Credentials / Policy Issue:** Expired token, missing secret binding, or permission denied.
3. **Recommend Next Action**
   - Provide the exact failing command and root error line.
   - Recommend a targeted fix for deterministic failures; only suggest a clean rebuild for
     verified transient infrastructure faults.
