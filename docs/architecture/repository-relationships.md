# Bounded Repository Relationship Context

AEP-087 extends Python definition indexing with an opt-in static relationship
analyzer and Context Builder category `repository-relationships`. This is a
bounded discovery aid, not a complete dependency graph, call graph, coverage
analysis, or source of edit authority. No repository code is imported/executed,
and no network service, model invocation, or graph database is required.

## Enable And Bind The Analyzer

`scanner_for_tasks` selects the analyzer from the exact Workflow Task versions.
The dogfood orchestration uses this factory before creating its knowledge
snapshot. Without the new category it returns the legacy scanner, retaining
historical snapshot identities. Consumers in one Workflow must use identical
`sourceRoots`; incompatible configurations fail before context/model dispatch.
Direct callers can use
`MvpRepositoryScanner(relationship_config=RelationshipBuildConfig())`.

The scanner reads regular tracked Python and Markdown blobs from one Git commit.
Working-tree edits, symlinks, submodules, generated/vendor directory exclusions,
installed packages, and host import paths do not supply analyzed targets.
Excluded tracked module names can explain `EXCLUDED_TARGET` diagnostics, but their
contents are never analyzed. Unrecognized generated code outside the scanner's
exclusions is not automatically detected.

Canonical graph facts, analyzer/parser identity, normalized configuration,
diagnostics, and revision participate in the new snapshot identity. Definition
and edge IDs are derived afterward. File and definition evidence share that
snapshot. There is no cross-revision rename identity or incremental indexing.
The in-memory provider builds immutable outgoing/incoming adjacency and seed
indexes once; queries do not rescan source or sort a whole adjacency list.

## Relationship Vocabulary And Limits

| Kind | Direction | Interpretation |
| --- | --- | --- |
| `CONTAINS` | File/enclosing definition to immediate definition | Exact lexical containment |
| `IMPORTS` | Containing module/definition to imported module/definition | Static import syntax/binding |
| `REFERENCES` | Containing module/definition to a supported loaded name | Conservative static binding |
| `TEST_HINT` | Implementation file to conventional test file | Inferred relevance, no coverage claim |
| `DOCUMENT_HINT` | Source file to Markdown linking to it | Inferred relevance, exact link occurrence |

Each edge has occurrence coordinates, locator, nullable target, resolution
status/reason, producer/configuration, revision and snapshot. Bound resolved
edges also include target location/digests. Python columns use AST UTF-8 byte
offsets; Markdown columns use zero-based decoded character offsets. Lines are
one-based. Markdown links have their occurrence in the document even though the
edge points from implementation to document.

`RESOLVED` targets can be traversed; `AMBIGUOUS`, `EXTERNAL`, and `UNRESOLVED`
edges cannot. Ambiguities retain bounded candidate IDs and an overflow flag.
`DETERMINISTIC` denotes supported reproducible syntax/binding evidence, not
runtime dispatch. `INFERRED` denotes advisory associations without numeric scores.

Python 3.12 AST parsing supports explicit aliased/dotted/relative imports, unique
top-level definitions, and loaded names/attributes reached through explicit
imports. `pkg/__init__.py` maps to `pkg`; multiple paths or `.py`/`.pyi` mappings
are ambiguous. Roots default to `.` and `src`; no external package discovery is
performed. Assignment/parameter shadowing, conditional/repeated bindings,
wildcard imports and closures stay unresolved. Re-exports, instance dispatch,
reflection and dynamic import evaluation are unsupported. Recognized dynamic
import syntax receives unresolved evidence. Import locators over 512 characters
remain unresolved with `IDENTIFIER_LIMIT` and bounded diagnostic text.
Function-local definitions remain
available through containment/lookup. Comprehension/lambda references are skipped
with diagnostics rather than incorrectly resolved through module bindings.
Comprehension walrus targets still shadow bindings in the enclosing scope,
including through nested comprehensions; iteration variables and lambda-body
locals do not escape.

