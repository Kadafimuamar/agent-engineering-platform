# Semantic Repository Index

AEP-069 provides an opt-in, platform-owned SQLite index and OpenAI embedding
adapter. It requires no vector-database service. Agents do not query the index;
the knowledge API returns bounded advisory metadata. Issue-query embedding and
hybrid Context Builder selection belong to AEP-070.

## Configuration And Authorization

See the complete [KnowledgeBase example](../../fixtures/semantic-index/knowledgebase.json)
and [Model example](../../fixtures/semantic-index/model.json). Install versioned
Resources under the target repository's `.ai/knowledge/` and `.ai/models/`,
adapting identity, dimensions, limits, and pricing. These examples do not enable
the production bundle. Example pricing is an operator-pinned estimate, not a
live price lookup.

`KnowledgeBase.spec.indexing.semantic` owns the exact Model reference, dimensions,
metric (`cosine` or `dot`), normalization (`l2` or `none`), file/chunk byte limits,
batch size, excluded path globs, build budgets, egress permission, and Policy
references. Every field is explicit. KnowledgeBases without `semantic` keep
their previous behavior. The Model owns provider/model, timeout, retry, rate
limits, and optional pricing. Index builds stop on failure regardless of the
Model retry count. Only explicit operator commands initiate builds.

The default embedding HTTP transport derives its response-byte allowance from
the dispatched input count and vector dimensions: 32 bytes per component, 1024
bytes per input for row metadata, and a 64 KiB envelope allowance. This supports
large configured batches while rejecting responses beyond a finite bound. The
Responses/Agent transport retains its default 2 MiB ceiling.

Permission must match the canonical Workspace repository (`github:owner/name`),
exact Model version, and provider. It must allow every eligible content class:
`.py`/`.pyi` are `source`; `.md`/`.rst`/`.txt` are `documentation`; other supported
formats are `configuration`. Missing or mismatched permission denies disclosure.
Indexing is scoped to KnowledgeBase source paths. Source `limit` values remain
retrieval limits; semantic budgets govern build size.
Source prefixes use the same relative-path normalization as lexical knowledge
queries: `./src/`, redundant separators, and Windows separators resolve to `src`.
Explicit `.`/`./` scopes select the repository root. Absolute, drive-qualified,
parent-traversal, and blank source paths are rejected before provider dispatch.

`policyRefs` enumerate applicable versioned `pre-execution-capability` Policies.
Rules for capability `repository-content-egress` evaluate JSON Schema `conditions`
against the permission envelope (`repository`, `contentClasses`, `modelRef`,
`provider`, `policyRefs`). A matching deny or require-approval rule blocks the
build; this slice does not resolve approvals. Missing Policies or evaluation
errors fail closed. Allows cannot broaden the KnowledgeBase grant. An empty
Policy list requires only the explicit grant. Query-text disclosure is separate
under AEP-070.

## Build, Inspect, And Retry

Use a pinned Resource checkout and supply `OPENAI_API_KEY` through the environment.
The credential is never stored in evidence.
An installed deployment can supply `AEP_RESOURCE_SCHEMA_ROOT` to select its
shipped Resource schemas, as in the self-hosting profile. Semantic runtime/config
schemas are also packaged with the Python distribution.

```sh
aep semantic --index-file /state/repository.sqlite build --root /repository --revision <commit> --knowledge semantic-repository:1.0.0
aep semantic --index-file /state/repository.sqlite list
aep semantic --index-file /state/repository.sqlite show <semantic-build-id>
aep semantic --index-file /state/repository.sqlite show <embedding-invocation-id>
```

Windows paths such as `C:\aep-state\repository.sqlite` and `C:\repository` work
with the same commands. This database is independent of the Workflow JSON
checkpoint; `--state-file` does not select it. `build` exits zero for a complete
generation and nonzero for failed or busy work.

