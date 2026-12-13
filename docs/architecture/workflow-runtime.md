# Workflow Runtime

Target evolution: [ADR-009](../adr/ADR-009-intent-grounded-execution.md) and
[intent-grounded execution](intent-grounded-execution.md) define a versioned mode
with outcome-based planning, controller-validated scope grants, candidate
verification and bounded context/correction follow-ups. AEP-085 provides evidence
contracts and AEP-086 provides an isolated opt-in two-Task analysis/planning route;
AEP-087 adds bounded relationship context without changing that DAG.
AEP-088 through AEP-094 remain Not Started. Current insert-oriented behavior
described below remains the production Resource route; historical artifacts are
not reinterpreted. Follow-ups use Resource-declared templates and finite acyclic
attempts, shared budgets and
durable claims. Agents cannot schedule arbitrary Tasks or retrieve knowledge.
Requirement PASS/FAIL/UNKNOWN results and REVIEW_REQUIRED routing have versioned
evidence contracts, not additions to the current TaskExecution status enum. The
new planning assessment records only UNKNOWN satisfaction before a candidate
exists; successful Task execution means completed analysis/planning, including
explicit review/context dispositions. It never implies acceptance or edit
authority. See [planning operations](../operations/intent-grounded-planning.md).
Automatic publication stays blocked on mandatory unknown/failed outcomes; review-only
publication needs a separately governed action and exact artifact binding.

**Project:** AI Agent Engineering Platform (AEP)

**Document:** Workflow Runtime

**Status:** Draft

Planning-evidence inspection failures occur before Agent or Model invocation.
Runtime messages use stable safe reasons such as `SIZE_LIMIT_EXCEEDED`,
`TARGET_MISSING`, `NON_REGULAR_FILE`, `BINARY_CONTENT`, and `INVALID_UTF8`;
the failed Task creates no ContextPackage, AgentInvocation, or ModelInvocation.

**Version:** 0.2

---

# 1. Overview

The Workflow Runtime is responsible for executing declarative workflows.

Its responsibilities are intentionally limited to:

* scheduling
* dependency resolution
* state management
* retries
* failure handling
* parallel execution
* observability

The runtime does **not** perform reasoning.

The runtime never interacts directly with LLMs.

Instead, it executes Tasks, resolves Agents into immutable invocation inputs, and lets model-backed Agents perform the cognitive work defined by those Tasks.

---

# 2. Runtime Architecture

```text
                 Event
                   │
         Workflow Controller
                   │
                   ▼
            Execution Plan
                   │
                   ▼
              DAG Scheduler
                   │
        ┌──────────┴──────────┐
        ▼                     ▼
   Ready Queue          Waiting Queue
        │
        ▼
    Task Executor
        │
        ▼
   Context Builder
        │
        ▼
  Context Package
        │
        ▼
        Agent
        │
        ▼
   Tool Platform
        │
        ▼
 Execution Result
        │
        ▼
Execution State Store
```

The runtime owns execution.

The Context Builder owns information retrieval.

Agents own reasoning.

---

# 3. Task DAG Resolution

Before scheduling begins, the Workflow Runtime resolves the Workflow's
explicitly versioned Task references into an immutable execution plan.
Resolution:

* verifies that every Workflow node resolves to a loaded Task Resource;
* rejects duplicate Task identities, dependencies outside the Workflow graph,
  and dependency cycles;
* preserves Workflow declaration order as the deterministic tie-breaker;
* records each Task's dependencies and dependents; and
* partitions the graph into ordered parallel-ready groups.

The resolver validates graph structure only. It does not create
TaskExecutions, execute handlers, or allow an Agent or model to choose
execution order. The scheduler consumes the resolved plan in a separate
lifecycle step.

## Scheduler Reconciliation

The MVP scheduler advances a resolved plan one parallel-ready wave per
reconciliation. It reads all persisted TaskExecution attempts for the
WorkflowExecution, then:

* selects Tasks whose declared dependencies have a successful attempt;
* creates one idempotent attempt for every ready Task before execution begins;
* invokes Task handlers through a provider-neutral executor boundary;
* retries only recoverable failures while the configured attempt limit allows;
* binds dependents to the exact successful prerequisite attempt identifiers;
  and
* records queued, started, succeeded, and failed ExecutionEvents.

