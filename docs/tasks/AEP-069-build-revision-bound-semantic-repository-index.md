# AEP-069: Build Revision-Bound Semantic Repository Index

**Status:** Completed

## Context

AEP currently converts issue and Task language into bounded repository candidates
primarily through deterministic lexical matching over the repository-knowledge
snapshot. That preserves revision binding, provenance, and control-plane
ownership, but it has weak recall when issue vocabulary differs from source
paths, identifiers, comments, or documentation. An issue such as "login state
disappears after reconnecting" may need evidence from `session`, `persistence`,
or `state_cache` code without sharing those exact terms.

Semantic retrieval can improve this first discovery step, but it must not become
a second source of truth or grant an Agent repository-browsing authority.
Vector similarity establishes candidate relevance only. Exact planning evidence,
editable-target binding, Evaluation, and Policy remain authoritative for
deciding what must change and what may be published.

The index must also preserve AEP's immutable-revision model. A WorkflowExecution
bound to revision A cannot silently query embeddings built from revision B.
Embedding computation may be reused across revisions when identical content has
the same content digest, but every query result must be attributable to the
requested revision, index configuration, embedding configuration, and source
content.

AEP should begin with a small local provider-neutral index suitable for one
repository. A separately operated vector-database service is not required for
this task. The storage and query contracts must allow a future implementation
to replace the local backend without changing Context Builder or Task
semantics. Embeddings are selected through an exact versioned `Model` Resource;
the index does not introduce an unversioned provider configuration outside the
immutable Resource graph.

## Deliverable

Add a provider-neutral semantic repository index behind the existing repository
knowledge boundary.

The implementation must:

* define canonical semantic-index records for repository files or
  structure-aware chunks, including path, source range or structural identity,
  content digest, repository revision/snapshot membership, embedding `Model`
  Resource reference, vector dimensions, similarity metric, and vector
  normalization rule;
* define an embedding-provider boundary separate from ModelInvocation and Agent
  execution. It must consume the exact versioned embedding `Model` Resource,
  including its provider, model, timeout, retry, and rate-limit configuration,
  with bounded batch behavior and no runtime credentials persisted in index
  evidence;
* authorize repository-content egress before the first indexing call using the
  versioned KnowledgeBase permission and restrictive Policy composition defined
  below; a denied decision fails closed without sending content or issuing a
  provider request;
* define durable `SemanticIndexBuild` and `EmbeddingInvocation` runtime records
  and inspection paths. Each embedding attempt, including one that fails before
  an index record is produced, must retain its owning build, requested
  revision/snapshot, resolved Model Resource, timing, classified outcome, and
  safe usage metadata without source bodies or credentials;
* enforce immutable build-level budgets for eligible files/chunks, provider
  invocations, input tokens, elapsed duration, and optional cost before each
  provider call, with durable consumption and blocked evidence;
* provide a small persistent local index suitable for the self-hosting
  repository without requiring a network vector-database service;
* stage all membership changes for a repository revision and atomically publish
  a complete index generation only after it is complete. Queries must reject an
  absent, incomplete, or superseded generation rather than return a partial
  candidate set labeled as the requested revision;
* serialize builders with a deterministic claim key covering repository
  revision, knowledge snapshot, embedding Model Resource, and index
  configuration digest. An atomic single-flight claim must ensure concurrent
  creators reuse one active build attempt rather than dispatch duplicate
  embedding work. Explicit retries create successor attempts as defined below;
* use content-addressed embedding reuse so unchanged content does not require a
  new embedding merely because a new Git revision references it;
* exclude unsupported, binary, generated, vendored, secret-bearing, and
  explicitly ignored content according to deterministic repository-scanner
  rules. Apply fail-closed path and content secret detection before any
  embedding-provider call, including credentials in otherwise eligible files,
  without persisting the detected value;
* use deterministic structure-aware chunk boundaries where supported and a
  documented bounded fallback for small or unsupported text files;
* expose semantic nearest-neighbor query primitives through the repository
  knowledge API with explicit `topK`, score threshold, result-size, and token or
  byte bounds. Query semantics and provenance must include the configured
  similarity metric and normalization rule;
* validate every provider response before staging records: exact batch
  cardinality and input ordering, configured dimensions, and finite numeric
  components are required;
* return candidate evidence with similarity score, path, source range or chunk
  identity, content digest, revision, knowledge snapshot, embedding
  configuration, and selection reason;
* persist enough query provenance to explain which semantic index and
  configuration produced a candidate set without persisting unrestricted source
  bodies in ordinary logs; and
* keep semantic results advisory: they may nominate candidate evidence but may
  not directly create planning facts, editable targets, write authority,
  EvaluationResult, or PolicyDecision evidence.

## Resolved Design Decisions

These contracts are implemented by the opt-in local backend, runtime schemas,
and KnowledgeBase schema extension. Production Resources retain their existing
retrieval configuration.

