# AEP-087: Add Bounded Repository Relationship Context

**Status:** Completed

## Context

The design prefers graph/AST evidence, but AEP-063 currently indexes Python
definitions without relationship traversal. An exact match for a function can
omit its imported helper, users, or associated tests. Larger text dumps do not
explain those relationships and can exhaust context on unrelated code.

This task specifies a conservative structural discovery layer, not a complete
Python dependency or call graph. Relationship evidence establishes why a source
unit was selected; it does not prove runtime behavior, test coverage, requirement
satisfaction, or permission to edit that unit.

## Deliverable

Extend the existing scanner, `RepositoryKnowledgeProvider`, and Context Builder
with revision-bound relationship metadata and bounded expansion over Python
definitions, statically resolvable imports/references, and advisory test/document
hints. Use flat immutable records and in-memory adjacency indexes; no graph
database, repository execution, network lookup, or model call is required.

The decisions below are the implementation contract for version 1. The opt-in
implementation and validation are described at the end of this task; production
Resource promotion remains separate.

## Dependencies

* [AEP-016](AEP-016-build-repository-knowledge-query-api.md)
* [AEP-017](AEP-017-implement-context-builder.md)
* [AEP-039](AEP-039-provision-revision-bound-execution-checkouts.md)
* [AEP-063](AEP-063-build-symbol-aware-repository-knowledge-graph.md)
* [AEP-085](AEP-085-define-intent-grounded-execution-contracts.md)

## Implementation Decisions

### Ownership, Lifecycle, And Identity

* Extend `src/aep/repository_knowledge.py` and the AEP-063 extraction boundary;
  keep relationship extraction/resolution in a focused module rather than
  embedding it in Task handlers. Reuse `python_definitions.py` spans and trusted
  committed-source reads. Context Builder owns seed selection, traversal requests,
  source materialization, and final token selection. Agents receive evidence only.
* Fully rebuild from regular tracked blobs at the requested Git commit, using
  existing scanner exclusions and the 16 MiB Python input ceiling. Dirty files,
  symlinks, submodules, installed packages, host `sys.path`, and runtime import
  hooks cannot supply targets. Generated/vendor directories excluded by the
  scanner remain excluded; do not claim to detect all generated code by content.
* Add an explicit relationship capability/format and producer version, parser
  compatibility, and normalized analyzer configuration to snapshot provenance.
  Hash canonical node/edge facts and diagnostics before resolving snapshot-derived
  IDs, following AEP-063's two-phase identity construction. Do not hash timestamps,
  discovery order, or already snapshot-derived definition IDs.
* File, module, definition, and relationship results share one repository revision
  and knowledge snapshot. Derive edge IDs from that snapshot plus canonical source,
  kind, occurrence, target locator, and resolution outcome. IDs need not survive
  renames or revisions. Incoming adjacency is an index over the same edge, not a
  second asserted relationship.
* Preserve historical snapshot/definition readers and legacy ContextPackages.
  A relationship-enabled request requires the new capability on its exact bound
  snapshot; never silently rebuild against a new snapshot or reinterpret an old
  `knowledgeGraphVersion` as proof that relationships were indexed.

### Nodes, Edges, And Provenance

Use file/module nodes and existing definition nodes. A module is a locator for a
Python file, not an extra source copy. Each edge records kind, source node, source
occurrence (path and line/column span), target locator, nullable resolved target
ID, resolution status/reason, producer/version/configuration, and revision/snapshot.
Coordinates follow the existing Python analyzer convention; document Markdown
coordinate conventions separately. Resolved targets carry their own source
location and digest. Keep these two locations distinct.

| Kind | Direction and meaning | Provenance |
| --- | --- | --- |
| `CONTAINS` | File/enclosing definition to immediate definition | Deterministic syntax |
| `IMPORTS` | Module or innermost definition containing an import to its named module/definition | Deterministic syntax and conservative static resolution |
| `REFERENCES` | Innermost containing definition, or module for top-level code, to a supported name/attribute target | Deterministic syntax and conservative static resolution |
| `TEST_HINT` | Implementation module to conventionally associated test file | Inferred association, versioned rule |
| `DOCUMENT_HINT` | Referenced source file to documentation containing a local Markdown link to it | Inferred relevance, backed by an exact link occurrence |