Task and event identifiers are deterministic. The atomic TaskExecution status
transition from `PENDING` to `RUNNING` keeps concurrent reconcilers from
invoking the same attempt twice. The MVP never reclaims a `RUNNING` attempt from
elapsed time alone: `startedAt` is evidence, not an ownership lease, and the
executor may still be live. Genuinely abandoned attempts require explicit
external resolution until atomic owner-token leases and renewal are available.
WorkflowExecution lifecycle transitions use the same atomic status-and-event
checkpoint. Replay creation stays `PENDING` until a runner claims it, then
records `WorkflowExecutionStarted` before scheduling Tasks and one terminal
event with the final status. A replay records source-owned reused ContextPackages
as inherited inputs; inspection accepts those references only when lineage,
Task identity, and the recorded context identity all match. AgentInvocation
repeats that check before accepting a context whose source execution differs
from the active replay, preventing unverified cross-execution inputs from
reaching a Model provider.
For the opt-in intent route, rebuilt identity normalizes known v1 artifact
ownership and included reference addresses, and excludes derived token counts.
Payload meaning, reference relationships, budgets and selection remain bound;
the persisted provenance and estimates are preserved. See the
[planning operations guide](../operations/intent-grounded-planning.md).
Reconciliation repairs idempotent lifecycle events and WorkflowExecution
membership before advancing the DAG. A later reconciliation observes newly
successful prerequisites and schedules the next wave; configuration,
evaluation, policy, permanent, and exhausted recoverable failures leave
dependents blocked.

When a Task handler returns an approval request for a persisted
`REQUIRE_APPROVAL` PolicyDecision, reconciliation atomically records the
`AWAITING_APPROVAL` TaskExecution state and event, then creates the Approval
request bound to that task. A valid approval wakes only the task's current
request; after restart, reconciliation repairs an interrupted wake-up and
re-dispatches the same attempt once. The handler re-evaluates publication and
pre-execution capability policies before executing the action. Rejection leaves
the task blocked from that action.

The durable JSON runtime store uses a cross-process single-writer fence rather
than a process-local lock. Each checkpoint uses a collision-safe sibling
temporary file, file and directory sync where supported, and an atomic replace.
Directory sync suppresses only `EINVAL`, `ENOTSUP`, or `EOPNOTSUPP` when the
mounted filesystem explicitly does not implement it; all genuine sync failures
remain diagnosable checkpoint errors.
For durable stores, the TaskExecution lifecycle transition, owning workflow
attachment, and required audit event share one checkpoint. A start checkpoint
failure therefore cannot dispatch the handler; a terminal-return marker lets
restart repair terminal evidence without replaying a completed side effect or
replacing the marker's original terminal timestamp with the restart time.
The marker is write-once while the TaskExecution remains `RUNNING`; later
diagnostic updates cannot replace its terminal outcome.
Persistence failures retain only bounded phase/category/errno diagnostics in
runtime evidence and never expose host paths, secrets, or exception bodies,
including through chained exceptions in polling logs. Checkpoints persist
explicit object creation order so refreshed workflow and task indexes remain
deterministic even though JSON object keys are sorted on disk. Windows byte-lock
conflicts are reported as busy contention while lock-file open failures retain
their underlying permission category. Fence-acquisition cleanup failures are
also reduced to bounded diagnostics rather than escaping as raw exceptions.
The original exception remains available only in a private, non-serialized
in-process field and is never attached to the public exception chain.
Invalid UTF-8 checkpoint content is classified as invalid checkpoint data, and
stale-checkpoint directory enumeration failures use the same bounded cleanup
diagnostic contract as removal failures.
The scheduler performs one bounded recovery checkpoint for a diagnosed start
or terminal-marker interruption. A pre-replace start retry proceeds only while
the attempt remains `PENDING`, then commits the original logical start and its
diagnostic together. Only a post-replace directory-sync or fence-release
interruption may adopt a verified `RUNNING` record before dispatch continues.
The same verification applies if the bounded pre-commit retry itself reports a
post-commit interruption.
Its bounded diagnostic is durably checkpointed and reread before the executor
is invoked, so a process exit during task execution does not erase the recovered
storage evidence. Repaired start and terminal events retain the persisted
`startedAt` and `completedAt` lifecycle timestamps rather than restart time.
Writer-fence acquisition failures never grant dispatch authority because a
contending reconciler may own the observed start. Fence-release failures may be
recovered after verifying the committed start, and their diagnostics are
persisted in a separate verified `RUNNING` checkpoint before dispatch. A
durable start also records `dispatchState: PENDING`; the executor is invoked
only after one reconciler atomically changes it to `CLAIMED`. If the diagnostic
checkpoint fails, a later reconciliation can record recovery evidence and claim
the still-pending dispatch without duplicating execution.
Recovered diagnostics are retained on the TaskExecution in an eight-entry
bounded history.
Initial restore and stale temporary-checkpoint cleanup run under the same
cross-process fence. The lock file has constant size, and a release failure is
treated as a diagnosable post-commit outcome that must be verified from the
checkpoint before dispatch.

