# AEP-085: Define Intent-Grounded Execution Contracts

**Status:** Completed

## Context

Criterion insertion maps cannot represent supported non-insertion outcomes without constraining an implementation. Define the new mode before weakening any legacy guard.

## Deliverable

Versioned schemas and deterministic fixtures for intent artifacts, grounded references, scope grants, candidate identities, requirement results, feedback and follow-up proposals. These are runtime evidence/GeneratedArtifacts, not declarative Artifact Resources.

## Dependencies

* [AEP-002](AEP-002-define-runtime-object-schemas.md)
* [AEP-018](AEP-018-implement-generatedartifact-store.md)
* [AEP-053](AEP-053-bind-planning-decisions-to-exact-repository-evidence.md)
* [AEP-059](AEP-059-implement-artifact-bound-human-approval-gates.md)
* [AEP-062](AEP-062-add-first-class-execution-budgets.md)
* [AEP-067](AEP-067-derive-trusted-region-authorization-server-side.md)
* [AEP-068](AEP-068-support-multi-scope-planning-evidence.md)

## Acceptance Criteria

* Bind original Event/request digest, criterion IDs and source provenance, mandatory/optional flags, interpretations, explicit constraints, exact literals versus examples, ambiguity and immutable amendments.
* Separate context relevance, grounded facts, plan proposals, grant authority, candidate changes and verification. Define many-to-many criterion/assertion coverage without mandatory insertion bindings.
* Define PASS/FAIL/UNKNOWN requirement results and REVIEW_REQUIRED routing separately from existing runtime status enums; missing evidence cannot be represented as PASS.
* Bind grants and approval/publication decisions to intent, revision, preimage, candidate/action digests and resolved Policy; Agents cannot issue their own grants.
* Specify bounded typed candidate/context/scope/clarification responses, feedback reasons and configured attempt limits; define schema compatibility, migration and legacy replay explicitly.
* Fixtures cover absence without insertion, one replacement satisfying several outcomes, ambiguity, unsupported verification, issue quote syntax, stale bindings and rejected privilege escalation.

## Required Tests

Validate positive/negative schema fixtures, deterministic canonical identities, unknown fields, cross-execution ownership and immutable historical-version reads. No handler switch or production Resource promotion in this task.

## Scope And Compatibility

Implement only this boundary of ADR-009. Keep current production behavior until
an explicitly versioned route enables the new contracts. Preserve historical
runtime objects and legacy schema interpretation. No Artifact becomes a
Resource; Agents do not retrieve knowledge or control scheduling. Update affected
schemas, fixtures, curated sources, architecture, runbooks and task status with
implementation. Do not claim an unimplemented graph, verifier or live pilot.

## Design References

* [Intent-grounded execution](../architecture/intent-grounded-execution.md)
* [ADR-009](../adr/ADR-009-intent-grounded-execution.md)
* [Execution plan](../execution-plan.md)

## Implementation

Version `1.0.0` payload schemas under `schemas/runtime/intent-grounded/v1/`
define ten evidence families: intent, grounding, outcome proposals, grants,
candidates, verification evidence, requirement results, feedback, follow-up
proposals and decision bindings. The existing GeneratedArtifact envelope accepts
their new artifact types; no declarative Artifact Resource or runtime lifecycle
status was added.

`src/aep/intent_contracts.py` provides explicit schema selection, canonical UTF-8
SHA-256 identities, trusted ownership/issuer/Policy checks, immutable artifact
publication and exact historical reads. It checks reference roles, request and
revision bindings, complete criterion/assertion coverage, declared grant scope,
candidate/environment-bound evidence, UNKNOWN/review routing, action/approval
digests and configured attempt lineage/ceilings. Verifier capabilities default
to empty. This is a contract validator, not an edit applier, verifier, approval
resolver, scheduler or publication controller.

Deterministic fixtures and `tests/test_intent_contracts.py` cover deletion without
insertion, shared outcomes, issue quote syntax, ambiguity, unsupported
verification, schema failures, stale/mixed/cross-execution bindings, privilege
escalation, canonical bytes, attempt limits, immutable amendments and historical
reads. The [contract reference](../architecture/intent-grounded-contracts.md)
specifies exact version dispatch and migration/legacy replay requirements.

README, ADR-009, architecture and operator guidance distinguish these opt-in
contracts from the unchanged production route. Existing curated KnowledgeBase
source paths already include the changed maintained documents, schemas, source
and tests, so no production Resource update or derived-snapshot edit is needed.

Validation commands:

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_intent_contracts.py tests/test_generated_artifact_store.py tests/test_approval.py tests/test_planning_evidence.py tests/test_schema_evaluation.py -q
.\.venv\Scripts\python.exe -m pytest -q
git diff --check
```

Validation on CPython 3.12.1 after PR review fixes: the full suite passed
(1,773 passed, 4 skipped), and the focused contract set passed (80 tests).
Documentation links, README and all 94 task statuses/counts, and
`git diff --check` passed.
No validation-image inputs changed, so the Docker image gate is not required.

PR #147 review regressions cover multiple operation classes in one file with
consistent full-file digests and per-operation scope checks; FAIL aggregation
that retains passing/unknown evidence but requires an applicable contradiction;
verification-subject feedback and follow-ups bound through the candidate's
intent; readable 100-attempt history with uncached depth limits intact; and raw
report provenance revision conflicts while preserving optional legacy fields.
README Current Status now agrees with the completed task and execution plan.

AEP-086 now implements opt-in grounded analysis/planning and AEP-087 adds bounded
static relationships. Remaining grant/edit/verifier behavior, live pilots and
production Resource promotion remain assigned to AEP-088 through AEP-094.