`DETERMINISTIC` means reproducible syntax/binding evidence within the supported
subset, not proof of the runtime callee. `INFERRED` means advisory association
even when the heuristic itself is deterministic. Do not manufacture numeric
confidence scores. A link proves the link exists, not that a document is complete
or current; a test import proves a syntactic dependency, not coverage.

Resolution statuses are `RESOLVED`, `AMBIGUOUS`, `EXTERNAL`, and `UNRESOLVED`.
Only `RESOLVED` edges have a traversable target. Ambiguity includes bounded
candidate locators and an overflow flag, never an arbitrary winner. Distinguish
reasons such as dynamic import, wildcard import, shadowed binding, duplicate
module, missing local target, excluded target, and unsupported expression.
Absence of an edge is not evidence that no dependency exists.

### Supported Python Resolution

* Parse `.py` and `.pyi` with the same supported syntax and decoding rules as
  AEP-063. Build the module map from explicit versioned source roots: default
  repository root plus `src/` if present. Strip the matching root and suffix;
  `pkg/__init__.py` maps to `pkg`. Deduplicate identical path mappings. Multiple
  files mapping to a name, including `.py`/`.pyi` collisions, remain ambiguous.
  No namespace-package discovery outside those roots or environment probing.
* Resolve `import pkg.mod [as alias]`, `from pkg.mod import name [as alias]`, and
  relative imports using the importing package. Resolve a unique local module,
  its unique top-level definition, or a unique named submodule. Preserve Python's
  different binding rules for aliased and unaliased dotted imports. Do not follow
  re-export chains in version 1. An unmatched absolute import is `EXTERNAL`
  (outside the indexed module map), not a claim that a package is installed;
  unmatched relative imports are `UNRESOLVED`.
* Resolve loaded `Name` and dotted `Attribute` expressions only for unique
  same-module top-level definitions or explicit imported bindings. Do not descend
  from a resolved class into guessed instance methods. Parameters, assignments,
  repeated definitions, conditional bindings/imports, wildcard imports, and scope
  shadowing make affected bindings unresolved/ambiguous. Apply lexical scope rules
  conservatively; function locals can shadow a name before their assignment.
  Nested definitions remain indexed and connected through `CONTAINS`; resolving
  closures, `global`/`nonlocal`, or flow-sensitive values is deferred.
* A call can produce `REFERENCES` for its supported callee expression; do not
  introduce a `CALLS` edge claiming runtime dispatch. `self.method`, reflective
  lookup, decorators' effects, `__all__`, monkey patching, star re-exports, and
  `importlib`/`__import__` target evaluation are unsupported. Recognized dynamic
  import syntax receives a diagnostic edge without executing or guessing it.
* Parse/encoding/size failures and unsupported languages retain available file
  metadata plus diagnostics. The provider must distinguish unavailable analysis
  from an analyzed node with zero supported edges.

### Advisory Associations

* For a module below a configured source root, try only the exact conventional
  paths `tests/<module-directory>/test_<stem>.py` and
  `<module-directory>/test_<stem>.py` relative to that source root. For package
  `__init__.py`, use the package name as the stem and its parent as the directory.
  Emit all existing regular indexed candidates in stable order. Do not infer
  associations from an unconstrained basename search. Actual test imports may
  independently produce deterministic `IMPORTS`/`REFERENCES` edges.
* Version 1 document hints support inline local links in indexed `.md` files.
  Normalize relative paths against the document directory, remove fragments,
  reject repository escapes, absolute paths and remote URLs, and require an exact
  indexed file target. Ignore images and links inside fenced code blocks.
  Reference-style links, heading resolution, prose symbol matching, and other
  documentation formats remain available through ordinary lexical retrieval.
