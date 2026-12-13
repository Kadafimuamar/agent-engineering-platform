# Execution Plan

**Project:** AI Agent Engineering Platform (AEP)

**Status:** Active

**Purpose:** Track implementation order and task status for the MVP vertical slice.

---

# Status Values

* Not Started
* In Progress
* Completed
* Blocked

New tasks start as `Not Started`. Update a task to `In Progress`, `Completed`,
or `Blocked` as implementation state changes.

---

# Progress Summary

| Status | Count |
| ------ | ----: |
| Completed | 71 |
| In Progress | 2 |
| Not Started | 21 |
| Blocked | 0 |
| Total | 94 |

The completed work establishes schemas, resource loading, runtime persistence,
GitHub issue event normalization and deduplication, WorkflowExecution creation,
TaskExecution lifecycle,
provider-neutral model and Tool boundaries, schema evaluation, the initial
repository-knowledge scanner and query API, and immutable content-addressed
GeneratedArtifact storage. Normalized events resolve deterministically to
explicitly versioned Workflow references, and Workflow Task DAGs resolve into
validated deterministic execution plans with parallel-ready groups.
Pre-execution capability policy composes versioned rules across all supported
scopes and persists explainable decisions before Tool execution. The
workspace-confined Filesystem Tool now supports policy-authorized reads and
writes with persisted invocation evidence. The repository-bound Git Tool now
provides branch, status, diff, and authorized push operations with redacted
command evidence and read-only patch applicability checks. Deterministic patch
evaluation binds generated patches to an immutable revision and allowed paths.
Docker validation now captures deterministic per-command
execution evidence behind that policy boundary, and build/test evaluation
converts terminal Docker evidence into separate immutable technical outcomes.
Publication Policy now validates revision-bound patch and evaluation evidence,
composes versioned rules conservatively, and persists explainable final-gate
decisions without performing external effects.
The GitHub Tool now performs
structured issue reads and policy-gated pull-request creation through a
provider-neutral client. Agent resolution now binds Task-assigned Agents to
explicit Prompt, Model, non-model Tool, and Task/Agent Policy versions in an
immutable ResolvedAgent. Deterministic ContextPackage construction now
assembles provenance-complete Resources, events, repository knowledge,
policies, and prior artifacts within an explicit token budget. The Workflow
scheduler now reconciles deterministic parallel-ready waves,
persists numbered TaskExecution attempts, blocks dependents until prerequisite
success, and emits append-only lifecycle events through a provider-neutral Task
executor boundary. The seven MVP control/execution service boundaries
now run in a local composition with explicit ports, health
checks, one repository and Workspace, and externalized local persistence. 
Shared structured observability now propagates one trace
through runtime and service boundaries and emits redacted lifecycle logs with
immutable execution, Resource, revision, status, timing, and failure evidence.
AgentInvocation coordination now binds immutable ResolvedAgent and
ContextPackage inputs, assembles bounded model requests, persists provider
evidence, and validates structured output without exposing repository retrieval.
The live OpenAI Model adapter now selects the provider from the immutable Model
Resource, enforces its model, parameters, output-token, timeout, structured
output, and retry bounds, injects runtime-only credentials, and records safe
provider identity, usage, latency, finish, and failure evidence.
The AnalyzeIssue Task handler now composes those boundaries to create issue
context, invoke the versioned Issue Analyzer, run deterministic schema
Evaluation, publish an `ISSUE_ANALYSIS` GeneratedArtifact, and attach the
resulting evidence to its TaskExecution.
The BuildImplementationPlan Task handler now requires that successful upstream
evidence, supplies it with revision-bound repository knowledge through a
deterministic ContextPackage, invokes the versioned Planner, evaluates required
plan sections, and publishes an immutable `IMPLEMENTATION_PLAN` artifact.
The RunValidation Task handler now consumes the evaluated patch, resolves a
versioned digest-pinned Docker validation contract, persists retry-safe Tool
evidence, creates separate build and test EvaluationResults, and publishes an
immutable validation report for both successful and failed validation runs.
The EvaluateAcceptance Task handler now walks the successful predecessor chain,
loads versioned Evaluation requirements and attached artifacts, rejects missing
or inconsistent execution and revision evidence, and persists a deterministic
acceptance-summary EvaluationResult without model or policy invocation.
The CreatePullRequest Task handler now applies the final Publication Policy and
separate Git/GitHub capability gates, persists retry-safe external operation
evidence, materializes and binds the accepted patch commit and published head,
and publishes the resulting pull-request description and URL. Authenticated
GitHub webhook ingress now verifies HMAC-SHA256 over raw deliveries, enforces
the bound repository and supported issue action, deduplicates through shared
durable storage, and atomically commits one provider-neutral reconciliation
outbox request with redacted trace evidence.  The
deterministic end-to-end MVP harness now loads a fixture `.ai/` bundle,
normalizes and deduplicates an issue event, executes the six-Task DAG through
the scheduler, and verifies runtime, artifact, evaluation, policy, fake-model,
and fake-GitHub evidence for allowed and blocked publication paths. ADR-004 adds the work required
to register this repository as the first live, repository-bound integration:
authenticated webhook ingress, isolated execution checkout provisioning, a
complete self-hosting Resource bundle, live GitHub and Model providers, and a
pinned dogfood deployment. These registration tasks extend rather than replace
the completed CreatePullRequest Task handler and unfinished deterministic
end-to-end harness. Trusted execution-checkout provisioning now resolves the
configured repository through an ephemeral credential boundary, verifies the
recorded immutable revision, atomically assigns an isolated worktree and
deterministic branch, and retains evidence for bounded cleanup and
interrupted-worker recovery. Durable compare-and-swap ownership, renewable
fencing tokens, and repository-cache-scoped claims protect those mutations
across workers and restarts. Lease heartbeats cover the full duration of active
mutations, while one checkout-bound orchestration seam constructs repository
context, Tool boundaries, and publication inputs without independent path or
revision drift. Deterministic execution replay now dispatches a lineage-linked
WorkflowExecution against the source revision and pinned Resource versions,
reuses or identity-checks Task context, records overrides and new runtime
evidence, and suppresses publication by default.
Artifact-bound human approvals now include durable request and decision
evidence, canonical action/target/revision/artifact binding, stale and expired
request rejection, authorized approval and rejection recording, scheduler
wake-up and rejection handling, AEP-056 inspection, and operator-facing
`aep approvals list` and `aep approvals decide` commands with a dedicated
operator and security runbook.
The issue #120 live run and its replay exposed an unowned documentation scope
criterion during AnalyzeIssue. AEP-072 tracks a typed changed-path evaluator
contract before that issue shape can support the AEP-043 live pilot.
First-class execution budgets now resolve Workflow, Task, Agent, Model, and
execution-level limits by intersection, persist pre-dispatch reservations and
post-invocation provider usage, block exhausted work with stable evidence, and
expose configured, consumed, and remaining amounts through AEP-056 inspection.
Opt-in deterministic model selection now resolves authored Model candidate
lists, intersects scope constraints, persists immutable selection and pricing
evidence, and reuses recorded choices during replay. A provider-keyed registry
now dispatches OpenAI and OpenRouter through separate clients and credential
scopes, with shared bounded retries, explicit single-endpoint OpenRouter routing,
normalized usage and cost fidelity, and safe failure evidence. Budget-aware
candidate admission now commits selection, reservation, and recovery links
atomically, with per-Agent production policies and explicit workflow/task budgets.
AEP-084 exposes persisted selection, admission, provider identity, and cost evidence
through execution inspection and explanation.

