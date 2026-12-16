# Context Builder

Target evolution: [intent-grounded execution](intent-grounded-execution.md)
separates context relevance, grounded facts, edit grants and outcome verification.
AEP-085 through AEP-094 add bounded context/scope follow-ups. These are planned;
the implemented planning-evidence and insertion contracts below still apply to
legacy/current Resources. The new mode preserves revision/digest checks, complete
editable inputs and server-derived scope without requiring predicted insertion
text or model-authored labels. Context Builder owns retrieval for follow-up Tasks.

AEP-086 implements opt-in `intent-request` and `intent-grounding` context for the
isolated analysis/planning route. The former binds exact issue source anchors;
the latter materializes bounded complete files, document regions, absent files
and Python definitions through existing pinned readers. These elements participate
in normal ContextPackage identity/token accounting, with explicit omissions and
no grant authority. See [planning operations](../operations/intent-grounded-planning.md).
AEP-087 adds the opt-in `repository-relationships` category with strict Task
`relationshipRetrieval` bounds, complete source materialization and persisted
final selection reports. See [bounded relationships](repository-relationships.md).
Grant resolution/follow-up scheduling remains AEP-088/AEP-092 work.

**Project:** AI Agent Engineering Platform (AEP)

**Document:** Context Builder

Python definition evidence is available through the opt-in `python-definitions`
context category and versioned Task `definitionRetrieval` bounds. See
[Python definition indexing](python-definition-index.md) for the implemented
lookup, source materialization, fallback, and inspection contracts. Broader
call-graph and semantic selection elsewhere in this document remains future design.

**Status:** Draft

**Version:** 0.1

---

# 1. Overview

The Context Builder is responsible for constructing the **minimum sufficient context** required to execute a Task.

It is the only subsystem permitted to assemble information from repositories, knowledge bases, artifacts, and external events before invoking an Agent.

Agents never retrieve repository knowledge directly.

If an Agent needs additional repository, documentation, artifact, or workflow-history context, the workflow must create a follow-up Task that receives a new ContextPackage.

The Context Builder does **not** perform reasoning.

It prepares information for reasoning.

---

# 2. Design Goals

The Context Builder should produce context that is:

* Relevant
* Deterministic
* Explainable
* Compact
* Reproducible
* Version-aware
* Policy-compliant

---

# 3. Non-Goals

The Context Builder does not:

* execute workflows
* perform AI reasoning
* modify repositories
* execute tools
* generate code
* optimize prompts

---

# 4. Philosophy

Traditional RAG systems typically follow this pattern:

```text
Question

↓

Embedding Search

↓

Prompt

↓

LLM
```

AEP instead follows:

```text
Task

↓

Task Requirements

↓

Repository Intelligence

↓

Knowledge Selection

↓

Artifact Selection

↓

Policy Resolution

↓

Context Optimization

↓

Context Package

↓

Agent
```

Context is constructed from multiple authoritative sources rather than a single vector search.

---

# 5. Inputs

The Context Builder receives:

## Task

Defines:

* objective
* expected outputs
* required context
* evaluation hooks

---

## WorkflowExecution

Provides:

* repository revision
* triggering event
* execution metadata

---

## Repository Knowledge

Examples:

* AST
* symbols
* dependency graph
* imports
* call graph
* file ownership

---

## KnowledgeBase

Examples:

* architecture
* coding standards
* ADRs
* runbooks
* documentation

---

## Artifacts

Examples:

* implementation plans
* design docs
* review reports
* previous PRs

---

## Event

Examples:

* GitHub Issue
* Pull Request
* Commit
* Review Request

---

## Policies

Defines visibility and restrictions.

---

# 6. Outputs

The Context Builder produces exactly one output.

```
ContextPackage
```

The ContextPackage is immutable.

For `GeneratePatch`, `editable-targets` is a required context category distinct
from relevance-ranked `candidate-files`. After the implementation plan passes
evaluation, the trusted Context Builder reads every normalized `intendedFiles`
path from the revision-bound execution checkout. Each target appears exactly
once, in path order, with its complete UTF-8 preimage, SHA-256 content address,
byte count, token estimate, repository revision, and source provenance.
Editable targets are mandatory budget inputs. An intended path absent at the
bound revision is represented explicitly as an `ABSENT` preimage with empty
content and the SHA-256 digest of empty bytes so a planned file creation remains
possible and is still race-checked before mutation. Unreadable, non-text,
duplicate, stale, or over-budget targets fail before model invocation. No
planned target is silently pruned.

It contains:

* selected information
* provenance
* metadata
* token accounting

The runtime validates the ContextPackage before invoking an Agent.

---

# 7. Context Construction Pipeline

```text
Task

↓

Understand Objective

↓

Resolve Required Context

↓

Retrieve Candidates

↓

Rank Candidates

↓

Validate

↓

Optimize

↓

Assemble ContextPackage
```

Every stage is deterministic.

---

# 8. Repository Intelligence

Repository Intelligence is the primary source of context.

The Context Builder prefers structured knowledge over semantic search.

Typical retrieval order:

1. Repository graph
2. Symbols
3. AST
4. Dependency graph
5. Documentation
6. Embeddings

Embeddings are the final fallback.

---

# 9. Retrieval Sources

The Context Builder retrieves information from multiple providers.

## Repository

* source files
* AST
* symbols
* tests
* dependencies

Repository retrieval is available to the Context Builder, not directly to Agents.

---

## Documentation

* README
* ADR
* design docs
* markdown

---

## Generated Artifacts

* plans
* PR reviews
* architecture proposals

---

## Workflow History

Only when explicitly requested by the Task.

Workflow history should never dominate repository knowledge.

---

## External Events

GitHub

* Issues
* PRs
* Reviews
* Commits

---

# 10. Context Resolution Strategy

The Context Builder resolves context in layers.

```text
Task

↓

Mandatory Context

↓

Repository Context

↓

Knowledge Context

↓

Artifact Context

↓

Event Context

↓

Optional Context
```

Mandatory context is never removed.

Optional context may be discarded if budget limits are exceeded.

---

# 11. Ranking

Retrieved candidates are ranked using multiple signals.

Examples include:

Repository

* dependency distance
* symbol references
* import graph

Documentation

* explicit references
* section relevance
* recency

Artifacts

* workflow relationship
* originating Task
* repository revision

Semantic

* embedding similarity
* keyword overlap

Ranking is deterministic.

No LLM is required.

---

# 12. Context Optimization

The objective is not to maximize context.

The objective is to maximize useful information per token.

Optimization strategies include:

* deduplication
* section extraction
* symbol selection
* dependency pruning
* document compression
* artifact summarization

Compression should preserve provenance.

---

# 13. Token Budget

Every cognitive Task defines `spec.inputContextTokenBudget` as a positive
integer no greater than 1,000,000. `spec.optionalContext` declares the
lower-priority categories that may be pruned. These fields are immutable Task
configuration; the Task schema requires the budget whenever `agentRef` is
present, and callers do not choose a handler-local budget.

Example:

```text
32K tokens
```

Budget allocation might be:

| Source     | Budget |
| ---------- | -----: |
| Repository |    50% |
| Knowledge  |    20% |
| Artifacts  |    15% |
| Event      |    10% |
| Policies   |     5% |

Budgets are configurable by Task and are independent of
`Model.spec.tokenLimit`, which limits model output, and independent of
Workflow, Task, and Agent execution budgets, which aggregate invocations,
provider input/output tokens, elapsed time, and optional monetary cost. The
Context Builder neither charges nor enforces execution budgets. The deterministic
provider-neutral estimate remains canonical UTF-8 JSON bytes divided by four;
provider tokenizers do not participate in selection.

---

# 14. Provenance

Every context element records its origin.

Example:

```text
Repository

↓

src/auth/user_service.py

↓

Class UserService

↓

Method authenticate()

↓

Commit 8f3b6e2
```

Or:

```text
ADR-004

↓

Section 3.2

↓

Architecture Decision
```

Every generated output can therefore explain where supporting information originated.

---

# 15. Validation

Before publishing a ContextPackage the Context Builder validates:

* schema
* provenance
* duplicate detection
* policy compliance
* token limits
* required context completeness

Invalid ContextPackages are rejected.

---

# 16. Caching

Context construction is deterministic.

Equivalent requests should reuse previous work where possible.

Examples:

* repository graph
* parsed AST
* dependency graph
* symbol index
* document summaries

Caching should occur below the Context Builder API.

The API itself remains deterministic.

---

# 17. Observability

Every ContextPackage records:

* retrieval time
* retrieval sources
* discarded candidates
* ranking scores
* token allocation
* compression ratio
* provenance completeness

This enables debugging and future optimization.

---

# 18. Future Enhancements

The architecture intentionally separates retrieval from optimization.

Future capabilities may include:

* repository-wide semantic search
* graph traversal heuristics
* personalized knowledge
* cross-repository retrieval
* learned ranking models
* adaptive token budgeting
* retrieval evaluation

