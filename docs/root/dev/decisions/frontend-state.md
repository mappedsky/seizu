# Frontend state decisions (`UI`)

Decisions behind how the React app holds state. Primary code: `src/index.tsx`,
`eslint.config.mjs`, `src/hooks/useAsyncResource.ts`.

<!-- decision-index:ui -->
| ID | Decision |
|----|----------|
| [UI-001](ui/ui-001.md) | The app renders under `StrictMode` |
| [UI-002](ui/ui-002.md) | `set-state-in-effect` is an error |
| [UI-003](ui/ui-003.md) | State that follows an input is derived from it, not copied into state |
| [UI-004](ui/ui-004.md) | The browser tab is named by `PageTitle`, not a head-management library |
| [UI-005](ui/ui-005.md) | The query console's run is state, and the address bar is an event |
| [UI-006](ui/ui-006.md) | A feature configures itself at the foot of its own panel |
| [UI-007](ui/ui-007.md) | The query box has no modes |
| [UI-008](ui/ui-008.md) | A graph is drawn in layers when they read, and as stars when not |
<!-- /decision-index -->

```{toctree}
:hidden:
:glob:

ui/*
```