The scheduler loads the authoritative WorkflowExecution from runtime storage,
verifies immutable caller evidence against it, and validates all
WorkflowExecution, TaskExecution, and ExecutionEvent records against their
runtime schemas before scheduler persistence. Newly created TaskExecutions
carry the WorkflowExecution's repository revision and, when present, knowledge
graph version in provenance so downstream Context Builder validation remains
revision-bound.

The deterministic MVP harness composes event normalization and deduplication,
Workflow resolution and creation, DAG scheduling, all six production Task
handlers, isolated Filesystem, Git, and Docker Tool execution, fake model and
GitHub provider boundaries, and in-memory runtime and artifact persistence.
It validates every persisted runtime object against its authoritative schema.
Its fixture-backed allowed and denied publication scenarios provide a
credential-free CI check of the ADR-003 integration wiring without live
provider credentials.

---

# 4. Core Runtime Objects

The runtime manipulates immutable Resources together with runtime-only objects.

## Resources

Resources are declarative and versioned.

Examples include:

* Workflow
* Task
* Agent
* Prompt
* Tool
* KnowledgeBase
* Policy
* Evaluation

Resources are stored in Git and never modified during execution.

---

## Runtime Objects

Runtime objects are created during execution and discarded after completion.

Examples include:

* WorkflowExecution
* TaskExecution
* ContextPackage
* ResolvedAgent
* AgentInvocation
* ToolInvocation
* EvaluationResult

Runtime objects are **not** Resources.

They represent transient execution state.

---

# 5. Agent Resolution

The Workflow Runtime does not host an Agent Runtime service.

For each Task, it asks the Agent Resolver to load the referenced Agent, Prompt, Model, Tools, and Policies.

The Agent Resolver produces a ResolvedAgent runtime object.

ResolvedAgent contains the immutable model configuration, prompt reference, tool allowlist, and policy constraints required for a single AgentInvocation.

Resolution verifies that the Task assigns the requested Agent, loads every
reference at an explicit immutable version, and rejects wrong-kind or missing
Resources. Task and Agent policy references are retained in declaration order.
An unconditional pre-execution policy denial makes a configured Tool invalid at
resolution time; conditional and approval rules remain attached for evaluation
with the execution-time policy input.

The Agent Resolver owns no storage service. For Agents with
`modelSelectionRef`, the caller supplies its runtime store so resolution can
persist an immutable ModelSelectionDecision before invocation. The selected
`modelRef` remains the effective Model; `defaultModelRef` retains the declared
default. Scope intersection, candidate priority, pricing, rejection evidence,
and replay rules are defined in [Deterministic Model Selection](model-selection.md).

---

# 6. ContextPackage

ContextPackage is the contract between the Workflow Runtime and the Context Builder.

The runtime never assembles context itself.

Instead, it requests a ContextPackage for each Task.

```text
Task
  │
  ▼
Context Builder
  │
  ▼
ContextPackage
  │
  ▼
Agent
```

This abstraction allows the Context Builder to evolve independently from the runtime.

---

# 7. ContextPackage Structure

A ContextPackage represents the minimum sufficient information required to execute a Task.

Typical contents include:

## Task Information

* Task identifier
* Task objective
* Input parameters
* Expected outputs

---

## Repository Context

* Relevant source files
* AST fragments
* Symbol definitions
* Dependency graph fragments
* File metadata

---

## Knowledge

* Architecture documents
* ADRs
* Coding standards
* Project documentation
* Runbooks

---

## Related Artifacts

* Previous plans
* Design documents
* Generated patches
* Pull requests
* Reviews

---

## External Context

* GitHub Issue
* Pull Request
* Commit metadata
* Acceptance criteria

---

## Policies

Applicable governance rules.

Examples:

* security restrictions
* repository permissions
* approval requirements

---

## Provenance

Every context element records its origin.

Examples:

```text
architecture.md

↓

section 4.2

↓

commit

abc123
```

or

```text
UserService.cs

↓

Class

UserService

↓

Method

Authenticate()
```

Every generated output can therefore explain *why* a particular piece of information was included.

---

## Budget Metadata

ContextPackage also contains execution metadata such as:

* estimated token count
* actual token count
* truncation information
* compression strategy
* retrieval score

This enables deterministic prompt assembly and observability.

---

# 8. Context Resolution Lifecycle

For every Task execution:

```text
Resolve Task

↓

Resolve Agent

↓

Agent Resolver

??

ResolvedAgent

↓

Request ContextPackage

↓

Validate ContextPackage

↓

Invoke Agent

↓

Execute Tools

↓

Produce Artifacts
```

The runtime only validates that a ContextPackage satisfies the Task's contract.

It never determines how the package was constructed.

The MVP `AnalyzeIssue` handler implements this composition through the existing
provider-neutral boundaries. For one already-running TaskExecution it builds
and records the ContextPackage, persists the ResolvedAgent and AgentInvocation,
runs the declared schema Evaluation, and publishes an immutable
`ISSUE_ANALYSIS` GeneratedArtifact only after Evaluation passes. It attaches
all produced identifiers to the TaskExecution; the deterministic scheduler
remains responsible for the terminal success or classified failure transition.

The `BuildImplementationPlan` handler reuses that orchestration contract for
the next cognitive step. It requires exactly one dependency TaskExecution with
one `ISSUE_ANALYSIS` GeneratedArtifact, delegates artifact and revision
validation to the Context Builder, and combines that analysis with declared
repository context. It resolves the versioned Planner, evaluates the structured
sections for intended files, tests, assumptions, risks, and ordered steps, and
publishes an `IMPLEMENTATION_PLAN` GeneratedArtifact only after Evaluation
passes. The handler invokes no Tool and does not modify the checkout.

The `GeneratePatch` handler consumes that single evaluated plan through the
Context Builder and resolves the versioned Code Generator with only its declared
Filesystem and Git Tools. It rejects model-proposed paths outside the plan
before mutation, persists every scoped write, Git diff, and Patch Evaluation
applicability check as ToolInvocation evidence, and records the diff's stable
changed-file list on the immutable `PATCH` GeneratedArtifact. Patch Evaluation
runs against a separate clean checkout pinned to the same repository revision;
the patch is published only after applicability and path-boundary checks pass.

For this Resource generation, the Code Generator supplies preimage-bound
`insert` operations rather than a reconstructed file. Every
operation names its normalized path, immutable revision, preimage digest,
exact anchor, and compatibility expected-match-count field. A model-provided
region label and match count are diagnostic only: the control plane derives the
selector, planning-selection identity, and resolved span from immutable
planning evidence before matching. It counts only complete anchor spans inside
that span, requires exactly one server-derived local match, and then proves the
anchor/edit span lies within it before materializing a postimage or issuing a
write. Occurrences outside the trusted span cannot create ambiguity or grant
authority. A trusted `region: null` planning record is whole-file evaluator-owned
evidence, not a runtime selector or localized write grant. One path may retain
several separate server-derived editable-region selections alongside that
evaluator evidence; each operation must resolve in exactly one selected span. The
strict model schema represents an absent diagnostic label as `regionId: null`.
Non-null labels are bounded to 128 identifier characters before persistence;
they cannot carry arbitrary source text. Boundary checks follow selector
semantics: insertion before the first fenced body line remains inside a
`MARKDOWN_FENCE`, insertion before a `MARKDOWN_SECTION` heading is outside that
section, and insertion at a section end must preserve the line boundary before
the following heading. After materialization, the trusted selector must still
resolve to the exact span produced by transforming its preimage bounds, so
inserted Markdown syntax cannot expand authority across a neighboring region.
The PATCH artifact persists the
trusted fields separately from that label. Missing,
ambiguous, stale, overlapping, out-of-order, non-UTF-8, or unauthorized edits
fail before filesystem mutation. It records content-addressed unchanged-region
statistics with the operation evidence. New files use their explicit absent
preimage. Replace, partial delete, and existing-file rewrite remain fail-closed
until immutable per-operation plan evidence and AEP-059 artifact approval are
available; replacement size never creates authority.

Required insertions are verified against the aggregate materialized postimage
inside the authorized region. They do not prescribe how a model partitions an
otherwise authorized edit: a single subtree insertion may satisfy several
literal values, and several safe operations may jointly satisfy one value.

Structural required insertions use canonical logical-line matching: newline
style and a final newline are transport details, but line boundaries and
indentation are content. Localized anchors contain complete logical-line text
without the target line's LF or CRLF terminator; the control plane resolves
before/after offsets and preserves the target line-ending convention. Inline
insertion remains unavailable unless a future immutable plan explicitly
authorizes it.