* Apply explicit analyzer ceilings for document inputs (1 MiB per file), emitted
  relationships (10,000 per file; 250,000 per snapshot), and diagnostics/candidate
  locators (100 per file/edge respectively). Record stable truncation flags and
  affected paths; stop in canonical path/occurrence order. These are versioned
  build limits included in snapshot identity, separate from query limits.
  A capped snapshot advertises incomplete analysis; it cannot claim zero missing
  relationships. Bound adjacency access so queries do not rescan all source.

### Request And Query Contract

Add opt-in Context Builder category `repository-relationships` and strict
`Task.spec.relationshipRetrieval` version `1`. Bounds and behavior come from the
exact Task Resource, not mutable service defaults. Require source roots, edge-kind
allowlist, `OUTGOING`/`INCOMING`/`BOTH` direction, seed mode, fallback mode, and all
limits below. Unknown fields, unsupported versions/kinds, unsafe roots, booleans
as integers, and out-of-range bounds are configuration failures before dispatch.

Seed modes are `EXPLICIT` (bounded exact paths or definition ID/name/qualified-name
locators) and `ISSUE` (AEP-063 `python-identifiers/1` extraction from normalized
issue title/body). Persist identifier extraction and ambiguity; an ambiguous seed
retains ordered candidates under the seed bound. Missing paths remain missing,
never inferred absent-file edit targets. Exact paths bypass lexical ranking.
File seeds map to their module/file node; `CONTAINS` expansion is explicit and
bounded, not an implicit request for every definition in a file.

Expose typed query/result records through `RepositoryKnowledgeProvider`, with a
capability response for older providers. Queries bind revision, snapshot, seeds,
configuration, and limits; responses include nodes/edges, selected paths, unresolved
edges, diagnostics, and truncation/omission reports even when no nodes are returned.
Validate the envelope and every returned record before materialization. A stale,
mixed, or invalid response is a hard evidence-binding failure, never fallback.

| Query/materialization limit | Suggested fixture value | Hard ceiling |
| --- | ---: | ---: |
| Seed locators / ISSUE identifiers (`maxSeeds`) | 16 | 64 |
| Traversal depth (`maxHops`, seeds at depth 0) | 1 | 3 |
| Unique visited nodes, including seeds (`maxNodes`) | 64 | 256 |
| Examined adjacency entries (`maxEdges`) | 256 | 2,048 |
| Source units proposed for materialization (`maxResults`) | 20 | 100 |
| UTF-8 bytes per complete unit (`maxUnitBytes`) | 16,384 | 262,144 |
| Unique materialized UTF-8 source bytes (`maxTotalBytes`) | 65,536 | 1,048,576 |
| Relationship category tokens including metadata (`maxTokens`) | 4,096 | 16,384 |

All limits are explicit positive integers, except `maxHops` may be zero for seeds
only. Suggested values are examples, not implicit defaults. The existing total
ContextPackage input-token budget also applies; use its existing estimator and
accounting rules rather than introducing a second tokenizer. Bound diagnostic
and outcome arrays by `maxEdges`/`maxResults` and retain overflow flags. Do not
enumerate an unbounded omitted frontier merely to compute a precise omitted count.

### Traversal, Materialization, And Fallback

1. Resolve and sort seeds by path, source position, kind, and canonical locator.
   Traverse breadth first. Sort adjacency by kind, other endpoint path/position,
   and edge occurrence/ID; `BOTH` includes a self-edge once. Deduplicate visited
   node IDs, retain a canonical shortest predecessor path and bounded additional
   selection reasons. Every examined adjacency entry, including cycles, unresolved
   edges, or revisits, consumes `maxEdges`; new nodes consume `maxNodes`.
