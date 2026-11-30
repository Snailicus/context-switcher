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
