"""Task-governed hybrid candidate retrieval. Candidates confer no edit authority."""
from __future__ import annotations

from copy import deepcopy
from fractions import Fraction
import json
import math
import re
import unicodedata

from jsonschema import Draft202012Validator
from referencing import Registry, Resource as SchemaResource

from aep.embedding_provider import EmbeddingError, validate_vectors
from aep.execution_budgets import ExecutionBudgetExceeded
from aep.python_definitions import digest
from aep.semantic_index import SemanticQuery, _builder_lock, _json, _now, _schema_path


def canonical_query(task, event, policy):
    issue = (event or {}).get("issue", {})
    projection = {"version": "issue-task/1", "title": issue.get("title", ""),
                  "body": issue.get("body", ""), "objective": task["spec"]["objective"]}
    if projection["body"] is None:
        projection["body"] = ""
    if any(not isinstance(projection[k], str) for k in ("title", "body", "objective")):
        raise EmbeddingError("INVALID_QUERY")
    projection = {k: unicodedata.normalize("NFC", v.replace("\r\n", "\n").replace("\r", "\n"))
                  for k, v in projection.items()}
    text = _json(projection)
    # Conservative token reservation: one token per UTF-8 byte. Reject rather
    # than silently drop the end of an issue containing requirements.
    if len(text.encode()) > min(policy["maxQueryBytes"], policy["maxQueryTokens"]):
        raise EmbeddingError("QUERY_LIMIT")
    return text


def fuse(lexical, semantic, policy):
    """Fixed rational RRF, stable component ordering, and protected exact hits."""
    merged = {}
    for mode, hits in (("lexical", lexical), ("semantic", semantic)):
        hits = sorted(hits, key=lambda h: (-h["score"], h["path"], h["startLine"], h["endLine"], h["contentDigest"]))
        seen = set()
        for hit in hits:
            key = tuple(hit[k] for k in ("path", "startLine", "endLine", "contentDigest"))
            if key in seen:
                continue
            seen.add(key)
            item = merged.setdefault(key, {**hit, "components": {}, "exact": False})
            item["components"][mode] = {"rank": len(seen), "score": hit["score"]}
            item["exact"] |= bool(hit.get("exact"))
    def score(item):
        return sum((Fraction(policy[mode + "Weight"], policy["rankConstant"] + c["rank"])
                    for mode, c in item["components"].items()), Fraction())
    ordered = sorted(merged, key=lambda k: (-score(merged[k]), k))
    protected = sorted((k for k in merged if merged[k]["exact"]),
                       key=lambda k: (merged[k]["components"]["lexical"]["rank"], k))[:policy["exactSlots"]]
    ordered = protected + [k for k in ordered if k not in protected]
    selected, outcomes, used_bytes, used_tokens = [], [], 2, 2
    per_path = {}
    for rank, key in enumerate(ordered, 1):
        item = merged[key]
        item.update(fusedRank=rank, fusedScore=float(score(item)),
                    selectionReason="BOTH" if len(item["components"]) == 2 else next(iter(item["components"])).upper())
        size = len(_json(item).encode()) + bool(selected)
        reason = "SELECTED"
        if len(selected) >= policy["maxCandidates"]:
            reason = "CANDIDATE_LIMIT"
        elif per_path.get(item["path"], 0) >= policy["maxPerPath"]:
            reason = "SOURCE_LIMIT"
        elif used_bytes + size > policy["maxBytes"]:
            reason = "BYTE_LIMIT"
        elif used_tokens + size > policy["maxTokens"]:
            reason = "TOKEN_LIMIT"
        outcomes.append({"path": item["path"], "startLine": item["startLine"], "reason": reason})
        if reason == "SELECTED":
            selected.append(item)
            used_bytes += size
            used_tokens += size
            per_path[item["path"]] = per_path.get(item["path"], 0) + 1
    return selected, outcomes


