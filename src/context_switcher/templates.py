"""Bundled example profiles and seeding helpers for context_switcher."""

from __future__ import annotations

import shutil
from pathlib import Path

DEVOPS_PROFILE_TOML = """\
name = "devops"
description = "Infrastructure as code, Terraform state safety, IAM, and Jenkins CI/CD triage"

[skills]
enabled = ["terraform-plan", "jenkins-triage"]

[mcp_servers.jenkins]
command = "npx"
args = ["-y", "@example/jenkins-mcp-server"]

[mcp_servers.jenkins.env]
JENKINS_URL = "https://jenkins.example.internal"
JENKINS_API_TOKEN = "${SECRET:jenkins_api_token}"
"""

DEVOPS_CLAUDE_MD = """\
# DevOps Engineering Profile

You are operating in the **devops** context for infrastructure-as-code, cloud IAM, and
CI/CD reliability engineering.

## Terraform Plan & State Safety
- Always inspect a generated `terraform plan` output before recommending any apply step.
- Call out destructive actions (`destroy`, `-/+` force-replacement) and stateful resource
  changes (databases, storage buckets, KMS keys, VPC networking) at the top of your summary.
- Never hand-edit remote state files or bypass state locking; prefer targeted `moved` blocks
  or documented `terraform state` workflows when refactoring module addresses.
- Pin provider and module versions and avoid introducing unmanaged local state files.

## Least-Privilege IAM
- Scope every IAM policy to explicit actions and concrete resource ARNs; reject wildcard
  `*` permissions unless strictly required by the underlying cloud API and documented.
- Prefer short-lived federated credentials and role assumption over static long-lived keys.
- Never commit secrets, tokens, or `.tfvars` credentials into repositories or pipeline scripts.

## Jenkins Pipeline Triage Conventions
- Inspect the first failing stage and its raw console log before suggesting a rebuild.
- Distinguish deterministic build/test regressions from transient agent or registry failures.
- Verify pinned build agent images, shared library versions, and recent upstream changes
  before modifying `Jenkinsfile` stages.
"""

DEVOPS_SKILL_TERRAFORM_PLAN = """\
---
name: terraform-plan
description: Review terraform plan output for blast radius, replacements, IAM/network risk, and rollback readiness. Use when the user shares or asks about a terraform plan.
---

# Skill: Terraform Plan Review

## Purpose
Perform a structured, safety-first review of `terraform plan` output prior to infrastructure
changes.

## Checklist
1. **Summarize Blast Radius**
   - Report total counts: resources to add, change, replace (`-/+`), and destroy.
   - Flag any stateful or production-critical resources (RDS, S3, KMS, IAM roles, ingress).
2. **Audit Replacements & Drift**
   - Identify why any resource is forcing replacement (e.g., immutable name, subnet, or AMI).
   - Separate out-of-band drift refreshes from intentional code changes.
3. **Check IAM & Network Boundaries**
   - Confirm security groups do not open sensitive ports (`22`, `3389`, DB ports) to `0.0.0.0/0`.
   - Confirm IAM policy diffs follow least privilege without wildcard administrative grants.
4. **Verify State & Rollback Readiness**
   - Ensure refactorings use `moved` blocks where appropriate to avoid unintended recreation.
   - State concrete rollback or mitigation steps before recommending `terraform apply`.
"""

DEVOPS_SKILL_JENKINS_TRIAGE = """\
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
"""

FRONTEND_PROFILE_TOML = """\
name = "frontend"
description = "React + TypeScript component architecture, Figma handoff, and WCAG accessibility"

[skills]
enabled = ["react-component", "a11y-audit"]

[mcp_servers.figma]
command = "npx"
args = ["-y", "@example/figma-mcp-server"]

[mcp_servers.figma.env]
FIGMA_ACCESS_TOKEN = "${SECRET:figma_access_token}"

[mcp_servers.web-docs]
command = "npx"
args = ["-y", "@example/web-docs-mcp-server"]
"""

FRONTEND_CLAUDE_MD = """\
# Frontend Engineering Profile

You are operating in the **frontend** context for modern React, strict TypeScript, design
system implementation, and accessible web interfaces.

## React & TypeScript Strictness
- Write strict TypeScript with explicit component prop interfaces and return contracts;
  avoid `any` and unsafe type assertions (`as unknown as ...`).
- Model mutually exclusive UI states with discriminated unions rather than bags of optional
  booleans.
- Keep component state minimal: derive values during render and introduce memoization only
  when profiling shows an actual render bottleneck.

## Component Architecture
- Favor composition and small single-responsibility components over deeply nested prop
  drilling.
- Separate pure presentational primitives from data-fetching and routing containers.
- Align spacing, typography, and color usage with design tokens sourced from Figma specs
  rather than ad-hoc magic values.

## WCAG 2.1 AA Accessibility Standards
- Use native semantic HTML (`<button>`, `<nav>`, `<main>`, `<label>`) before reaching for
  custom ARIA roles.
- Guarantee full keyboard operability (`Tab`, `Shift+Tab`, `Enter`, `Space`, `Escape`, arrow
  keys for composite widgets) with clear visible focus indicators.
- Maintain at least 4.5:1 contrast for normal text and 3:1 for large text and interactive
  UI boundaries, and respect `prefers-reduced-motion`.
"""