Analyzer version 2 resolves function defaults/decorators/annotations and class
bases/decorators in their enclosing scope, while body-local bindings apply only
inside the body. Module/package binding checks are finalized after all source
facts are available, so consumer discovery order cannot hide initializer bindings.
A package's direct definition takes precedence over a same-named submodule;
assignments, unsupported re-exports and conditional bindings remain unresolved.
Explicit `import pkg.api` statements retain their module namespace, while
`from pkg import api` checks package attributes first. A regular non-package
module cannot supply an invented child module.
Analyzer version 3 checks every concrete ancestor of a dotted target, including
ancestors separated from that target by namespace directories. Non-package
ancestors produce `NON_PACKAGE_PARENT`; competing ancestors retain bounded
`DUPLICATE_PARENT_MODULE` ambiguity candidates. Unique packages and namespace
directories remain supported. Version 3 also records escaping comprehension
walrus targets before resolving enclosing-scope references.
Competing parent modules remain ambiguous even when only one defines the requested
name. Attribute traversal cannot continue through an unsupported re-export or a
resolved function/class as though it were a module.

Analyzer version 4 collects enclosing-scope assignments from nested function,
async-function and class headers, including decorators, defaults and class
keywords. Lambda defaults are also inspected, even inside comprehensions;
definition and lambda bodies remain separate scopes. Ordinary module attributes
resolve only supported direct definitions, not submodule files merely present in
the module map. `import pkg` alone cannot establish `pkg.helper`; explicit
`import pkg.helper [as h]` or `from pkg import helper` can establish that target.
Unbound attributes produce `UNBOUND_MODULE_ATTRIBUTE`; unsupported re-exports
remain unresolved.

The analyzer version changes snapshot identity; the query/report format and
capability remain version 1. Persisted version 1 through 3 producer evidence stays
readable. Rebuilds cannot silently substitute version 4 for an execution's pinned
analyzer.

Test hints use exact conventional paths documented in the
[task contract](../tasks/AEP-087-add-bounded-repository-relationship-context.md).
Document hints support inline local Markdown links with optional fragments;
images, fenced code, external/absolute/escaping paths and reference-style links
do not create hints. Other source formats retain file evidence and lexical lookup.

Build limits are 16 MiB per Python source, 1 MiB per Markdown input, 10,000 edges
per occurrence file, 250,000 edges per snapshot, 100 diagnostics per file and 100
ambiguity candidates per edge. Dense-file edge retention is bounded during
extraction. Parse/decode/size failures and capped builds retain diagnostic and
incomplete-path evidence. An empty adjacency is never proof of completeness.

## Versioned Task Configuration

Add the category to `requiredContext` or `optionalContext` and supply all fields:

```json
{
  "relationshipRetrieval": {
    "version": "1",
    "sourceRoots": [".", "src"],
    "edgeKinds": ["CONTAINS", "IMPORTS", "REFERENCES", "TEST_HINT", "DOCUMENT_HINT"],
    "direction": "BOTH",
    "seedMode": "ISSUE",
    "fallback": "EXACT_LEXICAL",
    "maxSeeds": 16,
    "maxHops": 3,
    "maxNodes": 64,
    "maxEdges": 256,
    "maxResults": 20,
    "maxUnitBytes": 16384,
    "maxTotalBytes": 65536,
    "maxTokens": 16384
  }
}
```

These values are examples, not implicit permissions/defaults. Hard ceilings are
64 seeds, 3 hops, 256 nodes, 2,048 examined adjacency entries, 100 proposed source
units, 262,144 UTF-8 bytes per unit, 1,048,576 total unique source bytes and 16,384
category tokens. `maxHops` may be zero; other limits must be positive integers.
The existing total Task input-token budget applies independently.

`ISSUE` uses AEP-063's bounded `python-identifiers/1` extraction. `EXPLICIT`
requires a `seeds` array, for example
`[{"mode":"QUALIFIED_NAME","value":"Service.handle","path":"service.py"}]`.
Other seed modes are `PATH`, `ID` and `NAME`. Exact paths bypass lexical ranking.
Ambiguous seeds retain ordered candidates under node bounds.