2. Traverse only allowed resolved edges. Inferred associations are terminal hints:
   include their target candidates but do not expand onward through a heuristic
   neighbor. A node also reached by an eligible deterministic path may still be
   expanded once; track expansion eligibility separately from source deduplication.
   Report hop/node/edge boundaries explicitly. Cycles are valid knowledge
   relationships and cannot cause repeated expansion or affect Workflow scheduling.
3. Propose source units in depth/seed/path order. A definition materializes its
   complete decorator-inclusive AEP-063 span; a file/module/hint target uses the
   complete file under `maxUnitBytes`. Do not silently replace an oversized file
   with arbitrary text chunks. Reuse the trusted revision/blob/span digest reader;
   missing or changed committed evidence fails binding validation.
4. Deduplicate equal and covering source spans across seeds, graph expansion,
   `python-definitions`, and other repository categories before final accounting.
   Follow AEP-063 covering-span behavior: a fitting outer span absorbs nested spans
   and their reasons; an oversized outer span does not prevent a fitting nested
   definition. Never merge disjoint ranges into a larger unrequested unit. Charge
   source once, while accounting for serialized relationship metadata as tokens.
5. Omit a complete unit that cannot fit byte/result/token limits, record why, and
   continue considering later fitting units. Report-only or metadata-only evidence
   cannot appear as materialized source. Optional category elements can be pruned;
   required category evidence that cannot fit follows existing required-context
   failure semantics. A required category does not assert graph completeness or
   make every reachable neighbor mandatory. Exact mandatory intent grounding keeps
   its existing failure rules and budget priority.
6. Support `fallback: NONE | EXACT_LEXICAL`. With `EXACT_LEXICAL`, use existing
   exact file/definition and lexical candidate queries when no seeds resolve or
   relationship capability is unavailable. Preserve materializable seeds when a
   supported node has no relationships; do not replace them with lexical noise.
   Unsupported/excluded/parse-failed nodes retain file evidence and diagnostics.
   Apply the same result/byte/token ceilings to fallback candidates and identify
   metadata-only results. Without fallback, unavailable capability fails a required
   category or records an optional-category omission. Budget exhaustion never
   starts a fresh fallback allowance.

A required relationship category must yield at least one complete source unit
(a seed is sufficient); unresolved edges or a diagnostic report alone do not
satisfy it. Optional categories may yield only an omission report. Neither case
converts a missing relationship into a requirement result.

Persist `selection.relationshipRetrieval` independently of optional model-facing
report elements. Include Task reference/configuration, producer/capability,
revision/snapshot, seed derivation, traversal direction/depth/reasons, selected edge
paths, resolution/provenance, fallback, build incompleteness, and final source
outcomes. Stable outcomes include `MATERIALIZED`, `COVERED`, `UNRESOLVED`,
`AMBIGUOUS`, `UNSUPPORTED`, `HOP_LIMIT`, `NODE_LIMIT`, `EDGE_LIMIT`, `RESULT_LIMIT`,
`UNIT_BYTE_LIMIT`, `TOTAL_BYTE_LIMIT`, and `TOKEN_BUDGET`. When final token selection
removes a covering element, its covered units also become omitted. Omitted counts
may be unknown, but truncation/remaining-frontier flags must be explicit.

Normal inspection exposes IDs, paths, bounds, outcome codes, and producer/binding
metadata. Redact issue-derived identifiers, unresolved expression text, copied
source, and free-text selection reasons using existing safe/unsafe inspection
rules. Hash canonical query/configuration inputs for replay identity; identical
inputs reproduce ordered selection, excluding timestamps and execution ownership.
Persisted historical context remains authoritative on replay; never silently
substitute a newer producer, snapshot, or retrieval mode.

### Intent Planning And Authorization Boundary

The new category can accompany AEP-086's `intent-request`/`intent-grounding` in an
isolated, newly versioned analysis/planning fixture route. Demonstrate that the
Planner receives helper/test/document evidence while its trusted target IDs and
`GROUNDED_CONTEXT.targets` remain those independently resolved by exact grounding.
Keep relationship provenance in ContextPackage selection evidence; do not force
every neighbor into the historical grounded-context payload or widen its enums.