These enhancements should not require changes to the ContextPackage interface.

---

# 19. Design Principles

## Structured Before Semantic

Prefer explicit repository structure over embeddings.

---

## Deterministic Retrieval

The same inputs should produce equivalent ContextPackages.

---

## Explainable Context

Every included element must have provenance.

---

## Minimum Sufficient Context

More context is not necessarily better.

The objective is to maximize relevance per token.

---

## Separation of Concerns

The Context Builder assembles knowledge.

Agents consume knowledge.

The runtime orchestrates execution.

No component should assume another's responsibility.

---

# 20. Summary

The Context Builder is the knowledge assembly engine of AEP.

It transforms Tasks and repository state into immutable ContextPackages by combining structured repository intelligence, knowledge bases, artifacts, policies, and events through a deterministic retrieval and optimization pipeline.

By treating context construction as a first-class subsystem rather than a helper function, AEP ensures that every Agent operates on compact, explainable, reproducible, and authoritative information, independent of the underlying LLM.

---

# 21. MVP Implementation Contract

The MVP implementation is `aep.context_builder.ContextBuilder`. Callers supply
an explicit Task Resource, its TaskExecution and WorkflowExecution, the
normalized Event when applicable, explicitly versioned KnowledgeBase and
Policy Resources, prior producer TaskExecution identifiers, and a deterministic
creation timestamp. The builder consumes `inputContextTokenBudget` and
`optionalContext` from the Task. A direct caller override is accepted only
when it exactly matches the declared value.

Repository elements are obtained only through the Repository Knowledge query
API. Prior GeneratedArtifacts and their verified content are obtained only
through the GeneratedArtifact store. The builder rejects mismatched revisions,
execution relationships, floating or unsupported context requirements, and
missing mandatory context. Supplied KnowledgeBase and Policy Resources must
exactly match the immutable references declared by the Task. Repository query
results must match both the WorkflowExecution repository revision and its
bound knowledge-graph version. Prior artifacts must come from successful
dependency TaskExecutions in the same WorkflowExecution and trace, and artifact
elements retain the producer TaskExecution in their provenance. Normalized
Event input must match `WorkflowExecution.eventId` and its immutable Event
reference; the MVP `github.issue.created` payload is validated before its issue
context can enter a package. Event input without a WorkflowExecution binding is
rejected.

Candidate-file retrieval applies issue-derived search terms and a hard limit
of 20 results. Repository inventory is a stable path-ordered sample limited to
20 results, so it can still serve Tasks that require structural context even
when issue terms match no path. Documentation retrieval applies issue terms
and is limited to 8 results. Every KnowledgeBase source has an explicit
positive `limit` in the self-hosting bundle; the builder applies its search
terms and falls back to a bound of 8 for older valid Resources. No
self-hosting AnalyzeIssue query uses an unbounded limit.

The same repository identity is a repository revision, knowledge snapshot,
path, and optional line/symbol slice. Identities selected through multiple
categories are emitted once before token accounting. The survivor retains all
sorted `selectionReasons`, traversal paths, Resource references, and immutable
revision/snapshot provenance. Optional duplicate metadata is merged only when
its incremental token cost fits; otherwise the mandatory representation stays
unchanged and the optional contribution is recorded as discarded.

Mandatory elements are assembled before optional candidates. Optional
candidates are selected in stable provider order while budget remains and are
otherwise recorded as discarded with a `TOKEN_BUDGET` reason. Mandatory
elements are never truncated; if they exceed the budget, construction fails.
The package records the estimator algorithm, selected and discarded context,
safe per-category element/token counts, element estimates, aggregate token
estimate, and provenance. This operational evidence contains counts and
reasons rather than issue bodies, source bodies, prompts, or credentials. Its
identifier is derived from canonical construction inputs, and the returned
value is recursively immutable.

## Planning Evidence