Traversal is breadth first with stable path/location/edge ordering, cycle
detection, and explicit hop/node/edge/result omissions. Both directions use the
same edge identity; inspecting the same edge from both endpoints still consumes
two work entries. Every examined entry counts, including unresolved, excluded
kinds and revisits. Inferred neighbors are terminal unless an independent
deterministic path also reaches them. A class method reaches its class in one
containment hop, its module in two, and a conventional test/document hint in
three; actual test imports can supply a shorter path.

## Materialization, Fallback, And Inspection

Context Builder verifies revision/snapshot/configuration, every result binding,
target metadata and traversal chain before materialization. Definition units
include their full decorators/body; module/file/hint units contain the complete
file. UTF-8 source digests follow the Python decoder, including BOM removal and
PEP 263 encodings; committed-blob digests remain separate. Empty Python modules
use a zero-byte unit at line 1. Oversized units are omitted, never truncated or
silently chunked. Later fitting units may still be included.

Covering source spans absorb nested selections and preserve category/retrieval
reasons. An oversized outer unit permits a fitting inner definition. Shared
source is serialized once across Python-definition and relationship categories;
merged context tokens are charged to the surviving element's category using the
existing estimator. Preparation retains at most `maxResults` complete candidate
alternatives in traversal order, including smaller units encountered after a
covering unit. Its aggregate byte/token accounting uses the covering union.
Optional relationship alternatives stay separate until final Task-budget
admission; a fitting seed or nested unit survives when an enclosing file exceeds
the total input budget. Only the winning complete covering units are serialized,
and final reports bind covered/omitted outcomes to the source actually included.
Byte bounds apply during preparation and token bounds during
both preparation and final selection. Mandatory exact grounding retains its
normal priority and authority. Optional outer units replace smaller mandatory
sources only when their incremental token cost fits; otherwise the smaller
required units survive. Final `sourceBytes` and category tokens charge shared
units to the surviving category rather than charging the same source twice.
A required relationship category needs at least
one complete source unit, not every neighbor; a report alone cannot satisfy it.
Required-source admission deduplicates equal/covering mandatory units before
checking total and category token costs, including when another required category
already supplies the source.

`EXACT_LEXICAL` fallback reuses bounded exact file/definition lookup, then lexical
candidates when seeds do not resolve or a historical provider lacks relationships.
It uses the original node/result/byte/token allowance. Exact results are deduplicated
by ID while accumulating seeds, so overlapping names do not consume the unique
result cap or prevent later requested definitions from being considered.
A stale/mixed response,
invalid traversal, or digest mismatch fails binding validation instead of using
fallback. `NONE` records an optional omission or fails a required missing category.
Existing seeds with no supported edges remain useful source evidence.
Binary or invalid-UTF-8 candidates reported by the pinned reader become
`UNSUPPORTED` omissions, including during fallback; later valid units can still
be selected. Revision, digest and other binding failures remain hard errors.

`selection.relationshipRetrieval` preserves the full final report even if optional
source or summary elements are pruned. It includes Task/configuration/query
identity, build limits/incompleteness, bounded edges, seed ambiguity, traversal
omissions, fallback, source outcomes, bytes and category tokens. Covered units
become `TOKEN_BUDGET` omissions when their covering source is pruned. A compact
optional `SOURCE_PREPARATION` summary supplies model-facing omission counts; the
selection report remains authoritative for final selection.

Normal inspection redacts copied seeds, unresolved expressions, candidate
locators and source bodies. `--unsafe-debug` retains the complete persisted
evidence. Replay uses existing immutable context reuse/rebuild rules; a changed
snapshot, analyzer/configuration or retrieval mode cannot silently replace the
original package.

The [deterministic fixtures](../../fixtures/repository-relationships/README.md)
include a separate versioned two-Task planning route. It receives helper/test/
document evidence without adding those neighbors to `GROUNDED_CONTEXT.targets`,
grants, writable paths, verification results or Workflow DAG nodes. Production
`.ai/` Resources are unchanged. AEP-069/AEP-070 remain optional seed/relevance
enhancements; AEP-088 and AEP-092 own grants and follow-up execution.
