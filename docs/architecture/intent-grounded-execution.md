# Intent-Grounded Execution And Bounded Adaptation

**Status:** Accepted target design; AEP-085 contracts and AEP-086 opt-in grounded
analysis/planning implemented. Remaining execution boundaries and production
migration are unimplemented.

**Decision:** [ADR-009](../adr/ADR-009-intent-grounded-execution.md).
**Delivery:** AEP-085 through AEP-094 in the [execution plan](../execution-plan.md).

The implemented [version 1.0.0 contract reference](intent-grounded-contracts.md)
defines schemas, canonical identities, immutable storage and binding checks.
The [opt-in planning route](../operations/intent-grounded-planning.md) implements
the analysis/planning boundary. Grants, editing, candidate verification and
follow-up/publication orchestration described below remain target behavior.

## Problem And Current Boundary

Earlier live patches reconstructed files from missing context and deleted unrelated
content. Other runs received complete files and still omitted unrelated sections.
AEP-051, AEP-066, and AEP-067 established editable preimages, localized mutation,
preservation evidence, and server-derived region authority. These remain necessary:
context availability alone is not a safety proof.

The current planning contract also binds criteria to literal insertions. The
failure in workflowexecution-a4bdfc93-3d42-5f39-921f-d811722275aa exposes a gap:
removing obsolete text is a supported document condition, but an empty insertion
list cannot satisfy REQUIRED_INSERTION. Other failures invented DIFF_CHECK_PASSES
obligations or copied issue quotation syntax into planned content. Prompt examples
reduce mistakes but cannot resolve the underlying contract coupling.

This document defines a new versioned mode. Existing schemas, Resources, checks,
and historical evidence remain authoritative until explicit migration. Target
behavior below must not be read as an implemented relaxation of current guards.

## Four Separate Responsibilities

| Responsibility | Authority and evidence |
| --- | --- |
| Intent | Original request, stable requirement IDs, explicit restrictions, interpretation provenance |
| Context | Revision-bound sources, structural relationships, retrieval reasons, omissions |
| Editing authority | Controller-validated scope grant under resolved Policy |
| Verification | Actual postimage/diff, assertions, tests, preservation and review evidence |

An implementation plan proposes a strategy. It is neither an exact prediction of
the patch nor independent permission to modify repository state.

## Immutable Intent And Grounding

Publish an INTENT_CONTRACT GeneratedArtifact linked to the original Event and
request digest. Retain requirement IDs, source locations, objectives, mandatory
or optional status, path restrictions, exact literal requirements, verification
strategy, and unresolved ambiguities. Interpretation cannot overwrite the request
or invent acceptance obligations. Amendments create immutable intent lineage.

Distinguish user-required bytes from examples and Markdown quotation syntax.
A quoted sentence does not authorize inserting its blockquote marker. Use exact
byte assertions only when explicitly required; otherwise use suitable behavioral,
textual, or structural outcomes. Ambiguous intent routes to clarification/review.

Grounded targets identify files, definitions, document sections, or absent files
at a pinned revision. Grounding proves identity and observed content, not that an
edit is necessary or correct. Agents cannot manufacture authoritative evidence.

## Context Discovery And Expansion

The Workflow DAG schedules Tasks. The repository knowledge graph describes
relationships and may contain cycles; it is not the Workflow DAG.

Prefer exact paths/identifiers and structural lookup, then bounded import,
definition, dependency, associated-test, and document relationships. Lexical and
optional semantic retrieval improve candidate recall. Scores and inferred edges
remain advisory. Missing relationships, dynamic imports, reflection, generated
code, and unsupported languages prevent any claim of graph completeness.

Context Builder materializes evidence at one revision/snapshot with complete spans,
digests, selection reasons, relationship kind/confidence, ambiguities, and explicit
budget omissions. Complete editable units are mandatory; omission cannot appear
as complete context. Relevant read-only context is wider than writable scope.

AEP-063 provides Python definitions. AEP-087 implements opt-in
[bounded relationships](repository-relationships.md) over that scanner/provider
boundary, with exact snapshot binding and final selection/omission reports.
AEP-069/AEP-070 remain optional semantic-index/hybrid enhancements. Exact/lexical
retrieval and explicit missing relationships support the first safe implementation;
no graph database or exhaustive multi-language analyzer is required.

Agents may propose typed context or scope requests. The controller validates them
under resolved Resources and Policy, then creates follow-up Tasks with new
ContextPackages. Agents never query repository knowledge directly. Retrieved
neighbors do not become writable without a new explicit grant.

## Proposal And Scope Grant

Plans link requirement IDs to grounded targets, proposed strategy, read-only
context, verification obligations, and risks. They need not prescribe exact
inserted text, operation counts, partitioning, or internal labels. Presence,
absence, replacement, and structural conditions do not require invented insertions.
Many-to-many requirement/assertion coverage retains each requirement identity.

