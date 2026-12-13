# Python Definition Index

AEP-063 adds automatic definition indexing to the platform-owned repository knowledge boundary. Agents receive selected immutable evidence through Context Builder; they do not query the index or read a checkout.

## Generated Lifecycle And Identity

`MvpRepositoryScanner.scan` rebuilds definition metadata from regular tracked `.py` and `.pyi` blobs at the requested Git commit. Existing directory exclusions apply. Working-tree edits are irrelevant. No repository code is imported or executed. Python's standard-library `ast` parses Python 3.12 syntax; parser implementation compatibility is included in the analyzer identity. Source files above 16 MiB receive `SOURCE_SIZE_LIMIT` diagnostics. Parsing and encoding errors retain file inventory evidence with diagnostics.

Definitions include classes, functions, async functions, methods, and nested definitions. Names preserve case. Qualified names follow lexical nesting: `Service.call`, then `Service.call.<locals>.helper`. Repeated definitions retain distinct source positions. Decorators belong to the materialized span; the definition line/column identifies its occurrence. Byte counts and digests describe the complete line span encoded as UTF-8, including original line endings. PEP 263 source encodings are decoded before span extraction; the committed blob also has its own byte digest.

Analyzer version 2 locates decorator openings using Python tokens, including
parenthesized and explicitly continued decorator expressions whose AST spans
start after the opening `@`. This changes the analyzer/snapshot identity; Task
retrieval limits and issue identifier extraction remain version 1.

The knowledge snapshot hashes the revision, existing inventory identity, analyzer/configuration, canonical metadata, and diagnostics. Timestamps and snapshot-derived IDs are excluded. Definition IDs hash the completed snapshot identity, path, kind, qualified name, and definition position. Parent keys are hashed before resolving enclosing-definition IDs. IDs distinguish definitions in a snapshot and can change on any revision or analyzer change; no rename continuity is promised. Existing file results and definitions share this snapshot identity. The existing `knowledgeGraphVersion` execution field carries that snapshot identity; its historical name does not imply graph traversal. Older snapshots cannot silently satisfy new execution bindings.

## Query Contract

`RepositoryKnowledgeProvider.lookup_definitions(DefinitionQuery(...))` returns immutable `KnowledgeResult` candidates plus revision/snapshot binding, ambiguous identifiers, result truncation, and diagnostics. Modes are `ID`, `QUALIFIED_NAME`, `NAME`, and `ISSUE`. An optional exact repository-relative path filters candidates. Matching is exact and case-sensitive. ISSUE mode matches simple or qualified names against identifiers extracted from normalized issue title/body.

Extractor `python-identifiers/1` finds simple and dotted identifier tokens in first-occurrence order, deduplicates them, skips tokens over 512 characters, and stops at the identifier ceiling. Ordinary prose can consume that ceiling; extraction is intentionally conservative and does not perform natural-language relevance ranking. Unmatched issues use existing bounded candidate-file retrieval. Definitions are ordered by path, line, column, kind, and qualified name. Ambiguous candidates remain explicit even when result limits omit some matches.

## Task Configuration

Enable `python-definitions` in `requiredContext` or `optionalContext` and explicitly declare `spec.definitionRetrieval`. Bounds are required; the version 1 defaults below are schema annotations and Python query defaults, not permission to omit Task configuration.

```json
{
  "version": "1",
  "mode": "ISSUE",
  "maxIdentifiers": 16,
  "maxResults": 20,
  "maxDefinitionBytes": 16384,
  "maxTotalBytes": 65536
}
```

For explicit lookup use `mode: "QUALIFIED_NAME"`, `"NAME"`, or `"ID"` with a nonempty `identifiers` array and optional `path`. ISSUE mode derives identifiers and rejects an explicit array.

| Bound | Version 1 default | Hard ceiling |
| --- | ---: | ---: |
| Identifiers | 16 | 64 |
| Results | 20 | 100 |
| Bytes per definition | 16,384 | 262,144 |
| Total materialized bytes | 65,536 | 1,048,576 |

All limits must be positive integers; booleans are invalid. ContextPackage token budgeting applies after these source bounds. Existing self-hosting Tasks remain opt-in consumers: adding this context category requires a new version of the affected Task Resource and updated referring Resources.

## Source Evidence And Inspection

The pinned checkout reader verifies exact commit identity, regular-file mode, the 16 MiB input ceiling, committed blob digest, selected span digest, and per-definition byte limit. Context Builder verifies returned source size/digest again and rejects mixed revisions or snapshots, including empty responses with mismatched bindings.

Complete definition spans are materialized. A covering selected definition absorbs nested selections and preserves their identifier reasons. A covering definition that exceeds a byte bound is omitted, allowing a smaller nested candidate to be considered independently. Source is never partially truncated or silently replaced with a whole file.

Repository context includes a `definitionRetrieval` report with configuration, extractor version, identifiers, ambiguity, truncation, bounded diagnostics, and per-candidate outcomes: `MATERIALIZED`, `COVERED`, `DEFINITION_BYTE_LIMIT`, or `TOTAL_BYTE_LIMIT`. Omitted candidates retain definition ID/path/span evidence. Diagnostic reporting is capped by `maxResults` and reports diagnostic truncation. Selected definition elements include source text, digests, locations, lookup paths, snapshot provenance, and merged identifier selection reasons.

The repository element report describes source preparation before token selection. The final report is also persisted under `selection.definitionRetrieval`, even if the optional report element is pruned. It changes prepared or covered outcomes to `TOKEN_BUDGET` when their source element is omitted. The existing `selection.discarded` records retain token estimates; mandatory context exceeding the token budget fails construction. Raw source content can be inspected using the existing explicit unsafe content inspection mode; normal inspection retains its existing redaction policy.

Normal inspection redacts ISSUE-mode `identifiers`, `ambiguousIdentifiers`, and
per-outcome `selectionReasons` because they copy issue content. Bounds, definition
IDs, locations, and outcome classifications remain inspectable. The persisted
report is unchanged and `--unsafe-debug` reveals the complete report. Explicit
operator-configured lookup modes retain their identifier metadata.

The deterministic fixture under `fixtures/python-definitions/` checks required implementation evidence and compares source bytes and source token estimates with whole-file materialization. This measures source precision, not total ContextPackage token savings: definition metadata and reports also consume tokens.

## Deferred Capabilities

The separate opt-in [relationship analyzer](repository-relationships.md) now adds
conservative imports/references, containment and advisory test/document hints.
Definition-only snapshots and lookup remain usable independently. Variables/
constants, full callers/callees, inferred test coverage, historical entities,
incremental indexing and identity continuity across revisions remain deferred.
AEP-069/AEP-070 own optional semantic indexing and hybrid retrieval. The broader
repository graph described in Repository Intelligence remains a future design.
