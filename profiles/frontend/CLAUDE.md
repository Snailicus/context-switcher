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