Keep the SQLite database, `.builder.lock`, and `.admission.json` files on local
durable storage. One builder uses a database at a time across threads/processes;
the OS releases the fence on process death. Membership, generation publication,
and terminal success evidence commit atomically. Readers can query older complete
generations during a build. Network filesystems and multi-host access are
unsupported. Back up while no build is active; retain generations required by
pinned executions. Automatic garbage collection is outside this slice.

The command uses AEP-046 process-local admission with durable timing. Run one
indexing worker per provider quota scope. Embedded runtimes must inject the same
coordinator used by other calls in that scope; builds reject rate settings that
differ from the Model. Independently configured workers do not share distributed
admission. Builds use KnowledgeBase-owned budgets independent of WorkflowExecution;
query-side hybrid retrieval uses the requesting Workflow/Task execution ledgers
through `HybridRetriever.for_execution`.

Before each dispatch, reserve an invocation and conservative input tokens equal
to UTF-8 input bytes. Retain that charge on success or failure; reported usage is
recorded separately. Usage above the reservation updates consumption and ends
the build. Optional USD limits require Model pricing and reserve configured input
cost. Duration includes source collection and admission waiting. Blocked budget
evidence names the limit. Each explicit retry gets fresh budgets while retaining
prior consumption evidence.
The cost accumulator uses configured input pricing. Without pricing it stays
zero, with no claim that provider usage is free; cost limits require pricing.
`providerDispatched` marks entry into the provider adapter, not confirmation that
the remote provider accepted the request.

A request failure, timeout, malformed response, or crash stops the build without
automatic retry, later batches, or partial publication. After acquiring the
released fence, the next command records interrupted build/invocation evidence as
`FAILED`/`INTERRUPTED`. Repeating a build without explicit retry returns failure.

```sh
aep semantic --index-file /state/repository.sqlite build --root /repository --revision <same-commit> --knowledge semantic-repository:1.0.0 --retry-of <failed-build-id>
```

The successor becomes the active attempt under the same deterministic key and
links to its failed predecessor. Concurrent retries reuse the successor. Failure
history stays immutable. Previously validated embeddings may be reused. A lost
provider response may require another request in the explicit successor.

## Source And Cache Contracts

Read committed regular Git blobs within the bound snapshot and source paths,
never working-tree content or symlink targets. Exclude scanner ignored directories,
vendored directories, explicit case-sensitive path globs, unsupported formats,
invalid UTF-8/control-character binary data, oversized files, and generated-file
markers in the first 4096 characters. Tracked files are not excluded merely
because a working-tree `.gitignore` matches; use `excludePaths`.

Supported formats: Python/stubs, Markdown, text, reStructuredText, TOML, JSON,
YAML. Python module-level functions/classes, including decorators, define chunk
boundaries; nested members stay in the enclosing definition. Markdown ATX headings
outside fenced code blocks define sections. Preambles and gaps remain separate.
Other formats and Python parse failures use whole-file fallback when small,
otherwise bounded groups of complete physical lines. Oversized structural chunks
also split at line boundaries, without overlap. Exclude a whole file if a line
exceeds `maxChunkBytes`. Empty files create no vector. Ranges are one-based,
inclusive physical lines; content/file digests hash exact UTF-8 bytes and endings.

Secret paths (`.env*`, credentials/secrets names, private-key suffixes) and content
matching `semantic-secrets/1` are excluded before dispatch. Content rules cover
private-key headers, common AWS/GitHub/OpenAI/Slack token forms, credential-bearing
HTTP URLs, and password/secret/API-key/access-token assignments of at least eight
characters, including quoted JSON keys. These deterministic detectors cannot
identify every credential format; configure sensitive path exclusions and review
egress scope. Scan/read failures stop the build. Detected values are not retained.