---

# Topological Order

The following order respects task dependencies and keeps contract work ahead of dependent implementations.

| Order | Task | Status |
| -----: | ---- | ------ |
| 1 | [AEP-001: Define Resource Schemas](tasks/AEP-001-define-resource-schemas.md) | Completed |
| 2 | [AEP-002: Define Runtime Object Schemas](tasks/AEP-002-define-runtime-object-schemas.md) | Completed |
| 3 | [AEP-015: Build MVP Repository Scanner](tasks/AEP-015-build-mvp-repository-scanner.md) | Completed |
| 4 | [AEP-003: Build Resource Loader](tasks/AEP-003-build-resource-loader.md) | Completed |
| 5 | [AEP-004: Build Runtime Object Store Interface](tasks/AEP-004-build-runtime-object-store-interface.md) | Completed |
| 6 | [AEP-005: Normalize GitHub Issue Created Event](tasks/AEP-005-normalize-github-issue-created-event.md) | Completed |
| 7 | [AEP-014: Implement ModelInvocation Adapter Interface](tasks/AEP-014-implement-modelinvocation-adapter-interface.md) | Completed |
| 8 | [AEP-019: Define Tool Runtime Contract](tasks/AEP-019-define-tool-runtime-contract.md) | Completed |
| 9 | [AEP-025: Implement Schema Evaluation](tasks/AEP-025-implement-schema-evaluation.md) | Completed |
| 10 | [AEP-011: Implement TaskExecution Lifecycle](tasks/AEP-011-implement-taskexecution-lifecycle.md) | Completed |
| 11 | [AEP-016: Build Repository Knowledge Query API](tasks/AEP-016-build-repository-knowledge-query-api.md) | Completed |
| 12 | [AEP-018: Implement GeneratedArtifact Store](tasks/AEP-018-implement-generatedartifact-store.md) | Completed |
| 13 | [AEP-006: Implement Event Deduplication](tasks/AEP-006-implement-event-deduplication.md) | Completed |
| 14 | [AEP-007: Resolve Workflow For Event](tasks/AEP-007-resolve-workflow-for-event.md) | Completed |
| 15 | [AEP-009: Build Task DAG Resolver](tasks/AEP-009-build-task-dag-resolver.md) | Completed |
| 16 | [AEP-020: Implement Pre-Execution Capability Policy](tasks/AEP-020-implement-pre-execution-capability-policy.md) | Completed |
| 17 | [AEP-008: Create WorkflowExecution](tasks/AEP-008-create-workflowexecution.md) | Completed |
| 18 | [AEP-012: Implement Agent Resolver](tasks/AEP-012-implement-agent-resolver.md) | Completed |
| 19 | [AEP-021: Implement Filesystem Tool](tasks/AEP-021-implement-filesystem-tool.md) | Completed |
| 20 | [AEP-022: Implement Git Tool](tasks/AEP-022-implement-git-tool.md) | Completed |
| 21 | [AEP-023: Implement Docker Validation Tool](tasks/AEP-023-implement-docker-validation-tool.md) | Completed |
| 22 | [AEP-024: Implement GitHub Tool](tasks/AEP-024-implement-github-tool.md) | Completed |
| 23 | [AEP-017: Implement Context Builder](tasks/AEP-017-implement-context-builder.md) | Completed |
| 24 | [AEP-026: Implement Patch Evaluation](tasks/AEP-026-implement-patch-evaluation.md) | Completed |
| 25 | [AEP-027: Implement Build And Test Evaluation](tasks/AEP-027-implement-build-and-test-evaluation.md) | Completed |
| 26 | [AEP-010: Implement Workflow Scheduler](tasks/AEP-010-implement-workflow-scheduler.md) | Completed |
| 27 | [AEP-013: Implement AgentInvocation Contract](tasks/AEP-013-implement-agentinvocation-contract.md) | Completed |
| 28 | [AEP-028: Implement Publication Policy](tasks/AEP-028-implement-publication-policy.md) | Completed |
| 29 | [AEP-029: Implement AnalyzeIssue Task Handler](tasks/AEP-029-implement-analyzeissue-task-handler.md) | Completed |
| 30 | [AEP-030: Implement BuildImplementationPlan Task Handler](tasks/AEP-030-implement-buildimplementationplan-task-handler.md) | Completed |
| 31 | [AEP-031: Implement GeneratePatch Task Handler](tasks/AEP-031-implement-generatepatch-task-handler.md) | Completed |
| 32 | [AEP-032: Implement RunValidation Task Handler](tasks/AEP-032-implement-runvalidation-task-handler.md) | Completed |
| 33 | [AEP-033: Implement EvaluateAcceptance Task Handler](tasks/AEP-033-implement-evaluateacceptance-task-handler.md) | Completed |
| 34 | [AEP-034: Implement CreatePullRequest Task Handler](tasks/AEP-034-implement-createpullrequest-task-handler.md) | Completed |
| 35 | [AEP-035: Compose MVP Services](tasks/AEP-035-compose-mvp-services.md) | Completed |
| 36 | [AEP-036: Add Structured Logging And Tracing](tasks/AEP-036-add-structured-logging-and-tracing.md) | Completed |
| 37 | [AEP-037: Build End-To-End MVP Harness](tasks/AEP-037-build-end-to-end-mvp-harness.md) | Completed |
| 38 | [AEP-038: Implement Authenticated GitHub Webhook Ingress](tasks/AEP-038-implement-authenticated-github-webhook-ingress.md) | Completed |
| 39 | [AEP-039: Provision Revision-Bound Execution Checkouts](tasks/AEP-039-provision-revision-bound-execution-checkouts.md) | Completed |
| 40 | [AEP-040: Create Self-Hosting Resource Bundle](tasks/AEP-040-create-self-hosting-resource-bundle.md) | Completed |
| 41 | [AEP-041: Implement GitHub App Provider Integration](tasks/AEP-041-implement-github-app-provider-integration.md) | Completed |
| 42 | [AEP-042: Implement Live Model Provider Adapter](tasks/AEP-042-implement-live-model-provider-adapter.md) | Completed |
| 43 | [AEP-044: Stabilize Self-Hosting Dogfood Startup](tasks/AEP-044-stabilize-self-hosting-dogfood-startup.md) | Completed |
| 44 | [AEP-045: Optimize Context Token Efficiency](tasks/AEP-045-optimize-context-token-efficiency.md) | Completed |
| 45 | [AEP-046: Coordinate Model Rate Limits](tasks/AEP-046-coordinate-model-rate-limits.md) | Completed |
| 46 | [AEP-047: Build Hermetic Validation Image](tasks/AEP-047-build-hermetic-validation-image.md) | Completed |
| 47 | [AEP-048: Align Publication Policy Evidence Contract](tasks/AEP-048-align-publication-policy-evidence-contract.md) | Completed |
| 48 | [AEP-049: Harden GitHub App Askpass Execution](tasks/AEP-049-harden-github-app-askpass-execution.md) | Completed |
| 49 | [AEP-050: Normalize Publication Repository Identity](tasks/AEP-050-normalize-publication-repository-identity.md) | Completed |
| 50 | [AEP-051: Bind Patch Generation To Editable Target Context](tasks/AEP-051-bind-patch-generation-to-editable-target-context.md) | Completed |
| 51 | [AEP-052: Validate Strict Provider Output Schemas](tasks/AEP-052-validate-strict-provider-output-schemas.md) | Completed |
| 52 | [AEP-053: Bind Planning Decisions To Exact Repository Evidence](tasks/AEP-053-bind-planning-decisions-to-exact-repository-evidence.md) | Completed |
| 53 | [AEP-054: Derive Planning Evidence Read Budgets](tasks/AEP-054-derive-planning-evidence-read-budgets.md) | Completed |
| 54 | [AEP-055: Bind Multi-Insertion Acceptance Criteria To Planning Evidence](tasks/AEP-055-bind-multi-file-acceptance-criteria.md) | Completed |
| 55 | [AEP-066: Generate Localized Evidence-Bound Patches](tasks/AEP-066-generate-localized-evidence-bound-patches.md) | Completed |
| 56 | [AEP-067: Derive Trusted Region Authorization Server-Side](tasks/AEP-067-derive-trusted-region-authorization-server-side.md) | Completed |
| 57 | [AEP-068: Support Multi-Scope Planning Evidence](tasks/AEP-068-support-multi-scope-planning-evidence.md) | Completed |
| 58 | [AEP-056: Build Execution Inspection and Explanation CLI](tasks/AEP-056-build-execution-inspection-and-explaination-cli.md) | Completed |
| 59 | [AEP-057: Implement Deterministic Execution Replay](tasks/AEP-057-implement-deterministic-execution-replay.md) | Completed |
| 60 | [AEP-058: Implement Workflow Execution Resume](tasks/AEP-058-implement-workflow-execution-resume.md) | Not Started |
| 61 | [AEP-059: Implement Artifact-Bound Human Approval Gates](tasks/AEP-059-implement-artifact-bound-human-approval-gates.md) | Completed |
| 62 | [AEP-060: Build Evaluation Suites for AI Regression Testing](tasks/AEP-060-build-evaluation-suites-for-ai-regression-testing.md) | Completed |
| 63 | [AEP-061: Implement Versioned AI Configuration Experiments](tasks/AEP-061-implement-versioned-ai-configuration-experiments.md) | Completed |
| 64 | [AEP-062: Add First-Class Execution Budgets](tasks/AEP-062-add-first-class-execution-budgets.md) | Completed |
| 65 | [AEP-063: Build Python Definition Indexing And Bounded Context Retrieval](tasks/AEP-063-build-symbol-aware-repository-knowledge-graph.md) | Completed |
| 66 | [AEP-064: Add Pull Request Review Workflow](tasks/AEP-064-add-pull-request-review-workflow.md) | Not Started |
| 67 | [AEP-065: Integrate GitHub Actions Checks as Validation Evidence](tasks/AEP-065-integrate-github-actions-checks-as-validation-evidence.md) | Not Started |
| 68 | [AEP-069: Build Revision-Bound Semantic Repository Index](tasks/AEP-069-build-revision-bound-semantic-repository-index.md) | Not Started |
| 69 | [AEP-070: Add Hybrid Semantic And Lexical Context Retrieval](tasks/AEP-070-add-hybrid-semantic-and-lexical-context-retrieval.md) | Not Started |
| 70 | [AEP-071: Harden Durable Runtime Checkpoint and Audit Events](tasks/AEP-071-harden-durable-runtime-checkpoint-and-audit-events.md) | In Progress |
| 71 | [AEP-073: Implement PostgreSQL Transactional Runtime Store](tasks/AEP-073-implement-postgresql-transactional-runtime-store.md) | Not Started |
| 72 | [AEP-074: Implement Shared Content-Addressed Evidence Store](tasks/AEP-074-implement-shared-content-addressed-evidence-store.md) | Not Started |
| 73 | [AEP-075: Add Durable Dispatch, Execution Leases, And Worker Identity](tasks/AEP-075-add-durable-dispatch-leases-and-worker-identity.md) | Not Started |
| 74 | [AEP-076: Add Credential-Owning Publication Service](tasks/AEP-076-add-credential-owning-publication-service.md) | Not Started |
| 75 | [AEP-077: Package The Hetzner Small-Scale Deployment](tasks/AEP-077-package-hetzner-small-scale-deployment.md) | Not Started |
| 76 | [AEP-078: Verify Small-Scale Backup, Restore, And Failover](tasks/AEP-078-verify-small-scale-backup-and-failover.md) | Not Started |
| 77 | [AEP-079: Implement Repository Registration Control Plane](tasks/AEP-079-implement-repository-registration-control-plane.md) | Not Started |
| 78 | [AEP-080: Route And Isolate Multiple Repository Registrations](tasks/AEP-080-route-and-isolate-multiple-repository-registrations.md) | Not Started |
| 79 | [AEP-081: Define The Deterministic Model Selection Contract](tasks/AEP-081-define-deterministic-model-selection-contract.md) | Completed |
| 80 | [AEP-082: Implement The OpenRouter Model Provider Adapter](tasks/AEP-082-implement-openrouter-model-provider-adapter.md) | Completed |
| 81 | [AEP-083: Wire Model Selection Into Execution Budgets](tasks/AEP-083-wire-model-selection-into-execution-budgets.md) | Completed |
| 82 | [AEP-084: Expose Model Selection Decisions In Execution Inspection](tasks/AEP-084-expose-model-selection-decisions-in-inspection.md) | Completed |
| 83 | [AEP-085: Define Intent-Grounded Execution Contracts](tasks/AEP-085-define-intent-grounded-execution-contracts.md) | Completed |
| 84 | [AEP-086: Ground Intent And Outcome-Based Plans](tasks/AEP-086-ground-intent-and-outcome-based-plans.md) | Completed |
| 85 | [AEP-072: Bind Documentation Scope Constraints to Patch Evidence](tasks/AEP-072-bind-documentation-scope-constraints.md) | Not Started |
| 86 | [AEP-043: Deploy Self-Hosting Dogfood Pilot](tasks/AEP-043-deploy-self-hosting-dogfood-pilot.md) | In Progress |
| 87 | [AEP-087: Add Bounded Repository Relationship Context](tasks/AEP-087-add-bounded-repository-relationship-context.md) | Completed |
| 88 | [AEP-088: Implement Context Negotiation And Scope Grants](tasks/AEP-088-implement-context-negotiation-and-scope-grants.md) | Not Started |
| 89 | [AEP-089: Support General Edits Within Verified Scope](tasks/AEP-089-support-general-edits-within-verified-scope.md) | Not Started |
| 90 | [AEP-090: Verify Candidate Outcomes And Uncertainty](tasks/AEP-090-verify-candidate-outcomes-and-uncertainty.md) | Not Started |
| 91 | [AEP-091: Orchestrate Bounded Correction And Context Follow-Ups](tasks/AEP-091-orchestrate-bounded-correction-and-context-followups.md) | Not Started |
| 92 | [AEP-092: Audit Intent And Context Drift Across Agents](tasks/AEP-092-audit-intent-and-context-drift-across-agents.md) | Not Started |
| 93 | [AEP-093: Expose Outcome Evidence And Govern Review Publication](tasks/AEP-093-expose-outcome-evidence-and-govern-review-publication.md) | Not Started |
| 94 | [AEP-094: Integrate Intent-Grounded Workflow And Dogfood Gates](tasks/AEP-094-integrate-intent-grounded-workflow-and-dogfood-gates.md) | Not Started |