### Resource Ownership And Authorization

The exact versioned `KnowledgeBase` Resource owns semantic indexing configuration
under `spec.indexing.semantic`. That opt-in configuration supplies the exact
embedding Model reference, chunking and exclusion rules, dimensions, similarity
metric, normalization, batch limits, build budgets, egress permission, and exact
Policy references. Its normalized configuration and the KnowledgeBase identity
are included in the index configuration digest. The Model continues to own
provider, model, timeout, retry, and rate-limit settings. Requesting Tasks own
query bounds and hybrid behavior under AEP-070, not index-build configuration.
The KnowledgeBase schema and fixtures include this configuration;
omitting semantic configuration preserves existing behavior.

Egress requires an explicit KnowledgeBase permission matching the exact
repository identity, eligible content classes, embedding Model reference, and
provider. Absence or mismatch denies disclosure. All applicable versioned
Policies are then evaluated as additional restrictions: any matching denial,
unresolved approval requirement, or evaluation failure blocks the build. Policy
allows cannot expand the KnowledgeBase permission or override a denial. With no
applicable Policies, the explicit KnowledgeBase permission is sufficient.
Persist the resolved permission and Policy references with the safe decision
evidence before any provider call. A fresh build or explicit retry evaluates
authorization again, including when it can reuse cached embeddings; cache reuse
does not itself issue a provider request.

### Failure, Explicit Retry, And Supersession

An embedding request failure, timeout, malformed response, or process crash ends
the build at that point. Do not automatically retry that provider request,
continue later batches, resume the failed build, or publish its staged membership.
The Model retry configuration does not authorize automatic retries for indexing;
the terminal-on-failure rule takes precedence. Admission waiting before dispatch
remains bounded by the build deadline. On restart, classify an interrupted build
and any in-flight invocation as failed before permitting a successor attempt;
recovery must establish that the prior builder no longer owns the claim.

An explicit retry creates a new build attempt with fresh immutable budgets and a
link to the failed predecessor. Under the same deterministic build key, atomically
supersede the failed attempt and select the successor as the active attempt.
Concurrent submissions of that retry converge on the same successor. The failed
attempt is no longer the active outcome, but its immutable failure and invocation
evidence remain inspectable. Validated, durably stored embeddings from earlier
batches may be reused. A request whose response was lost may be sent again by the
successor; no exactly-once provider guarantee is required across failed attempts.

A failed build has no published generation to query. Publishing a successful
successor never makes failed staged membership queryable. Previously completed
generations remain valid for executions pinned to them; a new build does not
automatically supersede them. An explicitly invalidated or removed generation
fails closed on query or replay, without selecting a replacement implicitly.

## Dependencies

* AEP-003
* AEP-004
* AEP-015
* AEP-016
* AEP-017
* AEP-018
* AEP-039
* AEP-045
* AEP-046
* AEP-062

## Acceptance Criteria

* A repository revision can be indexed and queried locally without deploying a
  separate vector-database service.
* Every semantic record is bound to immutable source content and can be mapped
  back to an exact repository revision, path, and bounded source region.
* Unchanged content referenced by two revisions reuses the same canonical
  embedding record while each revision retains correct path/snapshot
  membership.
* Changed, renamed, deleted, and newly added files produce correct revision
  membership without leaking candidates from another revision.
* The embedding-provider contract records provider/model/configuration identity,
  exact Model Resource reference, vector dimensions, similarity metric,
  normalization rule, timing/failure evidence, and safe usage metadata while
  excluding runtime credentials and unrestricted repository content from
  ordinary logs.
* `SemanticIndexBuild` and `EmbeddingInvocation` schemas persist and expose
  success and failure evidence independently of AgentInvocation and
  ModelInvocation; a failed request before index-record creation remains
  inspectable with a stable classification.
* A failed or interrupted build cannot publish partial membership for a
  revision. Crash/retry and concurrent-query tests prove that queries see either
  the previously complete generation or the newly complete generation, never a
  partial one.
* Concurrent creators for the same repository revision, knowledge snapshot,
  Model Resource, and index configuration converge through one deterministic
  build key and atomic single-flight claim; only one workload per active build
  attempt is dispatched and at most one complete generation is published by it.
* An embedding failure stops the build without another provider attempt or later
  batch. Restart records interrupted work as failed. An explicit retry atomically
  supersedes the failed attempt, preserves its inspection evidence, and may reuse
  validated cached embeddings; concurrent retries select one successor.
* Semantic indexing and egress permission resolve from an exact KnowledgeBase
  version. Missing permission, a scope mismatch, any applicable Policy denial,
  unresolved approval, or Policy evaluation failure prevents provider dispatch.
  Policy allows never override these restrictions.
* The local backend supports deterministic bounded top-K semantic queries and
  stable tie ordering for a fixed stored index and query vector.