The `RunValidation` handler requires that successful patch evidence at the same
repository revision and performs no Agent or model invocation. Its versioned
Task configuration identifies the immutable Docker Tool, digest-pinned image,
labeled build and test commands, container mount, resource limits, and timeout;
the TaskExecution supplies the execution-specific checkout path. The handler
persists the policy-gated Docker ToolInvocation before interpreting it, then
creates separate build and test EvaluationResults even for denial, timeout,
nonzero exit, or malformed output. An immutable `EVALUATION_REPORT` artifact
summarizes both outcomes and retains the input patch in provenance. Only a
technically successful Tool result with two passing evaluations allows the Task
to succeed.

The deterministic `CreatePullRequest` handler evaluates the canonical
Publication Policy evidence summary before creating a commit. The summary is
exactly `patchGenerated`, `validationRan`, `requiredArtifactsPresent`,
`requiredEvaluationsPresent`, `allRequiredEvaluationsPassed`,
`noPriorPolicyViolation`, and `failures`; its runtime schema rejects vocabulary
drift. The self-hosting graph pins `publication-evidence:1.1.0` through
`create-pull-request:1.2.0` and `issue-to-pr:1.15.0`. Only a matching Publication
Policy allow proceeds to the separate `git.push` capability decision and Git
mutation, followed by a separate `github.create_pr` capability decision and PR
mutation. A denial produces neither Git ToolInvocation, GitHub call, nor
`PULL_REQUEST_DESCRIPTION` artifact.

The AgentInvocation coordinator then combines that immutable package with the
resolved Prompt, Model configuration, and output schema. It persists the
AgentInvocation and each ModelInvocation, including token, latency, cost, and
provider metadata when supplied. A provider call may succeed while structured
output validation fails; in that case the ModelInvocation remains successful
with `schemaValidation: FAILED`, while the AgentInvocation terminates with an
`EVALUATION` failure. If the semantic output validator itself raises, both
running invocation records instead terminalize as `FAILED` with a stable
`EVALUATION` failure before the error propagates. No repository-knowledge query
interface is exposed at
this boundary. An atomic paired-identity claim binds the AgentInvocation to its
ModelInvocation before runtime records are created, preventing concurrent
reconciliation from repeating the external model call or substituting a child
invocation identity.

---

# 8.1 Execution Budgets

Execution budgets are declarative Resource limits enforced by the control
plane. An Agent is never asked to stop spending, and provider-specific usage
accounting cannot decide whether a declared AEP hard limit applies.

Budgets declare only positive bounded limits:

| Field | Meaning |
| ----- | ------- |
| `maxModelInvocations` | Dispatched ModelInvocation units, including provider attempts reported by an adapter |
| `maxInputTokens` | Aggregated provider-reported input tokens |
| `maxOutputTokens` | Aggregated provider-reported output tokens; independent of `Model.spec.tokenLimit` |
| `maxElapsedMs` | Wall-clock duration of the budget scope |
| `maxCostUsd` | Optional monetary cost when reliable pricing or provider cost is available |

The same shape is accepted at these scopes:

* `Workflow.spec.budget` bounds the entire WorkflowExecution.
* `Task.spec.budget` bounds every attempt of that Task identity.
* `Agent.spec.budget` bounds every invocation of that Agent in the execution.
* `WorkflowExecution.budgetOverrides` optionally narrows the Workflow budget
  for one execution, such as a replay or evaluation case under a tighter cap.
* `Model.spec.tokenLimit` remains a per-invocation provider output cap. It is
  not an aggregate budget and is never treated as one.
* `Task.spec.inputContextTokenBudget` remains the Context Builder's input
  selection budget. It is independent of output-token and aggregate budgets.

## Precedence

Resolution intersects every applicable scope, field by field. The most
restrictive value wins. Equal values are attributed to the most specific scope
in this order: Execution override, Task, Agent, Workflow. A lower scope may
only narrow a parent; the Resource Loader rejects a Task or Agent declaration
that widens the Workflow or Task limit it inherits. An execution override is
validated against the Workflow limit before dispatch. No implicit provider
default, zero cost, or floating price becomes AEP policy.

A Task and Agent limit are separate consumption scopes. The effective limit for
one invocation is the minimum across the Workflow, Task, and Agent scopes; a
narrow Agent limit cannot be widened by a broader Task declaration, and the
reverse is also true. Task ceilings are charged to the Task ledger and never
consume the shared Agent ledger. Only an explicit Agent declaration bounds
consumption shared by multiple Tasks that use that Agent.

An execution-level override is validated against the original declared
Workflow limit, then applied to the effective admission ceiling. It cannot make
an otherwise valid Task or Agent declaration appear to widen its parent.

## Admission and Reconciliation

Before creating an AgentInvocation or ModelInvocation, the coordinator
resolves the effective budget and checks the known minimum requirement:

* one more invocation unit must fit every applicable invocation limit;
* the immutable ContextPackage `tokenCount` must fit the remaining input-token
  allowance;
* at least one output token must fit the remaining output-token allowance;
* the configured Model output limit is clamped to the remaining aggregate
  output allowance, so the provider request cannot knowingly exceed the budget;
* the Model retry policy is clamped to the invocation, input-token,
  output-token, and monetary allowances, and the reservation covers every
  granted attempt, so adapter-level retries cannot exceed any hard limit or
  hold unrelated units. Each attempt receives a per-attempt output cap derived
  from the remaining output budget and the granted attempt count;
* elapsed time must leave room for another invocation; and
* a monetary budget requires reliable Model pricing and reserves the priced
  output allowance for every granted attempt, even when no aggregate
  output-token limit is declared, so concurrent Tasks cannot each receive an
  unpriced share of the same ceiling. If the Model also omits `tokenLimit`, the
  coordinator derives a finite per-attempt output cap from the remaining
  monetary allowance; when no safely priced bound can be established, the
  invocation is blocked.

For policy-selected Models, [AEP-083 admission](model-selection-budgets.md)
checks otherwise eligible candidates against one ledger state and commits the
selection decision and winning allowance under the same writer fence. Budget
fallback requires explicit policy permission; Model changes never create new
consumption scopes.

An allowed check writes a durable reservation before dispatch. The reservation
covers the full provider-attempt, input-token, output-token, and cost allowance
granted to that invocation, so two concurrent Tasks cannot each receive the
same remaining units and provider retries cannot reuse already-reserved token
or cost allowance. Admission and
reconciliation execute as one atomic workflow/task budget transaction. The
durable store serializes that transaction under its cross-process writer fence;
the runtime does not rely on a process-local lock for the concurrency
guarantee. Immutable Workflow and Task execution-budget evidence is installed
or compared in that same transaction, so concurrent initializers agree on the
first value. After each invocation, actual provider usage replaces the
reservation and unused attempt units are released. The coordinator records input and output tokens, latency,
the provider/model identity, the attempt count, and cost evidence classified as
`EXACT` (provider-reported), `CONFIGURED` (declared fixed cost), `ESTIMATED`
(Model pricing multiplied by usage), or `UNAVAILABLE`.

A request deferred before any provider dispatch reports zero attempts and
releases its reservation without charging an invocation. Adapter validation
failures that occur before the transport also report zero attempts, so they
cannot charge or poison a shared monetary ledger. A dispatched request that
returns no reliable token usage retains only the reservation attributable to
its unreconciled attempts; unused granted attempts are released, and a
successful final attempt replaces its reservation with actual usage. An
invocation-only, input-only, or elapsed-only budget does not require a Model
output-token limit;
an absent `Model.spec.tokenLimit` remains absent. A dispatched request that
returns no reliable usage under a monetary limit records an enforceable
`BUDGET_COST_UNAVAILABLE` decision instead of reusing an unchanged balance.
The same applies when a retry eventually succeeds after one or more earlier
dispatched attempts whose usage is unavailable. Elapsed-budget reconciliation
uses a completion timestamp captured after the adapter returns, including
failed invocations, so model latency is charged to the elapsed allowance.
Monetary estimates, charges, and remaining amounts use fixed-point arithmetic
normalized to twelve decimal places, so exact boundaries are not rejected by
binary floating-point addition.
A pre-dispatch pricing rejection is local to the attempted invocation, so a
later Task using a correctly priced Model can still run. Ordinary exhaustion caused by a temporary
reservation is recomputed after reconciliation; only unreconciled dispatched
monetary spend is sticky. An overrun remains visible and blocks further work;
it is never hidden by resetting a counter.

When no invocation can be admitted, no AgentInvocation or ModelInvocation is
created. The Task fails with `POLICY` and a stable budget decision containing
`BUDGET_EXHAUSTED` or `BUDGET_COST_UNAVAILABLE`, the dimension, the responsible
scope, the Resource reference, the limit, consumed and remaining amounts, and
the required minimum. The Agent never receives an instruction to ignore the
limit.

## Retry, Resume, and Replay

* Adapter-level provider attempts are charged to the owning ModelInvocation
  through the provider-reported attempt count. A failed request still consumes
  dispatched invocation units.
* A scheduler retry creates a new TaskExecution attempt but reuses the same
  Workflow, Task-identity, and Agent consumption records. Retrying cannot reset
  a budget.
* Resuming a WorkflowExecution continues the same durable ledger. Successful
  prior work remains charged.
* A replay creates a new WorkflowExecution and therefore a new budget attempt.
  It may inherit `budgetOverrides`, but it does not inherit consumed amounts.
