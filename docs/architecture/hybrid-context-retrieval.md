# Hybrid candidate context

Tasks may opt into `spec.hybridRetrieval` when requesting `candidate-files`.
The complete policy example is
[`fixtures/semantic-index/hybrid-policy.json`](../../fixtures/semantic-index/hybrid-policy.json).
Every field is explicit; changing a bound, filter, disclosure grant, generation,
or fusion parameter requires a new Task version. Existing Tasks keep lexical
retrieval. Production Resources have not been opted in.

Compose `HybridRetriever.for_execution` with the semantic index, exact resource
collection and KnowledgeBase reference, embedding provider, the shared model
admission coordinator, runtime store, and revision-bound source reader. Inject
it as `ContextBuilder(hybrid_retriever=...)`. Knowledge providers continue to
own lexical and vector queries. Agents receive advisory candidate metadata
through ContextPackage and cannot access either provider directly.

The query projection `issue-task/1` contains issue title, issue body and Task
objective. It normalizes NFC and line endings, serializes sorted canonical JSON,
and rejects inputs exceeding either query ceiling before provider dispatch.
A null issue body is treated as empty text without changing the event payload;
it shares query identity with an empty body. Other non-string bodies remain
invalid. Wheels include the shared Resource schema definitions needed to validate
disclosure Model references without a repository schema checkout.
One UTF-8 byte reserves one input token conservatively. The Task disclosure
grant names the exact repository, versioned Model and provider. A mismatch
fails before disclosure. The Model, parameters, dimensions, metric and
normalization must match the selected generation.

Lexical file hits map to indexed chunks; files outside generation membership
require a complete revision-bound reader scan and verified content digest.
Path and suffix filters apply to both sources. Canonical path, line range and
content digest identify a candidate. Reciprocal rank fusion uses exact rational
arithmetic: each source contributes `weight / (rankConstant + rank)`. Component
ties sort by path, range and digest. Up to `exactSlots` lexical path matches
precede fusion order. Remaining candidates follow fused score and identity.
The final selection skips candidates exceeding count, per-path, serialized
metadata byte or token bounds and records the exclusion reason. Candidate
metadata uses the same conservative byte-based token estimate. Candidate text
is not automatically authorized as planning evidence or an editable target.

Chunk expansion takes at most `maxPerPath` chunks per lexical file, ordered by
range and content digest, and fills the lexical chunk window in rounds across
files. Every matching file gets its first chunk before another gets a second.
This preserves later lexical files when early matches contain many chunks.
Lexical path-prefix and suffix filters apply before the file result limit, so
out-of-scope files do not consume the bounded retrieval window.
Semantic query scope is likewise applied inside the index before `top_k` and
candidate byte selection. Both providers use the same path-boundary predicate:
`src` and `src/` match `src` or its descendants, never `src-other`. Scope is
normalized for retrieval while the authored policy remains in query identity,
preserving retries and explicit replay matching for existing records.

`SemanticQuery` records are persisted in the index SQLite store, independently
of index builds. Query identity includes requesting execution, Task version,
canonical projection digest, lexical terms digest, snapshot and normalized
policy. Validated vectors are content addressed in the embedding store.
The requesting Workflow/Task budgets reserve and debit each dispatched attempt;
the shared admission coordinator bounds provider traffic. Provider failures
retain conservative charged consumption. Interrupted dispatch and terminal
failures fail closed on retry; there is no automatic redispatch of an uncertain
request. Successful query retries return the persisted mode and candidates.
An explicit replay uses successful matching query evidence from its source
execution without dispatching the embedding provider. Conflicting matching
results, missing evidence, or an unavailable/invalid stored hybrid query vector
fail closed. The replay record identifies its source with `reusedQueryId`.

Only explicitly listed generation-unavailable or index-mismatch conditions
permit lexical-only fallback. Its mode and reason are durable. A fallback
requires the revision-bound reader when generation membership cannot be used.
Disclosure denial and budget rejection never trigger fallback. Inspect records
with `aep semantic --index-file <sqlite-file> list` or `show <semantic-query-id>`;
query text, vectors and source bodies are absent from the evidence.

An admitted query waits for its reserved eligibility time and revalidates against
the original deadline before dispatch. Embeddings explicitly reserve zero output
tokens. The existing Task budget reservation is also revalidated immediately
before dispatch; budget rejection releases unused allowance atomically. Exceptions
in coordinator admission, waiting, revalidation or saving the pre-dispatch marker
also release unused execution allowance. Requests that reached provider dispatch
retain conservative consumption accounting. Input-only reservations leave output
capacity available for concurrent cognitive work. Invalid
reported input usage reconciles the dispatched attempt using its conservative
reservation and retains the original `INVALID_RESPONSE` failure.

Disclosure Model references use the shared Resource semantic-version definition,
including supported `v` prefixes, prereleases and build metadata. They still
require exact equality with the index configuration's Model reference.

ContextPackage content contains the stable retrieval projection: policy, Task
reference, source/query/vector identities, mode, ranks and selection outcomes.
Its mandatory retrieval summary stores bounded outcome counts; detailed
per-candidate outcomes remain in the durable query record.
Query runtime IDs, timestamps, budget usage and execution ownership remain in
the durable SemanticQuery record. Rebuild identity therefore compares retrieval
inputs and results across executions without depending on call timing or cost.

Implementation coverage is tracked in AEP-070. Production runtime composition,
expanded exact identifier fixtures, and interrupted reservation recovery still
require acceptance verification before the task can be marked complete.
