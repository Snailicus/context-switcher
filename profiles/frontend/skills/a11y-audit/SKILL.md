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