---

# Intent-Grounded Execution Remediation

AEP-085 through AEP-094 implement [ADR-009](adr/ADR-009-intent-grounded-execution.md)
and the [target architecture](architecture/intent-grounded-execution.md).
Contracts precede grounding/planning, bounded relationships/context, general scoped
edits, outcome verification, correction orchestration, drift audit, inspection and
publication, then the new production generation. AEP-085 contracts, AEP-086
opt-in analysis/planning and AEP-087 bounded relationships are Completed.
AEP-088 through AEP-094 remain Not Started.
AEP-072 reuses AEP-085/AEP-086 contracts for changed-path verification and feeds
AEP-090; AEP-071 durability is required before AEP-091 follow-up orchestration.
Existing scope/preimage checks remain active until explicit versioned migration.
AEP-069/AEP-070 are optional retrieval enhancements, not prerequisites. The legacy
completed tasks retain their status; the new phase does not imply a completed live
pilot or change current publication authority.

# Dependency Tracker

| Task | Depends On | Status |
| ---- | ---------- | ------ |
| AEP-001 | None | Completed |
| AEP-002 | None | Completed |
| AEP-003 | AEP-001 | Completed |
| AEP-004 | AEP-002 | Completed |
| AEP-005 | AEP-001 | Completed |
| AEP-006 | AEP-004, AEP-005 | Completed |
| AEP-007 | AEP-003, AEP-005 | Completed |
| AEP-008 | AEP-004, AEP-006, AEP-007 | Completed |
| AEP-009 | AEP-003 | Completed |
| AEP-010 | AEP-004, AEP-008, AEP-009, AEP-011 | Completed |
| AEP-011 | AEP-002, AEP-004 | Completed |
| AEP-012 | AEP-003, AEP-011 | Completed |
| AEP-013 | AEP-012, AEP-014, AEP-017 | Completed |
| AEP-014 | AEP-001, AEP-002 | Completed |
| AEP-015 | None | Completed |
| AEP-016 | AEP-015 | Completed |
| AEP-017 | AEP-003, AEP-004, AEP-016, AEP-018 | Completed |
| AEP-018 | AEP-002, AEP-004 | Completed |
| AEP-019 | AEP-001, AEP-002 | Completed |
| AEP-020 | AEP-003, AEP-004, AEP-019 | Completed |
| AEP-021 | AEP-019, AEP-020 | Completed |
| AEP-022 | AEP-019, AEP-020 | Completed |
| AEP-023 | AEP-019, AEP-020 | Completed |
| AEP-024 | AEP-019, AEP-020 | Completed |
| AEP-025 | AEP-002 | Completed |
| AEP-026 | AEP-002, AEP-022 | Completed |
| AEP-027 | AEP-002, AEP-023 | Completed |
| AEP-028 | AEP-004, AEP-020, AEP-025, AEP-026, AEP-027 | Completed |
| AEP-029 | AEP-010, AEP-013, AEP-017, AEP-018, AEP-025 | Completed |
| AEP-030 | AEP-029 | Completed |
| AEP-031 | AEP-021, AEP-022, AEP-026, AEP-030 | Completed |
| AEP-032 | AEP-023, AEP-027, AEP-031 | Completed |
| AEP-033 | AEP-028, AEP-032 | Completed |
| AEP-034 | AEP-024, AEP-028, AEP-033 | Completed |
| AEP-035 | AEP-003, AEP-004 | Completed |
| AEP-036 | AEP-004, AEP-008, AEP-011 | Completed |
| AEP-037 | AEP-034, AEP-035, AEP-036 | Completed |
| AEP-038 | AEP-005, AEP-006, AEP-007, AEP-008, AEP-035, AEP-036 | Completed |
| AEP-039 | AEP-015, AEP-021, AEP-022, AEP-035, AEP-036 | Completed |
| AEP-040 | AEP-003, AEP-017, AEP-020, AEP-025, AEP-029, AEP-030, AEP-031, AEP-032, AEP-033, AEP-034 | Completed |
| AEP-041 | AEP-022, AEP-024, AEP-036, AEP-038 | Completed |
| AEP-042 | AEP-013, AEP-014, AEP-036 | Completed |
| AEP-043 | AEP-031, AEP-032, AEP-033, AEP-034, AEP-035, AEP-036, AEP-037, AEP-038, AEP-039, AEP-040, AEP-041, AEP-042, AEP-045, AEP-046, AEP-047, AEP-048, AEP-049, AEP-050, AEP-051, AEP-052, AEP-053, AEP-054, AEP-055, AEP-066, AEP-067, AEP-068, AEP-071, AEP-072 | In Progress |
| AEP-044 | AEP-035, AEP-038, AEP-039, AEP-040, AEP-041, AEP-042 | Completed |
| AEP-045 | AEP-016, AEP-017, AEP-029, AEP-040, AEP-042 | Completed |
| AEP-046 | AEP-010, AEP-036, AEP-040, AEP-042, AEP-045 | Completed |
| AEP-047 | AEP-023, AEP-027, AEP-032, AEP-039, AEP-040 | Completed |
| AEP-048 | AEP-028, AEP-034, AEP-037, AEP-040, AEP-047 | Completed |
| AEP-049 | AEP-022, AEP-034, AEP-039, AEP-041, AEP-048 | Completed |
| AEP-050 | AEP-022, AEP-024, AEP-034, AEP-039, AEP-049 | Completed |
| AEP-051 | AEP-016, AEP-017, AEP-026, AEP-031, AEP-033, AEP-040, AEP-045, AEP-048 | Completed |
| AEP-052 | AEP-001, AEP-003, AEP-012, AEP-013, AEP-014, AEP-030, AEP-036, AEP-040, AEP-042 | Completed |
| AEP-053 | AEP-016, AEP-017, AEP-025, AEP-030, AEP-031, AEP-033, AEP-040, AEP-045, AEP-048, AEP-051 | Completed |
| AEP-054 | AEP-015, AEP-016, AEP-017, AEP-029, AEP-030, AEP-036, AEP-039, AEP-040, AEP-045, AEP-053 | Completed |
| AEP-055 | AEP-002, AEP-013, AEP-017, AEP-025, AEP-029, AEP-030, AEP-036, AEP-040, AEP-051, AEP-052, AEP-053, AEP-054 | Completed |
| AEP-056 | AEP-002, AEP-004, AEP-011, AEP-013, AEP-018, AEP-025, AEP-028, AEP-036 | Completed |
| AEP-057 | AEP-004, AEP-008, AEP-010, AEP-013, AEP-017, AEP-039, AEP-051, AEP-056 | Completed |
| AEP-058 | AEP-004, AEP-009, AEP-010, AEP-011, AEP-018, AEP-039, AEP-051, AEP-056 | Not Started |
| AEP-059 | AEP-002, AEP-010, AEP-011, AEP-020, AEP-028, AEP-036, AEP-051, AEP-056 | Completed |
| AEP-060 | AEP-025, AEP-026, AEP-027, AEP-033, AEP-051, AEP-052, AEP-056, AEP-057 | Completed |
| AEP-061 | AEP-052, AEP-055, AEP-057, AEP-060 | Completed |
| AEP-062 | AEP-010, AEP-011, AEP-014, AEP-042, AEP-045, AEP-046, AEP-051, AEP-056, AEP-058 | Completed |
| AEP-063 | AEP-015, AEP-016, AEP-017, AEP-039, AEP-045 | Completed |
| AEP-064 | AEP-007, AEP-010, AEP-013, AEP-017, AEP-024, AEP-025, AEP-028, AEP-038, AEP-041, AEP-056, AEP-058 | Not Started |
| AEP-065 | AEP-019, AEP-020, AEP-024, AEP-027, AEP-028, AEP-041, AEP-051, AEP-056 | Not Started |
| AEP-066 | AEP-002, AEP-013, AEP-017, AEP-018, AEP-020, AEP-025, AEP-026, AEP-029, AEP-030, AEP-031, AEP-033, AEP-036, AEP-039, AEP-040, AEP-051, AEP-053, AEP-054, AEP-055 | Completed |
| AEP-067 | AEP-002, AEP-013, AEP-017, AEP-018, AEP-020, AEP-025, AEP-026, AEP-029, AEP-030, AEP-031, AEP-039, AEP-040, AEP-051, AEP-053, AEP-054, AEP-055, AEP-066 | Completed |
| AEP-068 | AEP-002, AEP-013, AEP-017, AEP-018, AEP-025, AEP-026, AEP-029, AEP-030, AEP-031, AEP-033, AEP-039, AEP-040, AEP-051, AEP-053, AEP-054, AEP-055, AEP-066, AEP-067 | Completed |
| AEP-069 | AEP-003, AEP-004, AEP-015, AEP-016, AEP-017, AEP-018, AEP-039, AEP-045, AEP-046, AEP-062 | Not Started |
| AEP-070 | AEP-016, AEP-017, AEP-029, AEP-045, AEP-053, AEP-054, AEP-069, AEP-046, AEP-062 | Not Started |
| AEP-071 | AEP-002, AEP-004, AEP-008, AEP-010, AEP-011, AEP-018, AEP-036, AEP-040, AEP-056, AEP-058 | In Progress |
| AEP-072 | AEP-025, AEP-027, AEP-029, AEP-030, AEP-040, AEP-052, AEP-055, AEP-056, AEP-066, AEP-068, AEP-057, AEP-085, AEP-086 | Not Started |
| AEP-073 | AEP-004 | Not Started |
| AEP-074 | AEP-018, AEP-073 | Not Started |
| AEP-075 | AEP-010, AEP-011, AEP-039, AEP-073 | Not Started |
| AEP-076 | AEP-022, AEP-024, AEP-034, AEP-049, AEP-066, AEP-073, AEP-074, AEP-075 | Not Started |
| AEP-077 | AEP-047, AEP-073, AEP-074, AEP-075, AEP-076 | Not Started |
| AEP-078 | AEP-077 | Not Started |
| AEP-079 | AEP-038, AEP-041, AEP-073, AEP-074, AEP-075, AEP-077 | Not Started |
| AEP-080 | AEP-038, AEP-041, AEP-073, AEP-074, AEP-075, AEP-077, AEP-079 | Not Started |
| AEP-081 | AEP-002, AEP-012, AEP-014, AEP-042, AEP-046, AEP-052, AEP-056, AEP-057, AEP-062 | Completed |
| AEP-082 | AEP-014, AEP-042, AEP-046, AEP-052, AEP-062, AEP-081 | Completed |
| AEP-083 | AEP-010, AEP-011, AEP-012, AEP-013, AEP-040, AEP-046, AEP-058, AEP-062, AEP-081, AEP-082 | Completed |
| AEP-084 | AEP-056, AEP-057, AEP-062, AEP-081, AEP-082, AEP-083 | Completed |
| AEP-085 | AEP-002, AEP-018, AEP-053, AEP-059, AEP-062, AEP-067, AEP-068 | Completed |
| AEP-086 | AEP-085, AEP-029, AEP-030, AEP-053, AEP-068 | Completed |
| AEP-087 | AEP-016, AEP-017, AEP-039, AEP-063, AEP-085 | Completed |
| AEP-088 | AEP-085, AEP-086, AEP-087, AEP-017, AEP-020, AEP-039, AEP-062 | Not Started |
| AEP-089 | AEP-085, AEP-086, AEP-088, AEP-051, AEP-066, AEP-067, AEP-068 | Not Started |
| AEP-090 | AEP-085, AEP-086, AEP-089, AEP-025, AEP-026, AEP-027, AEP-033, AEP-072 | Not Started |
| AEP-091 | AEP-085, AEP-088, AEP-089, AEP-090, AEP-010, AEP-011, AEP-057, AEP-058, AEP-062, AEP-083, AEP-071 | Not Started |
| AEP-092 | AEP-085, AEP-086, AEP-087, AEP-089, AEP-090, AEP-091 | Not Started |
| AEP-093 | AEP-085, AEP-090, AEP-091, AEP-092, AEP-028, AEP-056, AEP-059, AEP-084 | Not Started |
| AEP-094 | AEP-086, AEP-087, AEP-088, AEP-089, AEP-090, AEP-091, AEP-092, AEP-093, AEP-037, AEP-047 | Not Started |