Before editing, the controller validates a grant binding intent/plan digests,
revision, preimage digests, selectors/spans or absent-file identities, operation
classes, Policy references, and required approvals. A plan cannot self-approve.
Hard user restrictions cannot be widened by an Agent or Policy default. Missing
required context and ambiguous targets route to context/review, not guessed grants.

## Candidate Editing And Preservation

Allow bounded insert, replace, and delete operations inside granted units.
Equivalent implementations can use one operation or several. Unified diffs or
other adapters are acceptable only when the server independently derives and
validates canonical changes. Localized edits do not require models to reconstruct
whole files. Whole-file rewrite/deletion requires explicit grants and artifact-bound
approval where Policy requires it; replacement size never creates authority.

Build candidates in isolated checkouts against verified preimages. Independently
derive changed paths/spans and prove bytes outside granted units are preserved
before writes/publication. Inserted Markdown or AST structure cannot enlarge a
grant through boundary movement. Reject stale digests, unsafe paths, ambiguous
anchors, overlap, and scope escape. Retain rejected candidates as non-publishable
evidence. Changes within a grant still need correctness review: unexpected loss of
functions, public interfaces, documentation, or behavior is not automatically safe.
Deletion ratios and change size are review signals, never authority or proof.

## Outcome Verification And Drift

Verify the actual postimage/diff using appropriate text/structural assertions,
syntax/AST checks, tests, and preservation evidence. One replacement can satisfy
both new-text presence and old-text absence. Removing text is not an insertion.
Results bind the exact candidate tree/patch and environment; changed candidates
invalidate earlier verification unless identity establishes equivalence.

Track original requirement -> interpretation -> grounding -> plan -> scope grant
-> actual candidate changes -> assertion/test/review -> publication decision.
Compare IDs, revisions, digests, ownership, and provenance exactly. Do not compare
agent summaries or labels byte-for-byte. Detect omitted requirements, invented
obligations, unexplained changes, unsupported claims, and ungranted scope requests.
Semantic reviewers cite evidence; their opinion is not deterministic proof or
permission to write.

| Per-requirement result | Meaning |
| --- | --- |
| PASS | A supported verifier establishes the requirement for this candidate |
| FAIL | Supported evidence contradicts the requirement |
| UNKNOWN | Evidence is missing/ambiguous or no supported verifier exists |

These are proposed requirement results, not new TaskExecution statuses.
REVIEW_REQUIRED is a proposed routing/policy disposition. UNKNOWN cannot become
PASS or disappear from aggregate acceptance. Passing builds cannot prove unrelated
documentation or behavioral criteria. Verification capability is separate from
whether the proposed implementation can safely be explored in a sandbox.

## Bounded Correction And Workflow Control

Versioned Workflow/Task Resources declare follow-up templates, context limits,
correction/expansion counts, and aggregate invocation/token/time/cost budgets.
Agent outputs are typed proposals, not arbitrary Tasks or retry policies. The
controller instantiates finite, deterministically named Task DAG attempts without
adding back-edges. Agents remain stateless.

Route candidate mismatch to structured feedback and a bounded new attempt when
allowed. Distinguish candidate failure, policy denial, incomplete context, provider
failure, and invalid immutable configuration. Do not automatically retry denials
or disguise configuration errors as model mistakes. Persist attempts and decisions.
Corrections/expansions share the execution ledger and never reset budgets. Duplicate
reconciliation/restart must not duplicate provider dispatch or publication. Resume
follows the persisted frontier; replay has explicit lineage and a separate ledger.
Exhaustion retains evidence and produces a typed terminal or review disposition.

## Publication And Human Review

Hard safety violations block automatic publication. Mandatory FAIL/UNKNOWN,
unresolved intent drift, and required pending review cannot satisfy automatic
acceptance. The default remains fail-closed.

A review-only PR is a separate explicitly enabled action with its own Policy and
artifact-bound approval where required. It must identify unresolved results and
cannot imply merge/deployment authorization. Never implement it by converting
UNKNOWN to PASS or bypassing existing gates. Decisions bind exact intent,
grant/candidate and action digests; changes invalidate approvals. AEP-059 remains
the approval foundation. Hard Policy denials cannot be overridden implicitly.

## Migration And Regression Requirements

AEP-085 provides contracts, AEP-086 provides opt-in analysis/planning and AEP-087
provides bounded structural context. AEP-088 through AEP-093 implement the remaining boundaries; AEP-094
integrates a new pinned production generation and controlled pilot. Preserve legacy
readers/replay and never reinterpret historical REQUIRED_INSERTION plans. Completed
remediation tasks retain their historical completion status.

Regressions cover missing edit inputs, destructive synthesis, complete-context
unrelated deletion, equivalent operation regrouping, noncanonical region labels,
absence with no insertion, quote contamination, invented diff-check obligations,
unsupported verification, stale/mixed context, scope expansion, correction exhaustion,
duplicate dispatch, and approval binding. Measure context recall/omissions,
preservation, false rejection, outcome success, and cost separately. Historical
executions remain immutable. No new capability is claimed before its task completes.
