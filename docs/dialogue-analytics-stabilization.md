# Dialogue Analytics — P1 stabilization

## Admission and idempotency

`POST /workspaces/{workspace_id}/analyses` accepts optional `Idempotency-Key`
(1–128 ASCII letters/digits or `._:-`). A unique partial MongoDB index on
(owner_id, idempotency_key) arbitrates concurrent requests. The fingerprint includes
workspace, file, normalized question, provider and model. Same request returns the
existing analysis and its actual status, even after completion; changed request is
409. A new key explicitly permits a new run. Keys have no automatic expiration.
Legacy clients without a key still work but cannot safely replay an uncertain POST.
Frontend keeps its key in memory after failed requests and rotates it after success
or changed parameters; reloading the page loses this protection.

Active admissions use a unique partial (owner_id, active_slot) index for queued/running
jobs, including owner-scoped migration of legacy active tasks. A bounded slot search
returns 429 if the user limit is reached. No Redis, transactions or replica set is
required. File reservations continue to arbitrate with file deletion. An acknowledged-as-unknown
Excel publish is confirmed by reading its ready metadata; a successful publish is not purged.

## Preflight

Before queueing, validate provider/model/key using the existing registry (no cloud
inference). Iterate imported dialogues/messages in original order and check actual
count, total serialized UTF-8 request bytes (including the question) and largest dialogue. Known cloud context windows and
OLLAMA_NUM_CTX use a conservative UTF-8 byte upper bound including instructions,
question, JSON schema and output reserve. This is NOT exact tokenization or a cost
estimate, and can reject text that a tokenizer could fit. No silent truncation.
Stored preflight metadata contains counts and sizes, never dialogue text.

Settings (also forwarded to backend/worker by Compose):

| Variable | Default |
| --- | --- |
| ANALYSIS_MAX_ACTIVE_PER_USER | 3 |
| ANALYSIS_MAX_DIALOGUES | 10000 |
| ANALYSIS_MAX_INPUT_BYTES | 20000000 |
| ANALYSIS_MAX_DIALOGUE_BYTES | 500000 |
| ANALYSIS_RECOVERY_GRACE_SECONDS | 3600 |

## Partial results and explicit continuation

`GET .../analyses/{id}/results` supports running/failed jobs with saved rows and a
summary calculated from confirmed results. Queued jobs return 409 until processing.
Old successful local-test reports remain readable without invented classifications.

`POST .../analyses/{id}/resume` accepts `{"confirm_uncertain_calls": false}`.
It checks owner, failed status, completed reservation cleanup, source, selection and
preflight. A conditional failed → queued update and the active-slot index arbitrate
concurrent continuation, including a resume generation check against delayed stale requests. The analysis_id stays the same; progress restarts at zero
and advances from already confirmed results. A deleted source returns 404.

Before inference the worker persists an uncertain-call marker. It clears this marker
only after saving the response. Failed tasks with such a marker require explicit
`confirm_uncertain_calls=true`; UI shows a warning about potential repeated payment.
Untracked old non-Mock failures also require confirmation. There are NO automatic
inference retries, automatic requeues or exactly-once claims for external APIs.

The small structured response is first committed as `pending_result` on the job using
lease/deadline/claim-token fencing. An idempotent outbox projection then inserts the
unique analysis/dialogue result. Reconciliation or explicit resume projects pending
responses before inference, covering lost Mongo acknowledgements. Confirmed rows
are insert-only and skipped by the existing pipeline; uncertain unsaved API calls
may still have been billed and require human consent to repeat.

## Recovery

Existing worker expires abandoned running tasks to failed and releases reservations.
Terminal cleanup has a short exclusive Mongo lease, retained on database failures.
At queue polling, at most every 30 seconds, the same worker reconciles up to 100 records per scan (rotating
file/workspace scan timestamps): pending responses, stale importing files, missing
analysis reservations and missing file reservations. Fresh reserve-before-insert
windows have a grace period; repeated recovery is safe and never invokes models.

Import lifetime is bounded to half the recovery grace. Imports older than the full
grace are atomically fenced into failed_import; ready files are excluded. Their
children, original and workspace reservation are cleaned. Tombstones remain hidden
from normal file APIs to clean delayed writes again. Legacy missing reservations
are observed for a full grace period before release. This is eventual reconciliation,
not a multi-collection transaction; operators should monitor persistent tombstones.
Worker now mounts the existing Excel storage volume so recovery can remove originals.
It does not mount or delete unrelated directories or Docker volumes.

## Provenance and interface

New rows preserve external_id, prompt_version and actual provider/model. Old rows
with missing fields remain valid. History opens partial reports and offers explicit
continuation. Reports display stop reason/progress and can open the original dialogue
using existing scoped, paginated file APIs. Deleted sources display a clear warning;
saved results remain readable. No Knowledge/RAG/LangGraph/MCP/Evals changes.

## Apply and verify (PowerShell, repository root)

Wait for active analytics and document indexing to finish before restarting worker.
Recreate frontend with backend: the existing Nginx resolves its upstream at startup.

```powershell
docker compose config --quiet
docker compose up -d --build --force-recreate --no-deps --wait backend worker frontend
$env:CALLSCRIBE_RUN_INTEGRATION="1"
backend/.venv/Scripts/python.exe -m pytest backend/tests/test_analysis_stabilization.py backend/tests/test_analyses_integration.py backend/tests/test_mock_llm.py backend/tests/test_worker.py -q --tb=line
cd frontend
pnpm install --frozen-lockfile
pnpm typecheck
node --test tests/analysis-results.test.mjs tests/llm-selection.test.mjs
pnpm test:e2e:mock
```

The browser E2E uses only synthetic documents and Mock, verifies a real separate
Docker worker, persisted Mongo results, replayed idempotency key, source navigation,
deleted-source handling and reopening the report. See dialogue-analytics-smoke.md
for browser prerequisites and strictly scoped cleanup. No paid API calls are needed.
