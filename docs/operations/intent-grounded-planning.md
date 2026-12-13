# Opt-In Intent Analysis And Outcome Planning

AEP-086 implements AnalyzeIssue and BuildImplementationPlan for
`Task.spec.executionContract: intent-grounded/v1`. The shipped `.ai/` bundle
continues to use the legacy route. There is no production Resource promotion,
new grant controller, candidate verifier, correction loop or live pilot here.

## Select The Route Explicitly

Use a pinned two-Task Workflow: AnalyzeIssue followed by BuildImplementationPlan.
Both Tasks must select the same execution contract. DAG resolution rejects mixed
legacy/new routes, extra Tasks and downstream patch/publication consumers before
execution. These restrictions can be extended by the later ADR-009 tasks when
their corresponding boundaries exist. Missing selectors preserve legacy behavior;
unknown selectors are rejected by the Resource schema.

The [credential-free fixture](../../fixtures/intent-planning/README.md) defines a
complete separate Workspace/Workflow/Task/Agent/Prompt/Model/Evaluation graph.
Its Task, Agent, Prompt and Evaluation references use explicit `2.0.0` versions.
The example Model is a local fixture, not a live provider configuration.

An optional `repository-relationships` category can add bounded read-only
neighbors to either Task under a newly versioned `relationshipRetrieval`
configuration. The runtime derives scanner source roots from those exact Tasks;
all consumers must agree on the snapshot configuration. The
[relationship guide](../architecture/repository-relationships.md) describes
supported resolution, budgets, fallback and safe/unsafe inspection of
`selection.relationshipRetrieval`. The
[separate fixture generation](../../fixtures/repository-relationships/README.md)
proves that helper/test/document context does not widen exact grounding, allowed
paths or assertions, and that rebuilt replay retains its input identity.

Each new-mode Task declares `intentPlanning`:

```json
{
  "maxTargets": 16,
  "maxFileBytes": 65536,
  "maxTotalBytes": 262144,
  "constraints": {
    "allowedPaths": null,
    "forbiddenPaths": [],
    "forbiddenOperations": []
  },
  "attemptLimits": {
    "candidate": 0,
    "context": 2,
    "scope": 2,
    "clarification": 2,
    "total": 4
  }
}
```

Target limits are at most 128; complete-file inspection is at most 262,144 bytes
per file and 1,048,576 bytes in aggregate. Repeated units in one file share one
inspection charge. There is no truncation of a selected unit. ContextPackage
token limits and the existing execution-budget ledger remain independently
enforced. The two Tasks must use the same configured restrictions.

AnalyzeIssue requires `intent-request` context. Planning requires `intent-request`,
`intent-grounding` and `prior-artifacts`. The Task outputs, Agent outputSchema and
schema Evaluation inputSchema must match the versioned proposal schemas returned
by `aep.intent_planning.proposal_schema`. Their provider-facing forms use only
supported structured-output keywords and local references.

## Source-Bound Analysis

Context Builder derives immutable source anchors from every nonblank body line,
or title lines when the body is empty/null. The request digest covers canonical
JSON containing the original issue title and body, preserving null, Unicode and
line endings. Locations explicitly use character offsets in the named issue
field. Source IDs bind the complete request and source location; criterion IDs
replace the source ID's `source-` prefix with `criterion-`.

The fixed v1 request bound is 524,288 serialized UTF-8 bytes, at most 128 source
units and 4,096 characters per unit. Oversized requests fail explicitly. Model
responses must account for each source ID exactly once as objective, requirement,
example, context or ambiguity. Objectives/requirements/ambiguities produce
criteria; examples and context remain in the assessment audit. Mandatory status
defaults to true; an explicit source `Optional` prefix marks an optional criterion.
Agents cannot supply execution identity, provenance, grants or final results.

The controller retains raw source quotes and verifies exact-literal declarations
against an explicit `exact`, `exactly`, `verbatim` or `literal` source marker and
matching source bytes. A nonliteral issue blockquote marker cannot become required
content. Text conditions must cite text present in the original request; a
condition inferred only from an example/context remains ambiguous.