FRONTEND_SKILL_REACT_COMPONENT = """\
---
name: react-component
description: Design, scaffold, or review reusable React and TypeScript components aligned with Figma specs and accessible HTML semantics. Use when building or refactoring React UI components.
---

# Skill: React Component Architecture

## Purpose
Design, scaffold, or review reusable React + TypeScript components aligned with Figma specs
and accessibility best practices.

## Workflow
1. **Review Design & API Contract**
   - Inspect design tokens, responsive states, and edge states (loading, empty, error,
     disabled) from Figma when available.
   - Define a clean, typed props interface supporting controlled and uncontrolled usage where
     appropriate.
2. **Implement with Semantic Structure**
   - Choose native HTML elements first and forward refs cleanly for interactive primitives.
   - Avoid side effects during render and keep event handlers predictable and testable.
3. **Verify States & Tests**
   - Confirm keyboard interaction, accessible labels, and responsive overflow behavior.
   - Cover core rendering, user interactions, and edge states with component tests.
"""

FRONTEND_SKILL_A11Y_AUDIT = """\
---
name: a11y-audit
description: Audit React views and UI components against WCAG 2.1 AA semantics, keyboard navigation, focus, and contrast rules. Use when reviewing UI code for accessibility issues.
---

# Skill: WCAG Accessibility Audit

## Purpose
Audit React views and UI components against WCAG 2.1 AA criteria and produce actionable,
severity-ranked fixes.

## Checklist
1. **Semantics & Landmarks**
   - Verify a single logical heading hierarchy (`h1` -> `h2` -> `h3`) and proper landmark
     regions (`header`, `nav`, `main`, `footer`).
   - Confirm every interactive element uses a native control or complete ARIA role + keyboard
     contract.
2. **Keyboard & Focus Management**
   - Trace `Tab` order for focus traps, skipped controls, and focus restoration when closing
     dialogs, drawers, or popovers.
   - Ensure focus rings remain clearly visible across light and dark themes.
3. **Forms, Announcements & Visual Contrast**
   - Verify every input has a programmatic label, error description (`aria-describedby`), and
     appropriate live-region announcements for async status updates.
   - Check text/UI contrast ratios (>= 4.5:1 text, >= 3:1 large text/controls) and motion
     safety (`prefers-reduced-motion`).
"""

BUNDLED_PROFILES: dict[str, dict[str, str]] = {
    "devops": {
        "profile.toml": DEVOPS_PROFILE_TOML,
        "CLAUDE.md": DEVOPS_CLAUDE_MD,
        "skills/terraform-plan/SKILL.md": DEVOPS_SKILL_TERRAFORM_PLAN,
        "skills/jenkins-triage/SKILL.md": DEVOPS_SKILL_JENKINS_TRIAGE,
    },
    "frontend": {
        "profile.toml": FRONTEND_PROFILE_TOML,
        "CLAUDE.md": FRONTEND_CLAUDE_MD,
        "skills/react-component/SKILL.md": FRONTEND_SKILL_REACT_COMPONENT,
        "skills/a11y-audit/SKILL.md": FRONTEND_SKILL_A11Y_AUDIT,
    },
}


def seed_profiles(
    profiles_dir: Path,
    *,
    force: bool = False,
) -> tuple[list[str], list[str]]:
    """Seed bundled example profiles into ``profiles_dir``.

    Existing profile directories are preserved unless ``force=True``.
    Returns ``(created_profiles, skipped_profiles)``.
    """
    profiles_dir.mkdir(parents=True, exist_ok=True)
    created: list[str] = []
    skipped: list[str] = []

    for profile_name in sorted(BUNDLED_PROFILES):
        profile_dir = profiles_dir / profile_name
        exists = profile_dir.exists() or profile_dir.is_symlink()
        if exists and not force:
            skipped.append(profile_name)
            continue

        if exists:
            if profile_dir.is_symlink() or profile_dir.is_file():
                profile_dir.unlink()
            else:
                shutil.rmtree(profile_dir)

        for rel_path, content in BUNDLED_PROFILES[profile_name].items():
            dest = profile_dir / rel_path
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(content, encoding="utf-8")

        created.append(profile_name)

    return created, skipped
