"""Trusted materialization of bounded relationship candidates, without edit authority."""

from __future__ import annotations

from dataclasses import asdict
from hashlib import sha256
import re

from aep.python_definitions import DefinitionLimits, DefinitionQuery, digest
from aep.repository_knowledge import CandidateFileQuery, FileQuery
from aep.repository_relationships import (
    BoundNode, KINDS, RelationshipBuildConfig, RelationshipNode, RelationshipResult, make_query, safe_path,
)


def prepare_relationship_context(knowledge, reader, config, event, revision, snapshot, task_ref, estimate):
    # Local import keeps Context Builder's public error types and avoids a module cycle.
    from aep.context_builder import ContextInputValidationError
    from aep.planning_evidence import PlanningEvidenceInspectionError
    try:
        query = make_query(config, event, revision, snapshot)
        response = knowledge.query_relationships(query)
        validate_response(response, query)
    except (ValueError, TypeError, KeyError, AttributeError) as error:
        raise ContextInputValidationError("invalid relationship evidence/configuration: " + str(error)) from error
    config = dict(query.config)
    candidates = list(response.nodes)
    fallback = "NONE"
    if response.capability == "UNSUPPORTED" or not candidates:
        if config["fallback"] == "EXACT_LEXICAL":
            fallback = "EXACT_LEXICAL"
            candidates = fallback_nodes(knowledge, query, event)
    report = {"version": "1", "taskRef": task_ref, "configuration": {
        k: [dict(s) for s in v] if k == "seeds" else list(v) if isinstance(v, tuple) else v
        for k, v in config.items()}, "queryDigest": digest({"revision": revision, "snapshot": snapshot,
        "configuration": {k: [dict(s) for s in v] if k == "seeds" else list(v) if isinstance(v, tuple) else v for k, v in config.items()},
        "seeds": [asdict(s) for s in query.seeds]}),
        "repositoryRevision": revision, "snapshotVersion": snapshot,
        "capability": response.capability, "producer": response.producer,
        "configurationDigest": response.configuration_digest, "seedMode": config["seedMode"],
        "seeds": [asdict(s) for s in query.seeds], "identifierTruncation": query.identifier_truncation,
        "fallback": fallback, "buildIncomplete": response.incomplete,
        "buildConfiguration": asdict(response.build_config) if response.build_config is not None else None,
        "incompletePaths": list(response.incomplete_paths), "examinedEdges": response.examined_edges,
        "reportOverflow": response.report_overflow,
        "edges": [asdict(e) for e in response.edges],
        "traversalOutcomes": [{"id": key, "reason": reason} for key, reason in response.outcomes],
        "diagnostics": [{"path": p, "reason": r} for p, r in response.diagnostics],
        "outcomes": [], "sourceBytes": 0, "categoryTokens": 0}
    # Account the covering union, but keep bounded alternatives in traversal order
    # until Context Builder knows the complete Task budget and mandatory inputs.
    elements, alternatives, used_bytes, used_tokens = [], [], 0, 0
    for candidate in candidates:
        n = candidate.node
        outcome = {"nodeId": candidate.id, "path": n.path, "startLine": n.start_line,
            "endLine": n.end_line, "depth": candidate.depth, "edgePath": list(candidate.edge_path)}
        report["outcomes"].append(outcome)
        covering = next((e for e in elements if covers(e["content"]["source"], outcome)), None)
        absorbed = [] if covering else [e for e in elements if covers(outcome, e["content"]["source"])]
        absorbed_bytes = sum(len(e["content"]["text"].encode()) for e in absorbed)
        if n.byte_count is not None and n.byte_count > config["maxUnitBytes"]:
            outcome["reason"] = "UNIT_BYTE_LIMIT"
            continue
        if not covering and n.byte_count is not None and used_bytes - absorbed_bytes + n.byte_count > config["maxTotalBytes"]:
            outcome["reason"] = "TOTAL_BYTE_LIMIT"
            continue
        if reader is None:
            raise ContextInputValidationError("relationship context requires a revision-bound source reader")
        try:
            if n.source_digest is not None and n.path.endswith((".py", ".pyi")):
                content = reader.read_definition(n.path, revision, n.start_line, n.end_line,
                    max_bytes=config["maxUnitBytes"], blob_digest=n.blob_digest, source_digest=n.source_digest)
            else:
                observed = reader.inspect(n.path, revision, max_bytes=config["maxUnitBytes"],
                    strategy="COMPLETE_BLOB_SCAN", status_scan_bytes=config["maxUnitBytes"])
                content = observed.content
                raw = content.encode("utf-8")
                if (len(raw) != observed.blob_size or len(raw) != observed.inspected_bytes or
                        sha256(raw).hexdigest() != observed.blob_sha256):
                    raise ValueError("incomplete relationship blob")
            raw = content.encode("utf-8")
            actual = "sha256:" + sha256(raw).hexdigest()
            if n.source_digest is not None and (n.source_digest != actual or n.byte_count != len(raw)):
                raise ValueError("relationship span digest/size mismatch")
            if b"\0" in raw:
                outcome["reason"] = "UNSUPPORTED"
                continue
        except PlanningEvidenceInspectionError as error:
            reason = error.metadata.get("reason")
            if reason == "SIZE_LIMIT_EXCEEDED":
                outcome["reason"] = "UNIT_BYTE_LIMIT"
                continue
            if reason in {"BINARY_CONTENT", "INVALID_UTF8"}:
                outcome["reason"] = "UNSUPPORTED"
                continue
            raise ContextInputValidationError("relationship reader binding failure") from error
        except UnicodeError:
            outcome["reason"] = "UNSUPPORTED"
            continue
        except (ValueError, OSError, AttributeError) as error:
            raise ContextInputValidationError("relationship reader binding failure") from error
        if len(raw) > config["maxUnitBytes"]:
            raise ContextInputValidationError("relationship reader exceeded unit bound")
        if not covering and used_bytes - absorbed_bytes + len(raw) > config["maxTotalBytes"]:
            outcome["reason"] = "TOTAL_BYTE_LIMIT"
            continue
        # A later file/outer definition can cover an earlier seed; charge the union once.
        source = {"path": n.path, "startLine": n.start_line, "endLine": n.end_line,
                  "symbol": n.qualified_name or None}
        absorbed = [e for e in elements if covers(source, e["content"]["source"])]
        absorbed_bytes = sum(len(e["content"]["text"].encode()) for e in absorbed)
        absorbed_tokens = sum(estimate(e) for e in absorbed)
        chain = [next(e for e in response.edges if e.id == edge_id) for edge_id in candidate.edge_path] if fallback == "NONE" else []
        element = {"type": "repository", "content": {"id": candidate.id, "source": source,
            "text": content, "sourceDigest": actual, "blobDigest": n.blob_digest,
            "complete": True, "relationshipEvidence": {"depth": candidate.depth,
                "edgePath": list(candidate.edge_path), "kinds": [e.edge.kind for e in chain],
                "confidence": "INFERRED" if any(e.edge.confidence == "INFERRED" for e in chain) else "DETERMINISTIC",
                "analysis": n.analysis, "fallback": fallback},
            "retrieval": {"snapshotVersion": snapshot, "producer": response.producer}},
            "provenance": {"actor": "context-builder", "repositoryRevision": revision,
                "knowledgeGraphVersion": snapshot, "resourceRefs": [task_ref]}}
        tokens = estimate(element)
        if covering:
            alternatives.append(element)
            outcome.update(reason="COVERED", coveringNodeId=covering["content"]["id"])
            continue
        if used_tokens - absorbed_tokens + tokens > config["maxTokens"]:
            outcome["reason"] = "TOKEN_BUDGET"
            continue
        insertion_index = min((elements.index(prior) for prior in absorbed), default=len(elements))
        for prior in absorbed:
            elements.remove(prior)
            for prior_outcome in report["outcomes"]:
                if prior_outcome.get("coveringNodeId", prior_outcome["nodeId"]) == prior["content"]["id"]:
                    prior_outcome.update(reason="COVERED", coveringNodeId=candidate.id)
        elements.insert(insertion_index, element)
        alternatives.append(element)
        used_bytes += len(raw) - absorbed_bytes
        used_tokens += tokens - absorbed_tokens
        outcome["reason"] = "MATERIALIZED"
    report.update(sourceBytes=used_bytes, categoryTokens=used_tokens)
    return alternatives, report