Neither a resolved edge, inferred hint, fallback match, nor a model proposal may
populate an edit grant, authorized path set, planning predicate truth value, or
verification PASS. A neighbor may later be proposed as a target, but must pass the
existing exact grounding and applicable grant boundary independently. AEP-088 owns
grant resolution; AEP-092 owns controller follow-up execution. This task does not
add autonomous retrieval loops or enable downstream intent editing/publication.

### Implementation Sequence

1. Add strict configuration/query/report contracts and positive/negative fixtures;
   preserve legacy schema validation when the category is absent.
2. Add versioned extraction, conservative resolution, canonical snapshot identity,
   diagnostics, and adjacency queries; test before Context Builder integration.
3. Add bounded seed/traversal/materialization and final selection reporting through
   existing trusted readers, deduplication, token accounting, and inspection.
4. Add the isolated opt-in analysis/planning integration and comparison fixtures.
5. Document supported syntax, exclusions, limits, fallback, inspection, and replay
   in Python definition indexing, Repository Intelligence, Context Builder, and
   intent planning operations. Update README/task/execution-plan implementation
   claims only when implemented; verify curated KnowledgeBase source coverage.

## Acceptance Criteria

* Define typed edges with source location, producer/version, revision/snapshot, resolution status and explicit deterministic versus inferred provenance.
* Extract statically resolvable Python relationships without imports/execution. Dynamic/ambiguous/external targets remain unresolved; unsupported languages preserve file evidence.
* Use bounded traversal with cycle detection, hop/node/result/byte/token ceilings and stable order; edges may contain cycles although the Workflow DAG cannot.
* Materialize complete selected definitions/units, deduplicate overlap and report omissions/ambiguity. Never silently present truncated evidence as complete.
* Support exact/lexical fallback with explicit missing relationships. Test/document association heuristics remain advisory and confer no edit authority.
* Keep AEP-069/AEP-070 semantic retrieval optional and compatible; no graph database or full-language dependency is required.

## Required Tests

* Extraction/resolution: aliases, dotted and relative imports, local module versus
  definition targets, duplicate source roots/module names, `.py`/`.pyi` ambiguity,
  shadowed parameters/locals, conditional and wildcard imports, re-exports,
  unresolved/external/dynamic targets, nested ownership, and cyclic references.
  Include a repository file that would fail or mutate state if imported, proving
  extraction never executes it.
* Lifecycle: identical canonical identities under shuffled extraction input,
  dirty-worktree isolation, changed revision/producer/configuration identity,
  old provider capability, stale and mixed bindings including empty responses,
  digest mismatch, immutable historical reads, and repeat/replay selection.
* Coverage gaps: parse/encoding/size failures, unsupported languages, excluded
  generated/vendor files, symlinks, build-edge/document ceilings, and diagnostic
  overflow. Available file evidence survives; missing edges never imply completeness.
* Associations: exact conventional test paths, duplicate basenames without a valid
  association, local document links/fragments, escaping/external links, code fences,
  and actual test imports. Distinguish inferred relevance from static dependency
  and prove neither establishes test coverage.
* Bounds: each table limit at the boundary and one over, invalid configurations,
  dense cyclic fan-out, incoming/outgoing/BOTH traversal, deterministic ties,
  terminal heuristic targets, overlapping definitions, cross-category duplicates,
  oversized outer/fitting inner spans, later fitting candidates, report overflow,
  and token-pruned covering units. Fallback shares the original allowance.
* Integration: the isolated versioned route includes complete helper/test evidence
  but does not expand exact grounding, grants, writable paths, assertion truth, or
  Workflow DAG nodes. Legacy Resources and historical schemas remain valid.
  Safe inspection redacts copied issue/source text while unsafe inspection retains it.