---

# Phase Tracker

| Phase | Tasks | Status |
| ----- | ----- | ------ |
| Foundation Contracts | AEP-001, AEP-002, AEP-003, AEP-004 | Completed |
| Event And Control | AEP-005, AEP-006, AEP-007, AEP-008 | Completed |
| Workflow Runtime | AEP-009, AEP-010, AEP-011, AEP-012, AEP-013, AEP-014 | Completed |
| Repository Context | AEP-015, AEP-016, AEP-017, AEP-018, AEP-045, AEP-051, AEP-053, AEP-054 | Completed |
| Tool Platform | AEP-019, AEP-020, AEP-021, AEP-022, AEP-023, AEP-024, AEP-049, AEP-050 | Completed |
| Evaluation And Policy | AEP-025, AEP-026, AEP-027, AEP-028, AEP-048 | Completed |
| MVP Workflow | AEP-029, AEP-030, AEP-031, AEP-032, AEP-033, AEP-034, AEP-055, AEP-066, AEP-067, AEP-068, AEP-072 | In Progress |
| Deployment And Observability | AEP-035, AEP-036, AEP-037, AEP-071 | In Progress |
| Repository Integration And Dogfooding | AEP-038, AEP-039, AEP-040, AEP-041, AEP-042, AEP-043, AEP-044, AEP-046, AEP-047, AEP-052 | In Progress |
| Operations And Governance Expansion | AEP-056, AEP-057, AEP-058, AEP-059, AEP-062 | In Progress |
| Evaluation And Experimentation | AEP-060, AEP-061 | Completed |
| Repository Intelligence Expansion | AEP-063, AEP-069, AEP-070 | In Progress |
| Workflow And CI Expansion | AEP-064, AEP-065 | Not Started |
| Distributed Storage And Execution | AEP-073, AEP-074, AEP-075, AEP-076 | Not Started |
| Small-Scale Deployment And Recovery | AEP-077, AEP-078 | Not Started |
| Multi-Repository Registration | AEP-079, AEP-080 | Not Started |
| Model Selection And Routing | AEP-081, AEP-082, AEP-083, AEP-084 | Completed |
| Intent-Grounded Execution And Bounded Adaptation | AEP-085, AEP-086, AEP-087, AEP-088, AEP-089, AEP-090, AEP-091, AEP-092, AEP-093, AEP-094 | In Progress |

---

# Completion Rules

A task may be marked `Completed` only when all acceptance criteria in the task file are satisfied.

A phase may be marked `Completed` only when every task in that phase is completed.