* Non-model Tasks do not consume invocation, token, or cost budgets. They do
  observe the elapsed budget when they invoke a model-backed handler.

## Evidence and Inspection

`WorkflowExecution.executionBudget` stores the resolved Workflow limits and
`WorkflowExecution.budgetConsumption.workflow` stores the aggregate ledger.
Task and Agent consumption are keyed by explicit Task and Agent references in
`budgetConsumption.tasks` and `budgetConsumption.agents`. Each TaskExecution
retains its resolved scopes, a consumption snapshot, and the last budget
decision. AgentInvocation and ModelInvocation records retain a `budgetCharge`
with provider/model identity and cost classification.

`aep executions show <id>` renders configured, consumed, reserved, and
remaining amounts plus the responsible rule. `aep explain <id>` reports
`BUDGET_BLOCKED` and names the blocking Task, dimension, scope, and Resource.
Budget counters and cost classifications are safe to inspect; prompts, model
output, provider bodies, credentials, and raw request identity remain redacted.

## Bounded Issue-To-PR Example

```yaml
kind: Workflow
metadata:
  name: issue-to-pr
  version: 2.0.0
spec:
  budget:
    maxModelInvocations: 8
    maxInputTokens: 240000
    maxOutputTokens: 80000
    maxElapsedMs: 1800000
    maxCostUsd: 6
  tasks:
    - taskRef: { kind: Task, name: analyze-issue, version: 2.0.0 }
    - taskRef: { kind: Task, name: build-implementation-plan, version: 2.0.0 }
      dependsOn: [{ kind: Task, name: analyze-issue, version: 2.0.0 }]
```

The cognitive Tasks may narrow the same dimensions, for example one
`maxOutputTokens: 24000` for planning. Validation is independent for every
Task and Agent in the graph.

## Bounded Evaluation-Suite Example

Each evaluation case that dispatches a Workflow creates its own
WorkflowExecution and therefore its own ledger. A suite can keep each case
bounded without pooling consumption across cases:

```yaml
kind: EvaluationSuite
metadata:
  name: issue-to-pr-regression
  version: 2.0.0
spec:
  workflowRef: { kind: Workflow, name: issue-to-pr, version: 2.0.0 }
  evaluationRefs:
    - { kind: Evaluation, name: workflow-acceptance, version: 2.0.0 }
  cases:
    - id: bounded-small-issue
      kind: historical
      workflowExecutionId: workflowexecution-...
```

The workflow's own budget applies to each case execution. An operator wanting a
tighter regression cap passes an execution-level override when that case's
WorkflowExecution is created; it may narrow but not widen the Workflow limit.

---

# 9. Context Validation

Before invoking an Agent, the runtime validates the ContextPackage.

Validation includes:

* required context present
* schema validation
* provenance completeness
* policy compliance
* size constraints

Invalid ContextPackages fail fast before model invocation.

---

# 10. Context Immutability

A ContextPackage is immutable.

Once delivered to an Agent, it cannot be modified.

If additional information is required, the Agent cannot mutate its ContextPackage directly.

Instead, it must trigger a follow-up Task that requests a new ContextPackage from the Context Builder.

Agents may invoke only the non-knowledge Tools allowed by their ResolvedAgent and policies.

---

# 11. Context Reproducibility

Every WorkflowExecution records:

* ContextPackage identifier
* source revisions
* KnowledgeBase versions
* GeneratedArtifact identifiers
* Prompt version
* Agent version
* ResolvedAgent identifier

Given the same repository revision and Resource versions, the Context Builder should produce an equivalent ContextPackage.

This makes executions reproducible and debuggable.

---

# 12. Runtime Responsibilities

The Workflow Runtime owns:

* DAG scheduling
* Task lifecycle
* dependency management
* retries
* parallel execution
* execution state
* ContextPackage validation
* Agent resolution requests
* AgentInvocation lifecycle
* Tool orchestration
* GeneratedArtifact publication
* observability

The runtime explicitly does **not** own:

* repository analysis
* retrieval logic
* ranking
* prompt engineering
* knowledge indexing
* context optimization

Those responsibilities belong to the Context Builder subsystem.

---

# 13. Design Principles

## Separation of Concerns

The runtime orchestrates execution.

## Model Admission And Retry Ownership