* Comparison: extend the small deterministic AEP-063-style fixtures with an issue
  naming only `Service.handle`, which imports a helper whose name is absent from
  the issue, and an associated test. Declare expected relevant units in the fixture.
  Compare existing lexical candidate/definition retrieval with relationship-enabled
  retrieval at equal source/token ceilings. Assert the helper and test are reached
  from the matching definition seed: the helper through `REFERENCES` in one hop,
  and the test through incoming `CONTAINS` to its class and module followed by
  `TEST_HINT` in three hops (`BOTH`, `maxHops: 3`). Actual test imports can supply
  shorter paths. Report recall, omissions, unique source bytes, source
  token estimates, and total serialized tokens separately. Include irrelevant large
  neighbors and a budget-limited case; do not claim universal token savings.

Run focused repository-knowledge, Python definition, Context Builder, resource
schema, intent planning, inspection, and replay tests, then the full CPython 3.12
suite. Validate changed-document links and `git diff --check`. No Docker image gate
is required unless validation-image inputs change during implementation.

## Explicit Non-Goals

Full call graphs, runtime type/value inference, transitive re-export resolution,
non-Python structural analyzers, exhaustive Markdown parsing, inferred coverage,
cross-revision symbol continuity, incremental indexing, graph databases, embeddings,
hybrid ranking, scope grants, edit application, verification, and follow-up
scheduling are outside this task. AEP-069/AEP-070 may later supply additional seeds
through the same revision-bound boundary; they are not prerequisites. Their ranking
and provider budgets remain separate, and relationship traversal cannot bypass them.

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

## Implementation And Validation

`src/aep/repository_relationships.py` defines immutable query/node/edge/report
records, strict versioned configuration, conservative extraction and bounded
adjacency traversal. `repository_knowledge.py` adds an explicit scanner capability
without changing default definition-only snapshot identities. The workflow runtime
resolves that capability from its exact Task versions before scanning; conflicting
source roots fail rather than producing mixed snapshots.

`relationship_context.py` materializes verified complete units through pinned
readers and supplies a compact optional preparation summary. Context Builder
persists the full final report, merges covering source selections, enforces
category/global budgets, and records token-pruned coverage. Inspection redacts
copied issue/source locators by default. Task configuration and final report
schemas are under `schemas/resources/v1/` and `schemas/runtime/v1/` respectively;
Agent invocation registers both when validating incoming ContextPackages.

Acceptance tests in `tests/test_repository_relationships.py` use deterministic
fixtures under `fixtures/repository-relationships/`. They compare lexical/exact
retrieval with expanded context, exercise extraction/bindings/ceilings/fallback,
and run a separate versioned two-handler planning route plus rebuilt replay.
Neighbors do not become grounded targets, grants, assertion truth, or DAG nodes.

The [relationship guide](../architecture/repository-relationships.md), README,
Repository Intelligence, Python definition index, Context Builder and planning
operations describe the implemented boundary. Existing curated KnowledgeBase
paths already cover these documents, source, schemas and tests; no Resource
version change or manual derived snapshot edit is necessary. Production `.ai/`
Resources and all validation-image inputs remain unchanged.

Initial implementation validation used CPython 3.12.1 on Windows:

* `.\.venv\Scripts\python.exe -m pytest -q`: 1,945 passed, 4 skipped.
* `.\.venv\Scripts\python.exe -m pytest tests/test_repository_relationships.py -q`:
  80 passed before PR review, including metadata-budget and oversized-import
  regressions added during initial full-suite validation.
* The combined relationship, Context Builder, Python definition, intent-planning,
  inspection and dogfood-runtime focused run passed 343 tests. Repository-knowledge
  and resource-loader compatibility checks also passed.
* Changed-document local links, all 94 task statuses/counts and
  `git diff --check` passed. No Docker validation-image inputs changed.

The Windows comparison fixture retrieves 4/4 expected relevant units with
relationships, versus 3/4 through lexical file retrieval (the helper is missing).
Complete selected source is 348 versus 301 bytes; source-token estimates are 87
versus 76. The relationship ContextPackage uses 1,774 estimated serialized tokens
including metadata. This is a recall improvement, not a total-token savings claim.