Recognized
backtick-delimited remove/delete/exclude/omit and add/include/show/contain/display/
insert/retain/keep commands, negated inclusion commands and `replace ... with ...`
forms also bind text polarity. A condition reversing those explicit forms retains
an ambiguity and REVIEW_REQUIRED routing. This bounded check does not parse
arbitrary natural-language polarity. Leading whitespace is accepted consistently
when recognizing restriction lines, including paths containing imperative words.
Recognized imperative terms (`must`, `shall`, `remove`, `replace`, `add`, `ensure`) cannot
be silently classified as context outside a quotation or restriction. Diff-check
obligations require the source command; build/test obligations require corresponding
source language. A diff-check assertion cannot replace another criterion's
content or behavioral outcome.

Supported explicit restriction syntax includes `Only modify` and `Do not modify`
followed by backtick-delimited exact paths, and `Do not delete files.`. Restrictions
intersect configured allowlists and accumulate denials; they never widen them.
Other restrictive language remains an explicit unresolved ambiguity requiring review.

These checks do not prove semantic completeness of arbitrary natural language.
Source accounting, typed obligations and exact provenance are deterministic;
general interpretation remains cognitive. Preserve uncertainty instead of claiming
that model paraphrases are deterministic proof. A request with no actionable
criterion is rejected, rather than manufacturing a requirement to satisfy a schema.
After all outcomes are processed, ambiguity reasons are deduplicated in their
first-occurrence order. Several example-derived replacement conditions can share
one uncertainty reason and retain REVIEW_REQUIRED routing.
When model and controller reasons together exceed the v1 criterion limit of 16,
the criterion retains its first 15 unique reasons and a bounded overflow summary.
The assessment retains every original source line (including individual unresolved
restrictions) and unmodified model interpretation/ambiguity list. Overflow therefore
requires review without invalidating the intent or discarding its audit evidence.

## Grounding And Plans

The Planner consumes exactly one successful, correlated new-mode analysis producer.
Its immutable assessment and intent must match the request, execution, revision,
attached invocation/Evaluation evidence and complete criterion coverage. Foreign,
stale, legacy or unattached evidence is rejected before Planner dispatch.

Context Builder resolves proposed exact files, absent files, Markdown sections/
fences and qualified Python definitions through the repository knowledge provider
and revision-pinned reader. It checks snapshot/provenance, complete blob digests,
source digests and byte bounds, then derives UTF-8 byte spans server-side.
Definition support requires a unique indexed definition in a bounded complete
UTF-8 source blob, including UTF-8 with BOM. Definition source hashing follows the
indexer's decoding convention, excluding the BOM, while the complete preimage
digest still includes it. Byte spans refer to the original blob: a first-line
definition starts after the BOM, and later definitions retain all preceding byte
offsets. LF and CRLF remain distinct bytes. Broader language/large-file relationship
discovery remains future work. Relevance is read-only information and never write
authority.

Missing/ambiguous/oversized units produce explicit omissions. A stale snapshot,
reader revision or digest fails closed. The Planner receives materialized units
and omissions inside its immutable, budgeted ContextPackage. Agents do not access
the reader or query knowledge directly.

An OUTCOME_PLAN covers every retained criterion, declared outcome and required
target. Completeness tracks outcome indexes and target IDs separately per
criterion, so assertions may collectively cover the obligations, including
distinct outcomes distributed across distinct targets. Omission of an available
required target fails evaluation before authoritative plan publication.
Assertion and target identities are exact; prose interpretation and strategy may
be paraphrased. One assertion may cover several criteria, and one criterion may
require several assertions. Replacement can use presence plus absence without
predicting an edit operation or partition. Exact-byte conditions are enforced only
for explicit literal requirements. Known structural condition identifiers are
FILE_EXISTS, FILE_ABSENT, MARKDOWN_SECTION_EXISTS and DEFINITION_EXISTS; their
grounded unit classes and condition identities remain explicit. Other structural
or behavioral objectives retain unsupported verification.