Candidate-file results are discovery hints, not mutation authority. A prior
evaluated issue analysis supplies bounded path predicates under the planning
Task's `PRIOR_ISSUE_ANALYSIS` contract (`STATUS_EQUALS`,
`TEXT_PRESENT`, or `TEXT_ABSENT`). Before such output becomes authoritative,
the Context Builder must materialize only the selected UTF-8 target or
slice at the WorkflowExecution revision and record its digest, source,
selected field/range, predicate result, and deterministic selection identity.
Ambiguous fields, binary or oversized content, stale revisions, duplicate
paths, and unsupported semantic predicates fail closed or remain explicitly
unsupported. Planner-returned evidence must match the independently trusted
record byte-for-byte by selection identity; its shape alone is insufficient.
Exact paths are looked up directly. Prefix scopes are enumerated independently
of relevance ranking and carry a mandatory `maxPaths`; exceeding it fails
closed instead of silently truncating. An exact path absent from the bound
repository snapshot produces content-addressed empty-preimage evidence, allowing
a `TEXT_ABSENT` precondition to authorize a planned creation without inventing
an existing repository result. Historical declaration `maxBytes` values are
diagnostic hints and never enforce runtime safety. The versioned Task's
`planningEvidenceInspection` supplies per-file, aggregate, and structured-status
scan ceilings. The reader preflights file kind and immutable size before body
allocation. `STATUS_EQUALS` uses structured-field evidence; text predicates
require a proven-complete scan, so an incomplete prefix cannot prove absence or
emit `NO_MATCH`. Evidence binds revision, path, complete size, and SHA-256 while
serializing no source text. Inspected source bytes do not count as model tokens;
only serialized body-free evidence does.

Every repository reader used for planning evidence implements the typed
inspection interface; legacy whole-file callables are rejected. Structured
status matching retains no body beyond `statusFieldScanBytes`, but the reader
continues parsing leading metadata across the complete stream to detect later
ambiguity while validating UTF-8 and computing complete blob identity. The
ceiling bounds each retained unterminated metadata line; exceeding it fails
closed without retaining the remainder, while newline-delimited blank metadata
can still be streamed to detect later ambiguity. Streamed metadata recognizes
LF, CRLF (including a delimiter split across chunks), and CR-only boundaries.
Complete and region-scoped status scans use those same boundaries exclusively.
Complete
scans recheck their ceiling before every buffer extension,
derive structured fields from their retained complete content when predicates
are mixed, and reject unsafe exact or prefix paths before repository lookup.
Aggregate-limit failures carry the same safe structured metadata as reader
failures. Multiple predicates use conjunction: all preconditions must match for
a required change. Planning-time no-change is
valid only when the precondition does not match and every requested
postcondition already matches; all other states remain unsupported.
Agents receive immutable evidence and never query the repository provider.

Evaluator-owned requirements are a separate typed AnalyzeIssue output, not
null-region document predicates. The current approved pair is
`PATCH_EVALUATION` / `DIFF_CHECK_PASSES`; it carries a bounded path, acceptance
criterion, and selection reason, and becomes `EVALUATOR_ONLY` planning evidence
with the owner and requirement identifier persisted. It never supplies a
localized mutation span or requires a source-body scan; Context Builder records
its typed identity directly for the named evaluator. AnalyzeIssue rejects any null-region document
predicate, arbitrary owner, requirement identifier, or use of `STATUS_EQUALS`
to represent a formatter, build, test, or patch outcome before Context Builder
inspects repository content.