### PR #150 Review Regressions

Required-source admission now computes the cost of deduplicated mandatory
evidence, so a shared definition or covering unit is not charged twice before
admission. Production-reader `BINARY_CONTENT` and `INVALID_UTF8` limitations
produce `UNSUPPORTED` omissions and allow later valid units; stale revision/digest
and other binding errors still fail closed.

Analyzer version 2 separates definition-header evaluation scopes from body-local
bindings and finalizes module lookup after all package bindings are known.
Assignments/re-exports cannot be mistaken for same-named submodules, direct
package definitions take precedence, and parent-module collisions retain ambiguity
even when only one parent contains a matching definition. Bounded provisional
lookup also distinguishes explicit module imports from package attribute imports,
preserving the namespace of an explicitly imported submodule. Provisional
lookup records are retained only for admitted edges. The capability/report format
remains version 1; producer identity changes the snapshot, while persisted older
reports remain readable and cannot be silently rebuilt with the new analyzer.

Regressions cover equal/covering required units under tight budgets, unsupported
encodings through both relationship and legacy fallback routes, sync/async/nested
function and class headers, package binding collisions through aliases/attributes,
and competing roots with only one direct definition. Architecture guidance is
updated; existing curated KnowledgeBase paths cover these sources without a
production Resource change or manual derived-snapshot edit.

Review validation on Windows with CPython 3.12.1:

* `.\.venv\Scripts\python.exe -m pytest -q`: 1,969 passed, 4 skipped.
* `.\.venv\Scripts\python.exe -m pytest tests/test_repository_relationships.py -q --tb=short`:
  102 passed, including all five review findings and explicit-module namespace preservation.
* The focused scanner/definition/context suite passed 265 tests; planning,
  inspection, resource-loader and dogfood-runtime integration checks passed 255.
* All 11 changed-document local links, all 94 task statuses/counts and
  `git diff --check` passed. README remains accurate through its relationship-guide
  link. No schema, production Resource or validation-image inputs changed.

### Covering Alternatives And Task Budgets

Source preparation retains bounded complete alternatives until final Task-budget
admission rather than removing a seed when an enclosing file fits only the
relationship-category budget. Per-unit/result limits still apply; preparation
accounts the covering union for aggregate bytes/tokens. This also preserves
smaller units discovered after their enclosing unit. Optional relationship
alternatives bypass early overlap/identity merging, and the existing incremental
admission logic chooses a fitting covering source after mandatory Task inputs
are known. Final source is serialized once, with accurate byte accounting and
`MATERIALIZED`/`COVERED`/`TOKEN_BUDGET` outcomes.

Regressions cover required/optional categories and inner-first/outer-first
traversal with a 2,500-token Task limit, deterministic rebuilds, and deduplicated
full-file selection when budget allows. The cross-category test also verifies
that a fitting class can supply its complete required method after the larger
file is omitted. No analyzer, schema or production Resource version changes are
needed; README and existing curated KnowledgeBase paths remain accurate.

Validation on Windows with CPython 3.12.1:

* `.\.venv\Scripts\python.exe -m pytest -q`: 1,973 passed, 4 skipped.
* `.\.venv\Scripts\python.exe -m pytest tests/test_repository_relationships.py -q --tb=short`:
  106 passed, including all four covering-alternative regressions.
* `.\.venv\Scripts\python.exe -m pytest tests/test_context_builder.py tests/test_python_definitions.py tests/test_intent_planning.py tests/test_inspection_cli.py tests/test_dogfood_runtime.py -q --tb=short`:
  265 passed.
* All 11 changed-document local links, all 94 task statuses/counts and
  `git diff --check` passed. No validation-image inputs changed.

### Ancestor Packages And Comprehension Bindings

