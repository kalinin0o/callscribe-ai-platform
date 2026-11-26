# CallScribe frontend redesign

Frontend-only redesign on React / TypeScript / Mantine. No new dependencies,
backend changes, API contract changes, model calls or infrastructure services.

## Structure

- `frontend/src/components/PlatformShell.tsx`: full-width AppShell, mobile sidebar,
  workspace selector, user/logout and light/dark theme.
- `frontend/src/components/navigation.ts`: section routes and browser history.
- `frontend/src/components/ui.tsx`: shared headings, icons, metrics and states.
- `frontend/src/styles.css`: responsive design tokens and component layouts.
- `frontend/src/features/overview/Overview.tsx`: actual totals from existing APIs;
  workspace count is account-wide, other metrics are scoped to selected workspace.
- Existing auth/workspace/files/analyses/knowledge components are restyled and reused.

## Routes

- `/app`: overview (first available workspace when none explicitly selected).
- `/app/workspaces`: workspace CRUD.
- `/workspaces/{id}`: existing analytics route, preserved.
- `/workspaces/{id}/overview`, `/analytics`, `/knowledge`, `/agent`: product sections.

Analytics uses a two-column upload/configuration workbench, paginated history table,
report metrics/donut and result table. Search/category filters operate on the current
server page only and are labelled accordingly; summary covers the entire report.
The source Drawer shows original dialogue, classification, explanation and metadata.
Partial reports, explicit uncertain-call consent, Idempotency-Key and deleted sources
remain supported. Launch draft stays mounted when opening a report.

Knowledge has cards, create/delete dialogs, document table and separate tabs for
semantic search, RAG chat and agent. The last 10 replies are kept only in page state;
refreshing, switching sections/bases or unmounting clears them. Requests remain
independent: no persistent memory or chat history is sent to the model. Only action
labels returned by the agent are displayed; no internal prompts/chain of thought.
Tool transport is not shown because the current API does not return it.

Theme preference uses Mantine's non-secret browser setting; auth/CSRF remain in the
existing session/cookie mechanism. No secrets or passwords enter localStorage.

## Apply (PowerShell, repository root)

```powershell
docker compose up -d --build --no-deps --wait frontend
```

Only frontend requires rebuilding. Refresh the browser after deployment.

## Checks (from frontend/)

```powershell
pnpm typecheck
pnpm build
node --test tests/*.test.mjs
pnpm exec playwright test
```

Docker frontend build also runs the production frontend build.
`e2e/mock-analysis.spec.mjs` uses actual Docker backend, MongoDB and separate worker
with strictly synthetic Mock input and scoped cleanup. `e2e/redesign.spec.mjs` mocks
all API calls for responsive layouts, filtering, source Drawer, dark theme,
Knowledge/RAG/agent and partial-report consent/error handling. It never calls models.
Screenshots are local ignored artifacts under frontend/test-results/.

Validated viewports: 1920×1080, 1366×768, 768×1024, 390×844.
Tables scroll horizontally on narrow screens. No persistent report/category URL state
or new server filtering was added. Existing backend tests are not rerun because no
backend code or API was changed.