`STATUS_EQUALS` binds only the unique leading structured Status field. Blank
lines containing only Markdown spaces or tabs and one initial level-one document
title with nonempty content may precede it; the title uses only Markdown space
or tab separators, not arbitrary Unicode whitespace. Later
headings,
narrative, example, whitespace-only values, and historical mentions are not
status evidence. A status-prefixed line with no non-whitespace value fails as
`STATUS_FIELD_MALFORMED`, distinct from a missing field, in both complete and
streamed readers. For a selected Markdown section, its heading is the structural
boundary rather than body content, so an immediately nested Status field is
leading at any supported heading level. Planning predicates
may also declare a uniquely selected `MARKDOWN_SECTION` or `MARKDOWN_FENCE` by
name. Missing, duplicate, malformed, or unsupported regions fail closed, and
all matching and insertion evidence is evaluated only inside that region. The
body-free record retains its region identity, match count, completeness, and
selection identity. Markdown ATX section names strip a trailing hash sequence
only when whitespace-delimited as closing syntax; a literal trailing hash
remains part of the section name. Empty headings remain structural boundaries
even though they cannot be selected by a nonempty name. Fenced-region predicates
evaluate only the
content between delimiters; the opener and info string contribute identity but
cannot satisfy text predicates. Tilde-fence info strings may contain backticks;
the backtick restriction applies only to backtick fence openers, and closing
fences permit only spaces or tabs after their delimiters. Whitespace-only region
names are malformed rather than missing. ATX-like lines
inside every CommonMark raw HTML block form, including generic block tags,
processing instructions, declarations, comments, and CDATA, are not Markdown
section headings. A single acceptance criterion binds zero, one, or many
canonical `{path, value}` entries through `requiredInsertions`; shared entries
remain bound to every criterion they support, are deduplicated in the canonical
collection, and are owned deterministically by lexical criterion order, while
unsupported criteria bind none. Reconciliation and planning-time no-change
proofs require a distinct non-overlapping occurrence for every canonical value,
using the same logical-line boundary matcher as Patch Evaluation. Newline style
and a terminal newline are normalized transport details; indentation and line
boundaries are not. Thus a structural tree is represented either as one exact
multiline block or as exact line-qualified values, and an embedded token or an
unindented token inside an indented line cannot satisfy it. A longer insertion
cannot prove a shorter overlapping insertion. The
evaluated issue analysis records stable criterion IDs and the independent
expected set for every criterion in `acceptanceCriterionInsertions`; each
planner classification carries the same `criterionId` alongside descriptive
text, and `unsupportedAcceptanceCriteria` contains those IDs rather than
natural-language text. Planner validation requires each classification to match that set exactly, so
aggregate coverage cannot hide reassigned or partial bindings. AnalyzeIssue
validates exact criterion-map coverage before publishing its artifact, and the
Planner cross-field check runs inside invocation output validation before a
successful AgentInvocation can be persisted.
Every canonical insertion path must also have trusted planning evidence and
therefore belong to the authoritative path set before planner success.
Each trusted scope records the criterion, predicate, postcondition, and their
individual results. An `UNSUPPORTED` criterion with expected insertions
requires unsupported evidence bound to that same criterion and path; supported
evidence for a different criterion cannot be discarded by classification
alone. Symmetrically, a `REQUIRED_INSERTION` criterion is rejected only when
its own bound evidence for an expected insertion path is unsupported. An
unrelated unsupported semantic predicate in the same path or scope never
poisons its supported mutation authority. A required insertion also needs a
positive matched predicate bound to its own criterion ID and path; the absence
of an unsupported result or evidence for a sibling criterion cannot authorize it.

The checkout-bound implementation reads `revision:path` through Git rather
than trusting mutable worktree bytes. It verifies exact-path absence against the
same tree and classifies symlinks or other non-regular Git entries instead of
manufacturing empty-preimage evidence for them. The probe distinguishes absent,
regular, and non-regular entries: regular exact targets omitted by inventory
filters are inspected from Git normally.
When that probe discovers an inventory-omitted regular target, its evidence
replaces the provisional absence identifier with revision-, path-, and
blob-digest-bound Git provenance. Persisted TaskExecution inspection failures
accept only the bounded diagnostic fields defined by the runtime schema;
executor-supplied bodies or arbitrary detail keys are rejected before durable
evidence is written. Paths exceeding the diagnostic text bound are represented
by a deterministic SHA-256 identifier before failure metadata is attached.
GeneratePatch applies the editable-target byte ceiling derived from the trusted
Task token budget to target loading, late no-change predicate checks, and both
postcondition and insertion reconciliation proofs.


# Hybrid Candidate Context

AEP-069 implements the local semantic index and bounded vector-query primitive
behind the repository knowledge API; see
[semantic index operations](../operations/semantic-repository-index.md).
Opt-in Task policies now have an injected hybrid Context Builder integration;
see [hybrid context retrieval](hybrid-context-retrieval.md) for the implemented
API and remaining acceptance verification. Index builds remain explicit operator
actions. Low-level vector queries do not embed text; the platform-owned hybrid
retriever authorizes and accounts query embeddings before using that boundary.
Agents receive no direct semantic-query capability.

For early issue analysis, Context Builder may materialize candidate repository
context from a deterministic hybrid query supplied by the repository knowledge
layer. The query can combine lexical and semantic result sets only when both are
bound to the WorkflowExecution's exact repository revision and exact bound
knowledge-snapshot identity (version, producer, and configuration digest).
Different snapshots for the same commit are rejected before fusion.

Context Builder does not interpret vector similarity as repository truth. It
applies configured candidate-count and byte/token bounds, deduplicates canonical
source identities, and records component ranks, fused rank, retrieval mode, and
degraded-mode provenance in the resulting ContextPackage. If semantic retrieval
is unavailable, any lexical-only fallback must be explicitly configured and
recorded rather than silently changing retrieval semantics.

Hybrid candidates are inputs to AnalyzeIssue or a future explicit discovery
Task. They cannot directly populate planning predicates, planning-evidence
truth values, implementation-plan `intendedFiles`, editable targets, or Tool
write permissions. Those remain progressively stronger downstream contracts
based on exact revision-bound evidence.