The single-replica MVP owns one process-local Model admission coordinator per
provider endpoint and credential boundary. Credential or project identity never
enters runtime evidence. Thread-safe reservations pace request count and
estimated token demand: the serialized input estimate plus the versioned Model
output allowance. Successful usage reconciles its estimate only when no later
token reservation exists, preserving the shared admission tail under concurrency.
Reservations revalidate newer shared throttle state before dispatch. Safe
request, token, and throttle deadlines are atomically checkpointed under the
runtime state root and restored using wall-clock expiry after restart; corrupt
or unavailable state fails without a provider call.

Provider attempts consume the immutable Model retry budget. Recoverable work
that cannot fit the active deadline returns `retryEligibleAt`. AgentInvocation
copies it to `failure.retryNotBefore`, and the scheduler waits before creating
the next idempotent TaskExecution attempt. The self-hosting Model uses one
provider attempt and at most two scheduler attempts, eliminating the former
two-by-two expansion. Existing ModelInvocation pair claims prevent ambiguous
provider replay after restart. Multi-worker startup is rejected until
coordination is durable across processes. The target design for durable
cross-process coordination, shared artifacts, and multi-machine execution is
specified in
[ADR-006](../adr/ADR-006-distributed-execution-and-shared-artifacts.md) and
[Distributed Execution](distributed-execution.md).

The Context Builder assembles knowledge.

Agents perform reasoning.

Tools perform actions.

Each subsystem has a single responsibility.

---

## Immutable Runtime Inputs

Every Task executes against an immutable set of:

* Resources
* ContextPackage
* Input parameters

This guarantees deterministic execution.

---

## Explicit Contracts

ContextPackage forms the only interface between orchestration and reasoning.

Neither the Workflow Runtime nor the Agent needs to understand the internal implementation of the Context Builder.

---

# 14. Summary

Introducing ContextPackage as a runtime object establishes a clear architectural boundary between execution and intelligence.

The Workflow Runtime becomes responsible only for scheduling and lifecycle management, while the Context Builder independently produces immutable, provenance-rich ContextPackages that encapsulate all information required for cognitive work.

This separation improves modularity, reproducibility, observability, and future extensibility while allowing retrieval and context optimization techniques to evolve without impacting workflow execution.
Before Code Generator invocation, the handler verifies that the checkout has no
diff from the recorded Git revision and materializes every planned path
as `editable-targets`. Model output must include every planned file and echo its
supplied `preimageSha256`. The handler rereads all targets before mutation and
rejects drift, omissions, duplicate paths, and unbound replacements. Patch
Evaluation records a disposition for every intended file plus added/deleted
line counts, replacement ratio, required insertions, explicit plan-derived
deletion authorization, and surrounding-content-preservation evidence. Planned
creations use an immutable `ABSENT` preimage. Mutation verifies a preimage
through the same Filesystem handle and rolls back earlier writes through that
Tool boundary if a later write fails.
Plans can mark exact targets `NO_CHANGE`; required insertions are bound to their
target paths, and authorized deletions use preimage-bound delete operations.

OpenAI strict-output compatibility is a separate provider contract from the
provider-neutral Agent JSON Schema. Resource loading validates it recursively,
and the adapter repeats the preflight before admission as defense in depth.
Failures therefore create no provider attempt or quota reservation and carry
only a stable schema path. Nullable required properties represent optional
semantic values; AEP still validates the complete immutable schema afterward.
The Code Generator's write/delete branches use typed singleton enums because
`const` is rejected by the deployed Responses API / `gpt-5` compatibility
matrix. Runtime audits operate on the exact post-projection schema, not merely
the provider-neutral Resource.

## Plan Reconciliation

The reconciliation contract distinguishes authorized, required-change,
verified-no-change, and unsupported paths, with exactly one disposition per
authorized path. GeneratePatch preserves the original artifact and durably
attaches a content-addressed reconciliation EvaluationResult containing original
and effective sets, per-path target digests, reason, revision, and evaluator
identity. Only after that persistence succeeds may the effective sets influence
patch completeness or downstream gates. A generator
omission is not a disposition; `NO_CHANGE` requires the requested postcondition,
not merely the planning precondition, to be proven by the exact target. Any
path-bound required insertion must also be present in that exact preimage and
is recorded in the reconciliation proof before the path can leave the effective
required set. Planning-time no-change paths with required insertions receive
the same fresh editable-target verification before model invocation; they do
not bypass the insertion check merely because they require no reconciliation. A
`CHANGE` disposition likewise evaluates every postcondition against the
proposed generated content and records its output digest before mutation.
Deletion is represented as an explicit absent-file post-state with a null output
digest and is accepted only for a generated delete whose declared postconditions
are deterministic `TEXT_ABSENT` predicates; it is never treated as a write with
missing content. The
AEP-051 omission checks remain in force for every effective required path.