Analyzer version 3 validates every concrete package ancestor of dotted import
and reference targets, including ancestors above namespace directories. A regular
module blocks traversal with `NON_PACKAGE_PARENT`; competing ancestor modules
remain `AMBIGUOUS` with bounded `DUPLICATE_PARENT_MODULE` candidates. Valid unique
packages and namespace directories still resolve. No repository code or import
machinery is executed.

Comprehension assignment-expression targets are collected as shadowing bindings
in their enclosing scope, including through nested comprehensions. Comprehension
references remain unsupported, and neither iteration variables nor lambda-body
locals escape. References after a comprehension cannot select an imported helper
that its walrus target shadows, even if the comprehension executes zero times.

Thirty regression cases cover aliased/plain/from dotted imports, non-package and
ambiguous ancestors, valid namespace/package ancestors, list/set/dict/generator
comprehensions, filters, nesting, module/function scopes, and non-escaping locals.
Provider traversal checks verify that rejected dependencies cannot become context.
The producer version changes snapshot identity; historical producer evidence is
readable, and the query/report format remains version 1. README and existing
curated KnowledgeBase paths remain accurate; no production Resource, schema,
derived snapshot, or validation-image input changes are needed.

Review validation on Windows with CPython 3.12.1:

* `.\.venv\Scripts\python.exe -m pytest -q`: 2,003 passed, 4 skipped.
* `.\.venv\Scripts\python.exe -m pytest tests/test_repository_relationships.py -k 'dotted_targets_validate or comprehension_walrus or comprehension_iteration' -q --tb=short`:
  30 passed; before the fix, 20 failed and 10 valid-binding controls passed.
* `.\.venv\Scripts\python.exe -m pytest tests/test_repository_relationships.py -q --tb=short`:
  136 passed.
* All 11 changed-document local links, all 94 task statuses/counts and
  `git diff --check` passed.

### Header Bindings, Module Attributes, And Unique Fallback Results

Analyzer version 4 collects bindings from nested definition headers evaluated in
the enclosing scope, including function/async defaults, decorators, class bases
and keywords, and lambda defaults both directly and inside comprehensions.
Nested definition bodies and lambda bodies do not contribute enclosing bindings.
This prevents header assignment expressions from leaving a shadowed import
available as deterministic reference evidence.

Ordinary module attribute lookup now resolves supported direct definitions only.
An existing submodule file does not establish an attribute after `import pkg`;
the attribute remains `UNRESOLVED` with `UNBOUND_MODULE_ATTRIBUTE`. Explicit
dotted imports and `from pkg import helper` still establish their supported
module targets, including under namespace directories. Re-exports remain
unsupported. The producer version distinguishes corrected snapshots while the
query/report format stays version 1 and historical producer evidence is readable.

On historical snapshots without relationship capability, exact fallback results
are deduplicated by ID as seeds are accumulated, before the unique result cap is
applied. Repeated NAME/QUALIFIED_NAME seeds cannot consume the slots needed for a
later fitting definition. Existing snapshot-binding and provider bounds remain.

Twenty-nine regressions cover header shadowing at module/function scope, nested
body controls, bare versus explicit package/submodule imports with and without
initializers, rejected provider traversal, and required/optional fallback with an
oversized repeated method followed by a fitting definition. The new tests passed
29 cases; before the fixes, 20 failed and 9 valid-binding controls passed.
README and existing curated KnowledgeBase paths remain accurate. No schema,
production Resource, derived snapshot, or validation-image input changes are
needed.

Review validation on Windows with CPython 3.12.1:

* `.\.venv\Scripts\python.exe -m pytest tests/test_repository_relationships.py -k 'definition_header_assignments or nested_definition_body or package_attributes_require or exact_fallback_counts' -q --tb=short`:
  29 passed.
* `.\.venv\Scripts\python.exe -m pytest -q`: 2,032 passed, 4 skipped.
* `.\.venv\Scripts\python.exe -m pytest tests/test_repository_relationships.py -q --tb=short`:
  165 passed.
* Direct package/module definition attributes still resolve; all 11
  changed-document local links, all 94 task statuses/counts and
  `git diff --check` passed.