Cache keys combine raw chunk-content digest with complete embedding Model
configuration, dimensions, metric, normalization, and input-derivation version.
Paths are not added to embedding input, so unchanged content reuses vectors across
commits and renames. Revision/snapshot membership is separate. Chunker/detector,
KnowledgeBase, or Policy changes alter index configuration identity; Python parser
version is included. Chunk IDs bind path, range, file/content digests, and byte
count. Moving source or changing its file changes membership identity while
identical chunk bytes retain their reusable embedding identity.
Whole-file SHA-256 is computed once per eligible file and reused by its chunks;
hashing work grows with input size rather than input size times chunk count.
Source compiler version `semantic-chunks/2` binds normalized scope selection to
a new index configuration identity, so an earlier empty generation from an
unnormalized prefix is not reused by a new build.

## Knowledge Query Contract

`RepositoryKnowledgeProvider.query_semantic(SemanticQuery(...))` accepts a vector
from the trusted platform. `InMemoryRepositoryKnowledgeProvider` accepts optional
`semantic_index=LocalSemanticIndex(path)` and checks revision/snapshot identity
before delegation. `LocalSemanticIndex.query` implements the primitive. Old
providers fail with `SEMANTIC_UNSUPPORTED`.

Every query supplies repository, revision, snapshot, completed generation ID,
index configuration digest, embedding configuration digest, vector, `top_k`
(1..1000), finite score threshold, and `max_bytes` (2 bytes..16 MiB). The embedding
digest binds Model/provider parameters, dimensions, metric, and normalization;
The hybrid retriever carries it with its query vector. Unavailable, invalidated, or
incompatible generations fail closed. New generations leave old completed ones
valid; `LocalSemanticIndex.invalidate(id)` explicitly invalidates one. Replay
fails if it is invalidated rather than implicitly selecting a replacement.

Vectors require configured dimensions, finite numeric components, and nonzero
finite norm. Batch responses must preserve exact cardinality and zero-based input
order. Invalid batches stage no embeddings. L2 normalization is local when
configured. Cosine/dot scores sort descending with inclusive `score >= threshold`;
ties sort by exact path, start line, chunk ID. Retrieval scans the small index
exactly, without approximate-neighbor nondeterminism.

The byte budget covers compact canonical UTF-8 JSON of the candidate array,
including brackets/separators. Skip candidates that do not fit, allowing later
smaller candidates to fit, and stop at `top_k`. Budgets below two bytes fail
because even empty-array framing needs two bytes. This bound covers
metadata; no source excerpts are returned. Candidates include score, selection
reason, source range/digests, chunk ID, generation, revision/snapshot, and index/
embedding configuration digests. These do not establish planning facts or edits.

`SemanticQuery` may include `path_prefixes` and `suffixes`. Their normalized
repository scope filters candidates before count and byte selection, using path
boundaries rather than raw string prefixes. Scoped `SemanticRetrieval` records
persist `pathPrefixes` and `suffixes` as part of query identity and inspection;
historical unscoped records retain their original identity and remain readable.

`SemanticRetrieval` persists vector digest, bounds, generation/configuration,
metric, normalization, and selection. Identical successful queries reuse their
original evidence; failures remain inspectable separately. No vectors, source/
query text, raw provider bodies, exception messages, or credentials appear in
inspection. Stable outcomes include `EGRESS_DENIED`, `BUDGET_EXHAUSTED`,
`ADMISSION_BLOCKED`, `TIMEOUT`, `THROTTLED`, `ACCESS_DENIED`, `PROVIDER_FAILURE`,
`INVALID_RESPONSE`, `INTERRUPTED`, `INDEX_MISMATCH`, `INDEX_INCOMPLETE`,
`GENERATION_UNAVAILABLE`.
Task-governed query-text embeddings and hybrid Context Builder selection are
described in [hybrid context retrieval](../architecture/hybrid-context-retrieval.md).
Query evidence can be inspected through the same `semantic list`/`show` commands.

The vocabulary-mismatch fixture uses controlled vectors to prove ranking and
provenance, not live model quality.