* Structure-aware chunking is implemented for the repository's primary source
  and documentation formats, with deterministic whole-file or bounded text
  fallback where structural parsing is unavailable.
* Binary, generated, vendored, ignored, oversized, and configured sensitive
  paths are excluded deterministically and covered by tests.
* A fixture whose issue language has little or no exact lexical overlap with the
  relevant implementation still retrieves the expected file or chunk within a
  configured top-K result set.
* Query results expose similarity as candidate-ranking evidence only; no
  semantic score is treated as proof that a file requires modification.
* Every query names an immutable completed index-generation identity and
  configuration digest as input. A replay cannot silently select a newly
  published generation; unavailable or superseded generations fail closed.
* Index/query failures have stable classifications and cannot cause Context
  Builder to silently substitute evidence from another revision or an
  incompatible embedding configuration.
* Unit and integration tests cover content-addressed reuse, revision isolation,
  atomic generation publication, crash/retry and concurrent query behavior,
  chunk identity stability, deterministic ordering, exclusion rules, provider
  failure, durable invocation evidence, bounded retrieval, and provenance
  inspection.
* Repository-intelligence, Context Builder, ADR, execution-plan, and operator
  documentation describe the semantic index as a platform-owned candidate
  retrieval signal and preserve the rule that Agents do not query it directly.

## Implementation State

`aep.semantic_index.LocalSemanticIndex` implements the SQLite backend and
backend-independent `SemanticIndex` query protocol. The knowledge provider's
`query_semantic` method accepts explicit generation and embedding/index
configuration identities and returns schema-validated bounded advisory metadata.
The source compiler reads committed blobs, scopes KnowledgeBase paths, applies
secret/exclusion rules, and chunks Python, Markdown, or bounded text fallbacks.

`aep.embedding_provider` defines the provider-neutral response/validation boundary
and bounded OpenAI adapter. Builds use injected shared AEP-046 admission and
independent KnowledgeBase-owned immutable budgets. Invocation/usage records and
blocked budget decisions persist around dispatch. OS fencing prevents concurrent
builders across processes; SQLite commits complete membership and publication
atomically. Missing membership/vectors fail closed rather than producing partial
candidate evidence.

`aep semantic` exposes explicit build, retry, list, and show operations. Runtime
fixtures include successful and failed builds/invocations plus query provenance.
Tests cover changed/renamed/deleted/new sources, dirty-checkout isolation, cache
reuse, response validation, exclusions, Policy precedence, budgets, concurrent
builds/retries/readers, OS process death, explicit recovery, generation
invalidation, canonical result-byte limits, stable ties, and schema packaging.

See [semantic index operations](../operations/semantic-repository-index.md) for
configuration, commands, supported formats, bounded detector coverage, storage,
replay, and failure classifications. Query-text embedding, execution-scoped
`SemanticQuery`, and hybrid Context Builder materialization remain AEP-070 work.
The controlled vocabulary-mismatch fixture proves selection with fixed vectors;
live provider quality is not claimed. No production KnowledgeBase version change
or derived snapshot regeneration is needed because the production bundle does
not enable this opt-in feature.

## Validation

Initial implementation validated with the repository venv on Windows using CPython 3.12.1:

* `python -m pytest tests/test_semantic_index.py -q`: 41 passed.
* `python -m pytest tests/test_semantic_index.py tests/test_resource_loader.py tests/test_repository_knowledge.py tests/test_inspection_cli.py -q`: 129 passed.
* `python -m pytest -q`: 2071 passed, 4 skipped.
* Offline wheel build using the checked-in wheelhouse, followed by an isolated
  installed-wheel schema/index initialization smoke check: passed.
* Changed-document links, task/status counts, packaged schema synchronization,
  and `git diff --check`: passed.

Provider HTTP behavior uses injected transports; no live embedding request was
sent. No validation-image, wheelhouse, or production Resource inputs changed.

## PR-151 Review Follow-up

* The embedding adapter sizes its bounded HTTP response allowance from actual
  batch cardinality and dimensions. A streamed 256-by-1536 response above 5 MiB
  succeeds, while oversized responses still fail and the Agent/Responses default
  remains 2 MiB.
* Source paths use the existing lexical knowledge normalizer, including `./src/`,
  repeated separators, and Windows separators. Explicit root scopes remain
  supported and unsafe/blank scopes fail closed. Compiler version
  `semantic-chunks/2` prevents reuse of generations built with the old scope rule.
* Chunking computes each whole-file digest once. Regression tests account for
  all bytes passed to hashing to prove linear work for many small chunks, without
  relying on wall-clock timing.

Follow-up validation on CPython 3.12.1: semantic-index suite 58 passed; existing
OpenAI/OpenRouter provider, ModelInvocation, repository knowledge, and Resource
loader suites 217 passed. `git diff --check` passed. No live provider request was
sent, and production KnowledgeBase Resources remain unchanged.
