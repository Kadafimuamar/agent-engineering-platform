# ADR-009: Intent-Grounded Execution With Bounded Adaptation

**Status:** Accepted

**Implementation Status:** AEP-085 provides versioned evidence contracts and
AEP-086 provides opt-in grounded analysis/planning. AEP-087 provides bounded
static relationship context. AEP-088 through AEP-094 remain
Not Started; the production Resource route is unchanged.

## Context

Missing edit inputs caused destructive full-file synthesis. Complete context also
failed to prevent unrelated deletion. AEP-051, AEP-066, and AEP-067 established
preimages, localized mutation, preservation, and server-derived scope protections.
Later failures expose a separate gap: literal insertion classifications bind user
outcomes to one predicted implementation and cannot represent supported absence
conditions without artificial insertion bindings. Prompt changes alone are insufficient.

Repository Intelligence proposes structural lookup before optional semantic retrieval.
Its first bounded Python relationships are available through an opt-in analyzer;
the broader graph remains future work. Neither scores nor graph edges prove
correctness or grant mutation authority.

## Decision

Adopt the [intent-grounded execution architecture](../architecture/intent-grounded-execution.md).
Separate immutable intent, context evidence, controller-issued scope, and actual
candidate verification. Plans propose strategies without dictating operation counts
or literal text except where explicitly required by the request.

Allow general bounded edits within grants and verify aggregate postimages, actual
diffs, preservation, and requirement outcomes. Keep revision/digest/provenance,
capability, scope, and publication checks strict. Stable identity is exact;
natural-language summaries and model implementation decomposition are not equality
contracts. UNKNOWN remains distinct from PASS and FAIL, with explicit review routing.

Use bounded controller-owned context/scope/correction follow-ups under versioned
Resources and shared execution budgets. Agents cannot browse knowledge, schedule
arbitrary Tasks, reset budgets, or approve their own grants. Review-only publication
is a separately governed action, not a fabricated PASS.

## Consequences And Compatibility

Versioned contracts precede handler changes. Historical artifacts retain their
original interpretation. New production Resources require deterministic end-to-end
regression and promotion gates. Semantic assessment has residual uncertainty and
may need human review. Relationship extraction is bounded and incomplete; semantic
indexing is optional for the first implementation.

This decision supersedes insertion-only and model-label equality as target-design
requirements for the new mode. It does not disable current implemented checks or
supersede ADR-004 deployment immutability, ADR-005 controller governance, or AEP-059
artifact-bound approvals. Existing completed tasks remain completed.

## Alternatives Considered

* Relax all mismatches: loses scope, provenance, and preservation guarantees.
* Add more literal operation categories: continues coupling intent to predicted edits.
* Rely solely on context, graph retrieval, tests, or LLM review: each supplies partial
  evidence; none independently establishes safe authorized effects.
* Give Agents unrestricted retrieval/retry loops: breaks bounded context, deterministic
  execution, cost controls, and publication governance.

## Delivery

The [execution plan](../execution-plan.md) tracks AEP-085 through AEP-094.