class HybridRetriever:
    """Platform-owned query embedding and durable selection, never Agent access.

    The caller supplies the shared coordinator and requesting execution's
    TaskBudget. A required budget handle prevents accidental unaccounted calls.
    """
    def __init__(self, *, index, resources, knowledge_ref, provider, coordinator, budget_factory, source_reader=None):
        self.index, self.resources, self.knowledge_ref = index, resources, knowledge_ref
        self.provider, self.coordinator, self.budget_factory = provider, coordinator, budget_factory
        self.source_reader = source_reader
        with index._db() as db:
            db.execute("CREATE TABLE IF NOT EXISTS semantic_queries(id TEXT PRIMARY KEY, body TEXT NOT NULL)")

    @classmethod
    def for_execution(cls, *, runtime_store, index, resources, knowledge_ref, provider, coordinator, source_reader=None):
        """Compose query work with the same Workflow/Task ledgers as model work."""
        from aep.execution_budgets import TaskBudgetManager
        from aep.resource_loader import ResourceRef
        manager = TaskBudgetManager(runtime_store, resources, _now)
        def budgets(workflow, execution, task, model):
            task_resource = resources.get(ResourceRef("Task", task["metadata"]["name"], task["metadata"]["version"]))
            agent = resources.get(ResourceRef.from_mapping(task["spec"]["agentRef"]))
            model_resource = resources.get(ResourceRef("Model", model["metadata"]["name"], model["metadata"]["version"]))
            if task_resource is None or agent is None or model_resource is None:
                raise EmbeddingError("INVALID_CONFIGURATION")
            return manager.prepare(workflow_execution=workflow, task_execution=execution,
                                   task=task_resource, agent=agent, model=model_resource,
                                   initialize=False, track_unbounded=True)
        return cls(index=index, resources=resources, knowledge_ref=knowledge_ref,
                   provider=provider, coordinator=coordinator, budget_factory=budgets, source_reader=source_reader)

    def retrieve(self, *, knowledge, task, event, workflow, execution, terms):
        policy = deepcopy(task["spec"]["hybridRetrieval"])
        definitions = json.loads(_schema_path("resources/v1/resource-definitions.schema.json").read_text())
        registry = Registry().with_resource(definitions["$id"], SchemaResource.from_contents(definitions))
        Draft202012Validator(json.loads(_schema_path("resources/v1/hybrid-retrieval.schema.json").read_text()),
                             registry=registry).validate(policy)
        if policy["exactSlots"] > policy["maxCandidates"]:
            raise EmbeddingError("INVALID_CONFIGURATION")
        text = canonical_query(task, event, policy)
        ref = {"kind": "Task", **{k: task["metadata"][k] for k in ("name", "version")}}
        identity = {"taskRef": ref, "taskExecutionId": execution["id"], "workflowExecutionId": workflow["id"],
                    "revision": workflow["repositoryRevision"], "snapshot": workflow["knowledgeGraphVersion"],
                    "policy": policy, "queryDigest": digest(text), "termsDigest": digest(sorted(set(terms))),
                    "derivationVersion": "issue-task/1"}
        query_id = "semantic-query-" + digest(identity)[7:31]
        with _builder_lock(self.index.path.with_suffix(".query.lock")) as acquired:
            if not acquired:
                raise EmbeddingError("QUERY_BUSY")
            with self.index._db() as db:
                old = db.execute("SELECT body FROM semantic_queries WHERE id=?", (query_id,)).fetchone()
            if old:
                record = json.loads(old[0])
                if record["status"] == "SUCCEEDED":
                    return record
                # Interrupted dispatch is ambiguous; never repeat it implicitly.
                raise EmbeddingError(record.get("outcome", "QUERY_INCOMPLETE"))
            record = {"apiVersion": "aep.dev/v1alpha1", "kind": "SemanticQuery", "id": query_id,
                      **identity, "createdAt": _now(), "status": "RUNNING", "outcome": "QUERY_INCOMPLETE",
                      "providerDispatched": False}
            self._save(record)
            try:
                result = (self._reuse_query(record, workflow["sourceExecutionId"])
                          if workflow.get("sourceExecutionId") else
                          self._retrieve(record, knowledge, task, workflow, execution, terms, text))
                record.update(result, status="SUCCEEDED", outcome="SUCCEEDED")
            except Exception as error:
                if isinstance(error, ExecutionBudgetExceeded):
                    record["budgetDecision"] = deepcopy(error.decision)
                code = error.code if isinstance(error, EmbeddingError) else (
                    "BUDGET_EXHAUSTED" if isinstance(error, ExecutionBudgetExceeded) else (
                        "TIMEOUT" if isinstance(error, TimeoutError) else "QUERY_FAILURE"))
                record.update(status="FAILED", outcome=code)
                self._save(record)
                raise EmbeddingError(record["outcome"]) from None
            self._save(record)
            return record

    def _reuse_query(self, record, source_execution):
        """Reuse only matching evidence from the explicit replay lineage."""
        fields = ("taskRef", "revision", "snapshot", "policy", "queryDigest", "termsDigest", "derivationVersion")
        with self.index._db() as db:
            rows = db.execute("SELECT body FROM semantic_queries WHERE json_extract(body, '$.workflowExecutionId')=? ORDER BY id",
                              (source_execution,)).fetchall()
            matches = [q for row in rows if (q := json.loads(row[0]))["status"] == "SUCCEEDED"
                       and all(q.get(k) == record.get(k) for k in fields)]
            if not matches:
                raise EmbeddingError("QUERY_REPLAY_UNAVAILABLE")
            payload = ("mode", "degradedReason", "candidates", "outcomes", "queryVectorDigest", "indexBinding")
            if len({digest({k: q.get(k) for k in payload}) for q in matches}) != 1:
                raise EmbeddingError("QUERY_REPLAY_AMBIGUOUS")
            source = matches[0]
            if source["mode"] == "HYBRID":
                row = db.execute("SELECT vector FROM embeddings WHERE id=?", (source["queryVectorDigest"],)).fetchone()
                if row is None:
                    raise EmbeddingError("QUERY_REPLAY_VECTOR_UNAVAILABLE")
                vector = json.loads(row[0])
                from aep.embedding_provider import EmbeddingResponse
                binding = source["indexBinding"]
                validate_vectors(EmbeddingResponse(((0, vector),)), 1, binding["dimensions"], "none")
                if digest(vector) != source["queryVectorDigest"]:
                    raise EmbeddingError("QUERY_REPLAY_VECTOR_UNAVAILABLE")
        keys = (*payload, "modelRef", "modelConfiguration", "embeddingDigest")
        return {**{k: deepcopy(source[k]) for k in keys if k in source}, "reusedQueryId": source["id"]}

    def _save(self, record):
        Draft202012Validator(json.loads(_schema_path("runtime/v1/semanticquery.schema.json").read_text())).validate(record)
        with self.index._db() as db:
            prior = db.execute("SELECT body FROM semantic_queries WHERE id=?", (record["id"],)).fetchone()
            if prior and json.loads(prior[0])["status"] in {"SUCCEEDED", "FAILED"} and json.loads(prior[0]) != record:
                raise EmbeddingError("IMMUTABLE_EVIDENCE")
            db.execute("INSERT INTO semantic_queries VALUES(?,?) ON CONFLICT(id) DO UPDATE SET body=excluded.body",
                       (record["id"], _json(record)))

    def _retrieve(self, record, knowledge, task, workflow, execution, terms, text):
        from aep.repository_knowledge import CandidateFileQuery
        p = deepcopy(record["policy"])
        scope = CandidateFileQuery(path_prefixes=p["pathPrefixes"], suffixes=p["suffixes"])
        p["pathPrefixes"] = sorted(set(scope.path_prefixes))
        p["suffixes"] = sorted(set(scope.suffixes))
        config, model, _, embedding, configuration = self.index._resolve(self.resources, self.knowledge_ref)
        with self.index._db() as db:
            row = db.execute("SELECT body,valid FROM generations WHERE id=?", (p["generationId"],)).fetchone()
        problem = "GENERATION_UNAVAILABLE" if not row or not row[1] else None
        generation = json.loads(row[0]) if row else {}
        expected = {"repository": config["egress"]["repository"], "revision": record["revision"], "snapshot": record["snapshot"],
                    "embeddingDigest": embedding, "configurationDigest": configuration,
                    "modelRef": config["modelRef"], "dimensions": config["dimensions"],
                    "metric": config["metric"], "normalization": config["normalization"]}
        if not problem and any(generation.get(k) != v for k, v in expected.items()):
            problem = "INDEX_MISMATCH"
        record["indexBinding"] = {**expected, "generationId": p["generationId"]}
        self._save(record)
        if problem and problem not in p["fallbackErrors"]:
            raise EmbeddingError(problem)
        lexical = self._lexical(knowledge, {**record, "policy": p}, terms, generation if not problem else {})
        semantic = []
        if not problem:
            permission = p["disclosure"]
            if (permission["repository"] != generation["repository"] or permission["modelRef"] != config["modelRef"]
                    or permission["provider"] != model["spec"]["provider"]):
                raise EmbeddingError("EGRESS_DENIED")
            rate = model["spec"]["rateLimitPolicy"]
            if (rate["requestsPerMinute"] != self.coordinator.requests_per_minute or
                    rate["tokensPerMinute"] != self.coordinator.tokens_per_minute):
                raise EmbeddingError("INVALID_CONFIGURATION")
            budget = self.budget_factory(workflow, execution, task, model)
            if budget is None:
                raise EmbeddingError("BUDGET_UNAVAILABLE")
            tokens = len(text.encode())
            if hasattr(budget, "resolved"):
                record["budgetScopes"] = budget.resolved.scopes()
                self._save(record)
            budget.preflight(estimated_input_tokens=tokens, configured_output_token_limit=0,
                             configured_provider_attempts=1, timestamp=_now())
            try:
                deadline = self.index.clock() + model["spec"]["timeoutMs"] / 1000
                decision = self.coordinator.admit(now=self.index.clock(),
                    deadline=deadline,
                    estimated_input_tokens=tokens, output_token_allowance=0)
                if not decision.admitted:
                    raise EmbeddingError("ADMISSION_BLOCKED")
                while self.index.clock() < decision.eligible_at:
                    self.index.sleep(min(1.0, decision.eligible_at - self.index.clock()))
                recheck = self.coordinator.revalidate(now=self.index.clock(),
                    deadline=deadline)
                if not recheck.admitted or recheck.eligible_at > self.index.clock():
                    raise EmbeddingError("ADMISSION_BLOCKED")
                budget.revalidate(timestamp=_now())
                started = self.index.clock()
                record.update(modelRef=config["modelRef"], modelConfiguration=model["spec"],
                              embeddingDigest=embedding, reservedInputTokens=tokens, providerDispatched=True)
                self._save(record)
            except Exception:
                record["providerDispatched"] = False
                budget.release()
                raise
            response = None
            try:
                response = self.provider.embed(model=model, inputs=(text,), dimensions=config["dimensions"],
                                               timeout_ms=max(1, int((deadline-self.index.clock())*1000)))
                vector = validate_vectors(response, 1, config["dimensions"], config["normalization"])[0]
                if self.index.clock() > deadline:
                    raise EmbeddingError("TIMEOUT")
                record["queryVectorDigest"] = digest(vector)
                # Persist vector before retrieval: later recovery must never re-embed.
                with self.index._db() as db:
                    db.execute("INSERT OR IGNORE INTO embeddings VALUES(?,?)", (digest(vector), _json(vector)))
                self._save(record)
            finally:
                reported = getattr(response, "input_tokens", None)
                actual = reported if type(reported) is int and reported >= 0 else tokens
                record["consumption"] = budget.record(input_tokens=actual, output_tokens=0,
                    latency_ms=max(0, int((self.index.clock()-started)*1000)), timestamp=_now())
                self._save(record)
            self.coordinator.observe_success(now=self.index.clock(), reserved_tokens=decision.reserved_tokens,
                actual_input_tokens=actual, actual_output_tokens=0, reservation_id=decision.reservation_id)
            if actual > tokens:
                raise EmbeddingError("USAGE_EXCEEDED_RESERVATION")
            query = SemanticQuery(generation["repository"], record["revision"], record["snapshot"],
                p["generationId"], configuration, embedding, vector, p["semanticLimit"],
                p["semanticThreshold"], p["maxBytes"], tuple(p["pathPrefixes"]), tuple(p["suffixes"]))
            response = knowledge.query_semantic(query)
            Draft202012Validator(json.loads(_schema_path("runtime/v1/semanticretrieval.schema.json").read_text())).validate(response)
            if any(response.get(k) != v for k, v in {**expected, "generationId": p["generationId"]}.items() if k != "dimensions"):
                raise EmbeddingError("INDEX_MISMATCH")
            semantic = response["candidates"]
            from aep.repository_knowledge import _normalize_path
            if any(not math.isfinite(h["score"]) or h["path"] != _normalize_path(h["path"])
                   or h["endLine"] < h["startLine"] for h in semantic):
                raise EmbeddingError("INVALID_RESPONSE")
            if len(semantic) > p["semanticLimit"] or any(
                    h.get("revision") != record["revision"] or h.get("snapshot") != record["snapshot"] for h in semantic):
                raise EmbeddingError("INDEX_MISMATCH")
        selected, outcomes = fuse(lexical, [h for h in semantic if self._allowed(h, p)], p)
        return {"mode": "LEXICAL_ONLY" if problem else "HYBRID", "degradedReason": problem,
                "candidates": selected, "outcomes": outcomes}

    @staticmethod
    def _allowed(hit, policy):
        from aep.repository_knowledge import _matches_path_filters
        return _matches_path_filters(hit["path"], policy["pathPrefixes"], policy["suffixes"])

    def _lexical(self, knowledge, record, terms, generation):
        from aep.repository_knowledge import CandidateFileQuery
        p = record["policy"]
        results = knowledge.search_candidate_files(CandidateFileQuery(terms=terms, limit=p["lexicalLimit"],
            path_prefixes=p["pathPrefixes"], suffixes=p["suffixes"]))
        groups = []
        with self.index._db() as db:
            rows = db.execute("SELECT body FROM membership WHERE generation=? ORDER BY chunk_id",
                              (generation.get("id", ""),)).fetchall()
        sources = [json.loads(row[0]) for row in rows]
        for result in results:
            provenance = result.provenance
            if provenance.repository_revision != record["revision"] or provenance.snapshot_version != record["snapshot"]:
                raise EmbeddingError("INDEX_MISMATCH")
            path = provenance.source.path
            # Map file relevance to canonical indexed chunks, preserving all
            # matching lexical evidence in the same unit used by semantic search.
            matched = [source for source in sources if source["path"] == path]
            if not matched and self._allowed({"path": path}, p):
                if self.source_reader is None:
                    raise EmbeddingError("SOURCE_UNAVAILABLE")
                from hashlib import sha256
                observed = self.source_reader.inspect(path, record["revision"], max_bytes=p["maxBytes"],
                    strategy="COMPLETE_BLOB_SCAN", status_scan_bytes=p["maxBytes"])
                raw = observed.content.encode("utf-8")
                actual = sha256(raw).hexdigest()
                if len(raw) != observed.blob_size or len(raw) != observed.inspected_bytes or actual != observed.blob_sha256:
                    raise EmbeddingError("SOURCE_MISMATCH")
                matched = [{"path": path, "startLine": 1, "endLine": max(1, len(raw.splitlines())),
                            "contentDigest": "sha256:" + actual, "fileDigest": "sha256:" + actual,
                            "byteCount": len(raw)}]
            hits = []
            for source in sorted(matched, key=lambda s: (s["startLine"], s["endLine"], s["contentDigest"])):
                if source["path"] == path and self._allowed(source, p):
                    hits.append({**source, "score": result.score, "exact": any(
                        term.casefold() == path.casefold() or term.casefold() in
                        re.split(r"[^a-z0-9_-]+", path.casefold()) for term in terms),
                        "lexicalReasons": list(provenance.traversal_path),
                        "revision": record["revision"], "snapshot": record["snapshot"]})
                    if len(hits) == min(p["maxPerPath"], p["lexicalLimit"]):
                        break
            groups.append(hits)
        # Give every lexical file its first chunk before expanding any file.
        from itertools import islice
        return list(islice((group[i] for i in range(min(p["maxPerPath"], p["lexicalLimit"]))
                           for group in groups if i < len(group)), p["lexicalLimit"]))
