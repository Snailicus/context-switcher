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