def covers(outer, inner):
    return (outer.get("path") == inner.get("path") and outer.get("startLine") is not None and
            inner.get("startLine") is not None and outer["startLine"] <= inner["startLine"] and
            (outer.get("endLine") is None or inner.get("endLine") is not None and outer["endLine"] >= inner["endLine"]))


def summary_element(report):
    """Small model-facing preparation report; full final evidence stays in selection."""
    counts = {}
    for outcome in [*report["traversalOutcomes"], *report["outcomes"]]:
        reason = outcome["reason"]
        counts[reason] = counts.get(reason, 0) + 1
    return {"type": "repository", "content": {"relationshipRetrieval": {
        "version": "1", "phase": "SOURCE_PREPARATION", "capability": report["capability"],
        "producer": report["producer"], "fallback": report["fallback"],
        "buildIncomplete": report["buildIncomplete"], "reportOverflow": report["reportOverflow"],
        "outcomeCounts": counts}}, "provenance": {"actor": "context-builder",
        "repositoryRevision": report["repositoryRevision"], "knowledgeGraphVersion": report["snapshotVersion"],
        "resourceRefs": [report["taskRef"]]}}


def validate_response(response, query):
    if (not isinstance(response, RelationshipResult) or response.repository_revision != query.repository_revision or
            response.snapshot_version != query.snapshot_version or
            response.capability not in {"UNSUPPORTED", "repository-relationships/1"}):
        raise ValueError("relationship response revision/snapshot/capability mismatch")
    c = query.config
    if (any(not isinstance(v, tuple) for v in (response.nodes, response.edges, response.outcomes, response.diagnostics)) or
            len(response.nodes) > min(c["maxResults"], c["maxNodes"]) or len(response.edges) > c["maxEdges"] or
            len(response.outcomes) > c["maxEdges"] or len(response.diagnostics) > c["maxEdges"]):
        raise ValueError("relationship response exceeded query bounds")
    if response.capability == "UNSUPPORTED":
        if response.nodes or response.edges:
            raise ValueError("unsupported capability returned relationships")
        return
    if not response.producer or not response.configuration_digest:
        raise ValueError("missing relationship producer/configuration")
    if (not isinstance(response.build_config, RelationshipBuildConfig) or
            tuple(c["sourceRoots"]) != response.build_config.source_roots or
            digest(asdict(response.build_config)) != response.configuration_digest or
            type(response.examined_edges) is not int or not len(response.edges) <= response.examined_edges <= c["maxEdges"] or
            len(response.incomplete_paths) > c["maxEdges"]):
        raise ValueError("invalid relationship build configuration/work bounds")
    nodes, edges = set(), set()
    for bound in response.nodes:
        n = bound.node
        validate_node(n)
        if (bound.id in nodes or bound.id != n.key or not bound.id or
                bound.repository_revision != query.repository_revision or bound.snapshot_version != query.snapshot_version or
                type(bound.depth) is not int or not 0 <= bound.depth <= c["maxHops"] or len(bound.edge_path) != bound.depth or
                n.kind not in {"FILE", "DEFINITION"} or type(n.start_line) is not int or n.start_line < 1 or
                n.end_line is not None and (type(n.end_line) is not int or n.end_line < n.start_line) or
                n.kind == "DEFINITION" and (not n.source_digest or not n.blob_digest or n.byte_count is None)):
            raise ValueError("invalid relationship node/binding")
        if bound.depth == 0 and not any((seed.path is None or seed.path == n.path) and (
                seed.mode == "PATH" and n.kind == "FILE" and seed.value == n.path or
                seed.mode == "ID" and seed.value == bound.id or
                seed.mode == "NAME" and n.kind == "DEFINITION" and seed.value == n.name or
                seed.mode == "QUALIFIED_NAME" and n.kind == "DEFINITION" and seed.value == n.qualified_name)
                for seed in query.seeds):
            raise ValueError("relationship seed does not match query")
        nodes.add(bound.id)
    for bound in response.edges:
        e = bound.edge
        safe_path(e.occurrence_path)
        if (bound.id in edges or bound.repository_revision != query.repository_revision or bound.snapshot_version != query.snapshot_version or
                bound.producer != response.producer or bound.configuration_digest != response.configuration_digest or
                e.kind not in KINDS or e.status not in {"RESOLVED", "AMBIGUOUS", "EXTERNAL", "UNRESOLVED"} or
                e.confidence not in {"DETERMINISTIC", "INFERRED"} or (e.target is not None) != (e.status == "RESOLVED") or
                e.line < 1 or e.column < 0 or e.end_line < e.line or e.end_column < 0 or len(e.candidates) > 100):
            raise ValueError("invalid relationship edge/binding")
        edges.add(bound.id)
        if e.target is not None:
            if bound.target_node is None or bound.target_node.key != e.target:
                raise ValueError("missing relationship target location")
            validate_node(bound.target_node)
            matching = next((n.node for n in response.nodes if n.id == e.target), None)
            if matching is not None and matching != bound.target_node:
                raise ValueError("conflicting relationship target metadata")
    edge_map = {e.id: e.edge for e in response.edges}
    seeds = {n.id for n in response.nodes if n.depth == 0}
    for bound in response.nodes:
        if any(i not in edges for i in bound.edge_path):
            raise ValueError("relationship path references absent edge")
        current = seeds
        for position, edge_id in enumerate(bound.edge_path):
            edge = edge_map[edge_id]
            if (edge.kind not in c["edgeKinds"] or edge.target is None or
                    edge.confidence == "INFERRED" and position < len(bound.edge_path) - 1):
                raise ValueError("invalid relationship traversal kind/resolution")
            next_nodes = set()
            if c["direction"] in {"OUTGOING", "BOTH"} and edge.source in current:
                next_nodes.add(edge.target)
            if c["direction"] in {"INCOMING", "BOTH"} and edge.target in current:
                next_nodes.add(edge.source)
            current = next_nodes
        if bound.id not in current:
            raise ValueError("relationship path does not reach selected node")