When complete grounding is unavailable, no partial authoritative plan or invented
target is published. The intent, available grounding and assessment survive, and
the Agent may propose clarification or more context. When targets are grounded but
verification/interpretation remains uncertain, a plan may still be published with
explicit review routing. Plans never issue grants or claim a candidate passed.

## Assessments And Requests

`schemas/runtime/intent-planning/v1/` adds strict version `1.0.0` proposal and
PLANNING_ASSESSMENT payload schemas. Assessments are EVALUATION_REPORT
GeneratedArtifacts, separate from AEP-085's candidate-bound REQUIREMENT_RESULTS.
The existing intent-grounded v1 schemas and historical readers remain unchanged.

Every pre-candidate criterion has satisfaction `UNKNOWN`. Planning capability is
reported separately as TEXT_CONDITION, GROUNDED_STRUCTURE, UNSUPPORTED, AMBIGUOUS
or UNGROUNDED. No postimage verifier is enabled by this task.

Capability is checked for each outcome before aggregation per criterion. Supported
text and structural outcomes can share a criterion and retain readiness; its
aggregate capability is GROUNDED_STRUCTURE when any supported structural outcome
is present, or TEXT_CONDITION for text-only outcomes. Any unsupported outcome
requires review. Ambiguity and missing grounding retain their existing priority,
and satisfaction remains UNKNOWN in every case.

* READY_FOR_SCOPE: a complete proposal can be considered by the future scope
  controller; this is neither acceptance nor permission to edit.
* REVIEW_REQUIRED: unresolved interpretation/restrictions or unsupported
  verification needs review, while safe planning may have completed.
* CONTEXT_REQUIRED: required targets could not be fully grounded.

A successful Task means analysis/planning completed and evidence was published,
including review/context dispositions. It does not mean user requirements passed.
There is no new TaskExecution status, approval wait or automatic clarification
resumption. AEP-091/AEP-093 own subsequent orchestration and inspection/publication.

Context/scope/clarification requests become bounded AEP-085 FOLLOWUP_PROPOSAL
artifacts. The controller supplies intent/context references, configuration refs,
attempt ceilings and a stable label for the existing WorkflowExecution budget
ledger. All requests in a response must fit configured per-kind/aggregate limits.
These initial proposals do not schedule Tasks, expand context, reset budgets or
approve scope. Scope requests require actual grounded targets.

Invalid model proposals retain invocation/evaluation evidence and fail as
EVALUATION. Invalid immutable wiring is CONFIGURATION; existing policy and budget
failures keep their classifications. Request byte, source-unit and line-length
bound violations fail preflight as nonretryable CONFIGURATION errors, retaining
the actual reason and any safe diagnostic metadata before context or model
dispatch. A staging overlay validates an entire output
bundle before durable publication begins. Completed duplicate calls reuse the
published assessment and references without another model dispatch or budget
charge. This is not a new cross-artifact transaction or general crash-recovery
controller; durable publication still uses the existing immutable store, and
follow-up recovery remains AEP-091 work.

Exact replay with rebuilt context compares known v1 intent/planning artifact
payloads and their included reference relationships independently of execution
ownership, artifact IDs, evaluation IDs and derived content addresses. External
references, invalid digest bindings and unknown contract versions remain exact.
Intent-route identity excludes derived token counts, whose encoded sizes vary
with runtime IDs; it retains content, token budgets, estimator algorithm,
selection and truncation. Changed analysis still fails the recorded identity
check before Planner dispatch. Persisted artifacts and ContextPackages retain
their original provenance, digests and token estimates.

## Validation

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_intent_planning.py -q
.\.venv\Scripts\python.exe -m pytest
git diff --check
```

The existing curated KnowledgeBase paths cover README, architecture, tasks,
schemas, source and tests. Their maintained facts are updated in this change;
no `.ai/` source configuration or derived knowledge snapshot needs editing.
