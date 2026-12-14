# Model Selection And Execution Budgets

AEP-083 joins candidate selection to AEP-062 admission. The cognitive Task
handlers use `resolve_agent_with_budget`: resolve policy and immutable
constraints, examine candidates in authored order against one ledger snapshot,
then commit the decision, winning reservation, ResolvedAgent, and TaskExecution
recovery link in one transaction. No provider call or ModelInvocation exists
when admission fails. Rejected candidates reserve and consume nothing.
Handler output-schema and Tool contracts are validated inside admission before
the reservation is committed. A contract failure rolls back the decision and
allowance together.

The in-memory store uses its writer lock with rollback. The durable JSON store
uses the existing cross-process writer fence and commits one checkpoint.
Unsupported stores fail closed. Admission never adds a Model consumption scope:
WorkflowExecution, Task identity across attempts, Agent, and execution override
limits keep their existing intersection and accounting rules.

Platform-owned hybrid query embeddings share these Workflow/Task/Agent ledgers.
`TaskBudgetManager.prepare(track_unbounded=True, initialize=False)` records
embedding usage even without configured ceilings and avoids pinning embedding
pricing as the later cognitive invocation's `executionBudget` configuration.
The query record retains its resolved budget scopes and Model configuration;
see [hybrid context retrieval](hybrid-context-retrieval.md).
An explicit `configured_output_token_limit=0` admits input-only work, reserving
and pricing zero output tokens even if an output ceiling is already fully used
or reserved. `None` continues to request the cognitive output allowance.

## Allowances And Failure Reasons

A candidate needs a positive safe output allowance and at least one provider
attempt. The configured maximum need not fit: output and same-model retry
attempts are bounded by remaining input, output, invocation, and cost limits.
Model output limits also apply. Monetary admission requires pinned USD prices
with source and effective timestamp; absent pricing is never treated as zero.
Nonmonetary budgets can admit an unpriced Model and retain known actual cost.
Partial pricing without a source or effective timestamp normalizes to
unavailable pricing during both initial admission and recovery.

| Selection result | Behavior |
| --- | --- |
| `DECLARED_ORDER` | First eligible candidate fits |
| `BUDGET_CONSTRAINED` | Explicit `LOWER_PRIORITY_ONLY` permits a later eligible candidate |
| `BUDGET_INSUFFICIENT` | `DENY` blocks on the first otherwise eligible candidate |
| `BUDGET_INSUFFICIENT_FOR_ALL_CANDIDATES` | Eligible candidates exist but none fits under `LOWER_PRIORITY_ONLY` |
| `MODEL_SELECTION_NO_ELIGIBLE_CANDIDATE` | Every candidate fails immutable constraints |

Budget rejection details retain the underlying reason (including
`BUDGET_COST_UNAVAILABLE`), dimension, scope, rule Resource, consumed/reserved
amounts, remaining allowance, and minimum requirement. The decision's
`budgetSnapshot` records the ledger examined and configured/effective allowance.
TaskExecution `modelAdmission` links that decision, ResolvedAgent, and reservation;
AgentInvocation and ModelInvocation retain `modelSelectionDecisionId`.
The [budget-constrained decision fixture](../../fixtures/runtime/valid/modelselectiondecision-budget-constrained.json)
shows a rejected higher-priority candidate, its minimum requirement, and the
selected candidate's allowance. Unknown minimum cost is null.

Actual usage reconciles the allowance through AEP-062, including retry
`attemptCount`, unknown dispatched attempts, and overruns. Consuming exactly a
hard limit succeeds; the next invocation is blocked. An overrun is charged and
retained as evidence. Unknown monetary spend continues blocking further work.
Provider errors never advance to a different Model.

## Bounded Issue-To-PR Example

The repository workflow `issue-to-pr:1.41.0` permits at most eight provider
attempts, 400,000 aggregate input tokens, 256,000 aggregate output tokens, and
USD 5. Each cognitive Task narrows this to two attempts, 120,000 input tokens,
64,000 output tokens, and USD 2. `inputContextTokenBudget` independently bounds
ContextPackage construction.

| Agent | Candidate priority | Budget fallback | Authored priority |
| --- | --- | --- | --- |
| Issue Analyzer | efficient, coding | `DENY` | Structured analysis with a smaller context floor |
| Planner | coding, efficient | `DENY` | Prefer coding quality and a larger context floor |
| Code Generator | coding, efficient | `LOWER_PRIORITY_ONLY` | Prefer coding quality, largest context floor, explicit budget downgrade |
| PR Writer | efficient, coding | `LOWER_PRIORITY_ONLY` | Prefer lower cost with a USD 0.20 invocation ceiling |

`router-efficient:1.0.0` pins `openai/gpt-4.1-mini-2025-04-14`;
`router-coding:1.0.0` pins `openai/gpt-4.1-2025-04-14`. Both use OpenRouter's
`openai` endpoint with hidden fallback disabled. Authored order expresses quality
preferences; it is not a measured quality ranking or a dynamic price sort.
The unused legacy `default-reasoning` Resource remains available for static
configurations.

Pinned prices are USD 0.40/1.60 and USD 2/8 per million input/output tokens,
respectively, with a 1,047,576-token context and 32,768-token endpoint output
capacity. These were reviewed against the
[efficient endpoint metadata](https://openrouter.ai/api/v1/models/openai/gpt-4.1-mini-2025-04-14/endpoints)
and [coding endpoint metadata](https://openrouter.ai/api/v1/models/openai/gpt-4.1-2025-04-14/endpoints)
on 2026-11-29. Runtime never fetches prices. Updating rates or capabilities
requires a new Model version and updated policy references.

Use the single self-hosting `compose.yaml` and set `AEP_OPENROUTER_API_KEY_FILE`; see
[OpenRouter operations](../operations/openrouter-model-provider.md).

## Evaluation, Resume, And Replay

A bounded evaluation run can reuse the same workflow and narrow execution
overrides, for example `maxModelInvocations: 4`, `maxInputTokens: 100000`,
`maxOutputTokens: 64000`, and `maxCostUsd: 1`. Apply these to each new evaluated
WorkflowExecution's `budgetOverrides`; they never widen the Resource limits or
pool spend across EvaluationSuite cases. Each case has its own ledger, per-Agent
policies, and admission evidence. Publication remains disabled by the evaluation
runner. A USD 1 ceiling may bound output or reject work; it does not authorize
Planner downgrade because that policy uses `DENY`.

Resume reuses the durable admission and allowance without reserving again.
Before an unclaimed provider dispatch, numeric limits, sticky scope blocks, and
elapsed limits are checked again under the writer fence. Numeric checks compare
actual consumption plus other reservations against the full recorded allowance,
counting that allowance exactly once. Exact-limit grants remain valid; another
invocation's overrun can invalidate an unclaimed grant. A rejection releases that Task's
unused allowance once, preserves other invocations' unknown spend, and records an
immutable TaskExecution `modelAdmissionRejection`; recovery cannot revive it.
The store reads pair claims without creating them, so already-claimed work keeps
its reservation and recovery behavior after numeric, elapsed, or sticky blocks arise.
Pinned inputs are checked again. Pair claims prevent duplicate or uncertain
provider dispatch. New Task attempts share the existing Task-identity ledger.
Replay reuses the source Model choice and records `sourceDecisionId`, but
admits the new dispatch into a new ledger. Source consumption and reservations
are never copied. Explicit Agent/Model/policy overrides create new selection
evidence while retaining source provenance.

See [model selection inspection](../operations/model-selection-inspection.md)
for read-only `show`/`explain` views, redaction, and stable JSON fields.