def validate_node(node):
    if not isinstance(node, RelationshipNode):
        raise ValueError("invalid relationship node type")
    safe_path(node.path)
    if (node.kind not in {"FILE", "DEFINITION"} or not re.fullmatch(r"sha256:[0-9a-f]{64}", node.key) or
            any(type(v) is not int or v < minimum for v, minimum in
                ((node.line, 1), (node.column, 0), (node.start_line, 1))) or
            node.end_line is not None and (type(node.end_line) is not int or node.end_line < node.start_line) or
            node.byte_count is not None and (type(node.byte_count) is not int or node.byte_count < 0) or
            any(v is not None and (not isinstance(v, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", v))
                for v in (node.blob_digest, node.source_digest))):
        raise ValueError("invalid relationship node identity/location/digest")


def fallback_nodes(knowledge, query, event):
    from aep.context_builder import ContextInputValidationError, _require_result_binding
    results, result_ids = [], set()
    result_limit = min(query.config["maxResults"], query.config["maxNodes"])
    for seed in query.seeds:
        if seed.mode == "PATH":
            matches = knowledge.lookup_file(FileQuery(seed.value))
        else:
            response = knowledge.lookup_definitions(DefinitionQuery((seed.value,), seed.mode, seed.path,
                DefinitionLimits(max_results=result_limit, max_definition_bytes=query.config["maxUnitBytes"],
                                 max_total_bytes=query.config["maxTotalBytes"])))
            if response.repository_revision != query.repository_revision or response.snapshot_version != query.snapshot_version:
                raise ContextInputValidationError("relationship fallback snapshot mismatch")
            matches = response.results
        _require_result_binding(matches, query.repository_revision, query.snapshot_version)
        if len(matches) > result_limit:
            raise ContextInputValidationError("relationship fallback exceeded result bound")
        for result in matches:
            if result.id not in result_ids:
                result_ids.add(result.id)
                results.append(result)
                if len(results) == result_limit:
                    break
        if len(results) == result_limit:
            break
    if not results:
        terms = tuple(s.value for s in query.seeds)
        results = list(knowledge.search_candidate_files(CandidateFileQuery(terms=terms,
            limit=result_limit)))
        _require_result_binding(results, query.repository_revision, query.snapshot_version)
        if len(results) > result_limit:
            raise ContextInputValidationError("relationship fallback exceeded result bound")
    nodes = []
    seen = set()
    for result in results:
        if result.id in seen:
            continue
        seen.add(result.id)
        a, source = result.attributes, result.provenance.source
        definition = "source_digest" in a
        node = RelationshipNode(result.id, source.path, "DEFINITION" if definition else "FILE",
            qualified_name=source.symbol or "", start_line=source.start_line or 1, end_line=source.end_line,
            blob_digest=a.get("blob_digest"), source_digest=a.get("source_digest"), byte_count=a.get("byte_count"))
        nodes.append(BoundNode(result.id, node, query.repository_revision, query.snapshot_version, 0, ()))
    return nodes
