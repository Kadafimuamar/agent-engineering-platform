"""Revision-bound persistent candidate index. No Agent access or edit authority.

SQLite owns atomic publication and evidence. An OS file lock fences the sole
builder across processes; readers use independent SQLite snapshots. A crash
releases the lock, allowing the next builder to terminalize interrupted work.
"""
from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import sqlite3
import time
from typing import Callable, Protocol

from jsonschema import Draft202012Validator

from aep.embedding_provider import EmbeddingError, EmbeddingProvider, PROVIDER_OUTCOMES, validate_vectors
from aep.model_rate_limits import ProcessLocalModelAdmissionCoordinator
from aep.python_definitions import digest
from aep.resource_loader import ResourceCollection, ResourceRef


API = "aep.dev/v1alpha1"


def _json(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _schema_path(relative: str) -> Path:
    source = Path(__file__).parents[2] / "schemas" / relative
    return source if source.is_file() else Path(__file__).parent / "schemas" / relative


@contextmanager
def _builder_lock(path: Path):
    """Nonblocking local-host fence, released by the OS on process death."""
    with path.open("a+b") as handle:
        acquired = False
        try:
            if os.name == "nt":
                import msvcrt
                handle.seek(0, 2)
                if handle.tell() == 0:
                    handle.write(b"0")
                    handle.flush()
                handle.seek(0)
                try:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    acquired = True
                except OSError:
                    pass
            else:
                import fcntl
                try:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    acquired = True
                except BlockingIOError:
                    pass
            yield acquired
        finally:
            if acquired:
                if os.name == "nt":
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


@dataclass(frozen=True)
class SemanticQuery:
    repository: str
    revision: str
    snapshot: str
    generation_id: str
    configuration_digest: str
    embedding_digest: str
    vector: tuple[float, ...]
    top_k: int
    score_threshold: float
    max_bytes: int
    path_prefixes: tuple[str, ...] = ()
    suffixes: tuple[str, ...] = ()


class SemanticIndex(Protocol):
    """Backend-independent advisory query contract used by knowledge providers."""

    def query(self, query: SemanticQuery) -> dict: ...


class LocalSemanticIndex:
    """Single-host SQLite backend behind the repository knowledge boundary."""

    def __init__(self, path: Path | str, *, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.clock, self.sleep = clock, sleep
        self._validators = {kind: Draft202012Validator(json.loads(
            _schema_path("runtime/v1/" + kind.lower() + ".schema.json").read_text()))
            for kind in ("SemanticIndexBuild", "EmbeddingInvocation", "SemanticRetrieval")}
        with self._db() as db:
            db.executescript("""
              CREATE TABLE IF NOT EXISTS evidence(id TEXT PRIMARY KEY, kind TEXT NOT NULL, body TEXT NOT NULL);
              CREATE TABLE IF NOT EXISTS active(build_key TEXT PRIMARY KEY, build_id TEXT NOT NULL);
              CREATE TABLE IF NOT EXISTS embeddings(id TEXT PRIMARY KEY, vector TEXT NOT NULL);
              CREATE TABLE IF NOT EXISTS generations(id TEXT PRIMARY KEY, body TEXT NOT NULL, valid INTEGER NOT NULL);
              CREATE TABLE IF NOT EXISTS membership(generation TEXT NOT NULL, chunk_id TEXT NOT NULL,
                embedding_id TEXT NOT NULL, body TEXT NOT NULL, PRIMARY KEY(generation,chunk_id));
            """)

    @contextmanager
    def _db(self):
        db = None
        try:
            db = sqlite3.connect(self.path, timeout=10)
            with db:
                yield db
        except sqlite3.Error:
            raise EmbeddingError("INDEX_UNAVAILABLE") from None
        finally:
            if db is not None:
                db.close()

    def _save(self, db, record):
        self._validators[record["kind"]].validate(record)
        prior = db.execute("SELECT body FROM evidence WHERE id=?", (record["id"],)).fetchone()
        if prior:
            previous = json.loads(prior[0])
            if previous["status"] in ("SUCCEEDED", "FAILED") and previous != record:
                raise EmbeddingError("IMMUTABLE_EVIDENCE")
        db.execute("INSERT INTO evidence VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET body=excluded.body",
                   (record["id"], record["kind"], _json(record)))

    def inspect(self, record_id: str | None = None) -> list[dict] | dict:
        with self._db() as db:
            has_queries = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='semantic_queries'").fetchone()
            if has_queries:
                rows = db.execute("SELECT body FROM semantic_queries ORDER BY id").fetchall()
                queries = [json.loads(row[0]) for row in rows]
                if record_id is not None:
                    found = next((q for q in queries if q["id"] == record_id), None)
                    if found is not None:
                        return found
            else:
                queries = []
            if record_id is not None:
                row = db.execute("SELECT body FROM evidence WHERE id=?", (record_id,)).fetchone()
                if row is None:
                    raise EmbeddingError("EVIDENCE_UNAVAILABLE")
                return json.loads(row[0])
            return sorted([json.loads(row[0]) for row in db.execute("SELECT body FROM evidence ORDER BY id")] + queries,
                          key=lambda r: r["id"])

    def invalidate(self, generation_id: str) -> None:
        with self._db() as db:
            if db.execute("UPDATE generations SET valid=0 WHERE id=?", (generation_id,)).rowcount != 1:
                raise EmbeddingError("GENERATION_UNAVAILABLE")

    def _resolve(self, resources: ResourceCollection, knowledge_ref: ResourceRef):
        knowledge = resources.get(knowledge_ref)
        if knowledge is None or knowledge.kind != "KnowledgeBase":
            raise EmbeddingError("INVALID_CONFIGURATION")
        config = deepcopy(knowledge.data["spec"].get("indexing", {}).get("semantic"))
        schema = json.loads(_schema_path("resources/v1/semantic-index.schema.json").read_text())
        if not Draft202012Validator(schema).is_valid(config):
            raise EmbeddingError("INVALID_CONFIGURATION")
        source_paths = [item["path"] for item in knowledge.data["spec"]["sources"]]
        from aep.repository_knowledge import _normalize_path
        try:
            if any(not p.strip() for p in source_paths):
                raise ValueError("empty source path")
            config["sourcePaths"] = [_normalize_path(path, allow_root=True) for path in source_paths]
        except (TypeError, ValueError):
            raise EmbeddingError("INVALID_CONFIGURATION")
        model = resources.get(ResourceRef.from_mapping(config["modelRef"]))
        if model is None or model.kind != "Model":
            raise EmbeddingError("INVALID_CONFIGURATION")
        spec = model.data["spec"]
        if not spec.get("timeoutMs") or not spec.get("rateLimitPolicy"):
            raise EmbeddingError("INVALID_CONFIGURATION")
        policies = []
        for reference in config["policyRefs"]:
            policy = resources.get(ResourceRef.from_mapping(reference))
            if policy is None or policy.kind != "Policy":
                raise EmbeddingError("INVALID_CONFIGURATION")
            policies.append(deepcopy(policy.data))
        from aep.semantic_sources import CHUNKER_VERSION, SECRET_VERSION
        embedding = digest({"model": model.data, "dimensions": config["dimensions"],
                            "metric": config["metric"], "normalization": config["normalization"],
                            "input": "exact-utf8-source/1"})
        configuration = digest({"knowledge": knowledge.data, "policies": policies,
                                "embedding": embedding, "chunker": CHUNKER_VERSION,
                                "secretDetection": SECRET_VERSION})
        return config, deepcopy(model.data), policies, embedding, configuration

    @staticmethod
    def _authorize(repository, config, model, policies):
        permission = config["egress"]
        target = {"repository": repository, "modelRef": config["modelRef"],
                  "provider": model["spec"]["provider"]}
        if any(permission[key] != value for key, value in target.items()):
            raise EmbeddingError("EGRESS_DENIED")
        evidence = {**target, "contentClasses": permission["contentClasses"], "policyRefs": config["policyRefs"]}
        for policy in policies:
            spec = policy["spec"]
            if spec["type"] != "pre-execution-capability":
                raise EmbeddingError("EGRESS_DENIED")
            for rule in spec["rules"]:
                if "repository-content-egress" not in rule.get("capabilities", []):
                    continue
                try:
                    conditions = rule.get("conditions", {})
                    Draft202012Validator.check_schema(conditions)
                    matches = Draft202012Validator(conditions).is_valid(evidence)
                except Exception:
                    raise EmbeddingError("EGRESS_DENIED") from None
                if matches and rule["effect"] != "allow":
                    raise EmbeddingError("EGRESS_DENIED")
        return {**evidence, "outcome": "ALLOW"}

    def build(self, *, root: Path, repository: str, snapshot,
              resources: ResourceCollection, knowledge_ref: ResourceRef,
              provider: EmbeddingProvider, coordinator: ProcessLocalModelAdmissionCoordinator,
              retry_of: str | None = None) -> dict:
        config, model, policies, embedding, configuration = self._resolve(resources, knowledge_ref)
        from aep.execution_checkout import RepositoryIdentity
        binding = resources.workspace.data["spec"]["repository"]
        expected = RepositoryIdentity(binding["provider"], binding["owner"], binding["name"]).canonical
        if repository != expected:
            raise EmbeddingError("REPOSITORY_MISMATCH")
        key = digest([repository, snapshot.repository_revision, snapshot.snapshot_version,
                      config["modelRef"], configuration])
        with _builder_lock(self.path.with_suffix(self.path.suffix + ".builder.lock")) as owned:
            if not owned:
                # The winning builder may still be committing its initial claim.
                # Wait only for that record, never dispatch work in this caller.
                for _ in range(40):
                    with self._db() as db:
                        active = db.execute("SELECT build_id FROM active WHERE build_key=?", (key,)).fetchone()
                    if active:
                        existing = self.inspect(active[0])
                        if existing["id"] != retry_of or existing["status"] != "FAILED":
                            return existing
                    self.sleep(0.05)
                raise EmbeddingError("BUILD_BUSY")
            with self._db() as db:
                active = db.execute("SELECT build_id FROM active WHERE build_key=?", (key,)).fetchone()
                prior = self.inspect(active[0]) if active else None
                # Holding the OS fence proves no old builder can still dispatch.
                for row in db.execute("SELECT body FROM evidence WHERE kind IN ('SemanticIndexBuild','EmbeddingInvocation')").fetchall():
                    interrupted = json.loads(row[0])
                    if interrupted["status"] == "RUNNING":
                        interrupted.update(status="FAILED", outcome="INTERRUPTED", completedAt=_now())
                        self._save(db, interrupted)
                        if prior and prior["id"] == interrupted["id"]:
                            prior = interrupted
                if prior:
                    if retry_of is None or prior["status"] != "FAILED":
                        return prior
                    if retry_of != prior["id"]:
                        # A concurrent retry may have already selected a successor.
                        if prior.get("predecessorId") == retry_of:
                            return prior
                        raise EmbeddingError("RETRY_CONFLICT")
                elif retry_of is not None:
                    raise EmbeddingError("RETRY_CONFLICT")
                attempt = prior["attempt"] + 1 if prior else 1
                record = {"apiVersion": API, "kind": "SemanticIndexBuild",
                    "id": "semantic-build-" + digest([key, attempt])[7:31], "buildKey": key,
                    "attempt": attempt, "predecessorId": prior["id"] if prior else None,
                    "repository": repository, "revision": snapshot.repository_revision,
                    "snapshot": snapshot.snapshot_version, "knowledgeRef": {"kind": knowledge_ref.kind,
                        "name": knowledge_ref.name, "version": knowledge_ref.version},
                    "modelRef": config["modelRef"], "modelConfiguration": model["spec"],
                    "configurationDigest": configuration, "embeddingDigest": embedding,
                    "dimensions": config["dimensions"], "metric": config["metric"],
                    "normalization": config["normalization"], "budgets": config["budgets"],
                    "consumption": {"files": 0, "chunks": 0, "invocations": 0, "inputTokens": 0,
                                    "costUsd": 0.0, "durationMs": 0},
                    "createdAt": _now(), "status": "RUNNING", "outcome": "RUNNING"}
                self._save(db, record)
                db.execute("INSERT INTO active VALUES(?,?) ON CONFLICT(build_key) DO UPDATE SET build_id=excluded.build_id",
                           (key, record["id"]))
            started = self.clock()
            try:
                record["authorization"] = {"outcome": "DENY", "repository": repository,
                    "permission": config["egress"], "policyRefs": config["policyRefs"]}
                record["authorization"] = self._authorize(repository, config, model, policies)
                with self._db() as db:
                    self._save(db, record)
                from aep.semantic_sources import collect_sources
                chunks, exclusions, files = collect_sources(root, snapshot, config)
                record["exclusions"] = exclusions
                record["consumption"].update(files=files, chunks=len(chunks))
                for chunk in chunks:
                    content_class = ("source" if chunk.path.lower().endswith((".py", ".pyi")) else
                        "documentation" if chunk.path.lower().endswith((".md", ".rst", ".txt")) else "configuration")
                    if content_class not in config["egress"]["contentClasses"]:
                        raise EmbeddingError("EGRESS_DENIED")
                self._embed(record, chunks, config, model, provider, coordinator, started)
                self._check_budget(record, config, started)
                generation_id = "semantic-generation-" + digest(record["id"])[7:31]
                generation = {key: record[key] for key in ("repository", "revision", "snapshot",
                    "configurationDigest", "embeddingDigest", "modelRef", "dimensions", "metric", "normalization")}
                generation.update(id=generation_id, buildId=record["id"], memberCount=len(chunks))
                # Membership, generation visibility, and terminal evidence publish together.
                with self._db() as db:
                    for chunk in chunks:
                        evidence = chunk.evidence()
                        chunk_id = digest(evidence)
                        db.execute("INSERT INTO membership VALUES(?,?,?,?)", (generation_id,
                            chunk_id, digest([embedding, chunk.content_digest]), _json(evidence)))
                    db.execute("INSERT INTO generations VALUES(?,?,1)", (generation_id, _json(generation)))
                    record.update(status="SUCCEEDED", outcome="SUCCEEDED", generationId=generation_id, completedAt=_now())
                    self._save(db, record)
            except Exception as error:
                code = error.code if isinstance(error, EmbeddingError) else "INDEX_FAILURE"
                from aep.semantic_sources import SourceBudgetExceeded
                if isinstance(error, SourceBudgetExceeded):
                    record["consumption"].update(files=error.files, chunks=error.chunks)
                    record["budgetDecision"] = error.decision
                record.pop("generationId", None)
                record.update(status="FAILED", outcome=code, completedAt=_now())
                record["consumption"]["durationMs"] = max(0, int((self.clock() - started) * 1000))
                with self._db() as db:
                    self._save(db, record)
            return deepcopy(record)

    def _check_budget(self, record, config, started, tokens=0, invocations=0):
        consumed, limits = record["consumption"], config["budgets"]
        consumed["durationMs"] = max(0, int((self.clock() - started) * 1000))
        for field, limit, delta in (("inputTokens", "maxInputTokens", tokens),
                                    ("invocations", "maxInvocations", invocations),
                                    ("files", "maxFiles", 0), ("chunks", "maxChunks", 0)):
            if consumed[field] + delta > limits[limit]:
                record["budgetDecision"] = {"outcome": "BLOCKED", "field": limit,
                    "limit": limits[limit], "consumed": consumed[field], "requested": delta}
                raise EmbeddingError("BUDGET_EXHAUSTED")
        if consumed["durationMs"] >= limits["maxDurationMs"]:
            record["budgetDecision"] = {"outcome": "BLOCKED", "field": "maxDurationMs",
                "limit": limits["maxDurationMs"], "consumed": consumed["durationMs"], "requested": 0}
            raise EmbeddingError("BUDGET_EXHAUSTED")

    def _embed(self, record, chunks, config, model, provider, coordinator, started):
        rate = model["spec"]["rateLimitPolicy"]
        if (coordinator.requests_per_minute != rate["requestsPerMinute"] or
                coordinator.tokens_per_minute != rate["tokensPerMinute"]):
            raise EmbeddingError("INVALID_CONFIGURATION")
        pending = {}
        with self._db() as db:
            for chunk in chunks:
                key = digest([record["embeddingDigest"], chunk.content_digest])
                if db.execute("SELECT 1 FROM embeddings WHERE id=?", (key,)).fetchone() is None:
                    pending.setdefault(key, chunk)
        entries = sorted(pending.items())
        deadline = started + config["budgets"]["maxDurationMs"] / 1000
        pricing = model["spec"].get("pricing")
        if "maxCostUsd" in config["budgets"] and (not pricing or pricing.get("currency") != "USD"):
            raise EmbeddingError("COST_UNAVAILABLE")
        for offset in range(0, len(entries), config["batchSize"]):
            batch = entries[offset:offset + config["batchSize"]]
            # UTF-8 byte count is a conservative token reservation, independent of
            # provider tokenizers. A provider reporting more causes terminal failure.
            tokens = sum(len(chunk.text.encode("utf-8")) for _, chunk in batch)
            invocation = {"apiVersion": API, "kind": "EmbeddingInvocation",
                "id": "embedding-" + digest([record["id"], offset])[7:31],
                "buildId": record["id"], "repository": record["repository"],
                "revision": record["revision"], "snapshot": record["snapshot"],
                "modelRef": config["modelRef"], "modelConfiguration": model["spec"],
                "embeddingDigest": record["embeddingDigest"], "createdAt": _now(),
                "inputDigests": [chunk.content_digest for _, chunk in batch],
                "reservedInputTokens": tokens, "status": "RUNNING", "outcome": "RUNNING",
                "providerDispatched": False}
            with self._db() as db:
                self._save(db, record)
                self._save(db, invocation)
            call_started = self.clock()
            try:
                self._check_budget(record, config, started, tokens, 1)
                cost = tokens * pricing["inputPerMillionTokens"] / 1_000_000 if pricing else 0.0
                if record["consumption"]["costUsd"] + cost > config["budgets"].get("maxCostUsd", math.inf):
                    record["budgetDecision"] = {"outcome": "BLOCKED", "field": "maxCostUsd",
                        "limit": config["budgets"]["maxCostUsd"],
                        "consumed": record["consumption"]["costUsd"], "requested": cost}
                    raise EmbeddingError("BUDGET_EXHAUSTED")
                decision = coordinator.admit(now=self.clock(), deadline=deadline,
                    estimated_input_tokens=tokens, output_token_allowance=0)
                invocation["admissionDelayMs"] = decision.delay_ms
                if not decision.admitted:
                    raise EmbeddingError("ADMISSION_BLOCKED")
                while self.clock() < decision.eligible_at:
                    self.sleep(min(1.0, decision.eligible_at - self.clock()))
                recheck = coordinator.revalidate(now=self.clock(), deadline=deadline)
                if not recheck.admitted or recheck.eligible_at > self.clock():
                    raise EmbeddingError("ADMISSION_BLOCKED")
                self._check_budget(record, config, started, tokens, 1)
                record["consumption"]["inputTokens"] += tokens
                record["consumption"]["invocations"] += 1
                record["consumption"]["costUsd"] += cost
                invocation["providerDispatched"] = True
                with self._db() as db:
                    self._save(db, record)
                    self._save(db, invocation)
                timeout = min(model["spec"]["timeoutMs"], max(1, int((deadline - self.clock()) * 1000)))
                dispatched_at = self.clock()
                try:
                    response = provider.embed(model=deepcopy(model), inputs=tuple(chunk.text for _, chunk in batch),
                        dimensions=config["dimensions"], timeout_ms=timeout)
                except EmbeddingError as error:
                    raise EmbeddingError(error.code if error.code in PROVIDER_OUTCOMES else "PROVIDER_FAILURE") from None
                vectors = validate_vectors(response, len(batch), config["dimensions"], config["normalization"])
                if self.clock() - dispatched_at > timeout / 1000:
                    raise EmbeddingError("TIMEOUT")
                invocation["reportedInputTokens"] = response.input_tokens
                if response.input_tokens is not None and response.input_tokens > tokens:
                    extra = response.input_tokens - tokens
                    record["consumption"]["inputTokens"] += extra
                    if pricing:
                        record["consumption"]["costUsd"] += extra * pricing["inputPerMillionTokens"] / 1_000_000
                    raise EmbeddingError("USAGE_EXCEEDED_RESERVATION")
                invocation.update(status="SUCCEEDED", outcome="SUCCEEDED", completedAt=_now(),
                                  durationMs=max(0, int((self.clock() - call_started) * 1000)))
                coordinator.observe_success(now=self.clock(), reserved_tokens=decision.reserved_tokens,
                    actual_input_tokens=response.input_tokens if response.input_tokens is not None else tokens,
                    actual_output_tokens=0, reservation_id=decision.reservation_id)
                with self._db() as db:
                    for (key, _), vector in zip(batch, vectors):
                        db.execute("INSERT OR IGNORE INTO embeddings VALUES(?,?)", (key, _json(vector)))
                    self._save(db, invocation)
            except Exception as error:
                code = error.code if isinstance(error, EmbeddingError) else (
                    "TIMEOUT" if isinstance(error, TimeoutError) else "PROVIDER_FAILURE")
                invocation.update(status="FAILED", outcome=code, completedAt=_now(),
                                  durationMs=max(0, int((self.clock() - call_started) * 1000)))
                with self._db() as db:
                    self._save(db, invocation)
                    self._save(db, record)
                raise EmbeddingError(code) from None

    def query(self, query: SemanticQuery) -> dict:
        if not isinstance(query, SemanticQuery) or not all(isinstance(value, str) and value for value in (
                query.repository, query.revision, query.snapshot, query.generation_id,
                query.configuration_digest, query.embedding_digest)):
            raise EmbeddingError("INVALID_QUERY")
        from aep.repository_knowledge import CandidateFileQuery, _matches_path_filters
        try:
            scope = CandidateFileQuery(path_prefixes=query.path_prefixes, suffixes=query.suffixes)
        except (ValueError, TypeError):
            raise EmbeddingError("INVALID_QUERY") from None
        if (type(query.top_k) is not int or not 1 <= query.top_k <= 1000 or
                type(query.max_bytes) is not int or not 2 <= query.max_bytes <= 16 * 1024 * 1024 or
                type(query.score_threshold) not in (int, float) or not math.isfinite(query.score_threshold)):
            raise EmbeddingError("INVALID_QUERY")
        evidence = {"apiVersion": API, "kind": "SemanticRetrieval", "createdAt": _now(),
            "repository": query.repository, "revision": query.revision, "snapshot": query.snapshot,
            "generationId": query.generation_id, "configurationDigest": query.configuration_digest,
            "embeddingDigest": query.embedding_digest,
            "topK": query.top_k, "scoreThreshold": query.score_threshold, "maxBytes": query.max_bytes}
        if scope.path_prefixes or scope.suffixes:
            evidence.update(pathPrefixes=list(scope.path_prefixes), suffixes=list(scope.suffixes))
        try:
            evidence["queryVectorDigest"] = digest(query.vector)
        except (ValueError, TypeError):
            raise EmbeddingError("INVALID_QUERY") from None
        evidence["id"] = "semantic-retrieval-" + digest({k: v for k, v in evidence.items() if k != "createdAt"})[7:31]
        try:
            with self._db() as db:
                db.execute("BEGIN")
                row = db.execute("SELECT body,valid FROM generations WHERE id=?", (query.generation_id,)).fetchone()
                if row is None or not row[1]:
                    raise EmbeddingError("GENERATION_UNAVAILABLE")
                generation = json.loads(row[0])
                count = db.execute("SELECT count(*) FROM membership WHERE generation=?", (query.generation_id,)).fetchone()[0]
                if count != generation["memberCount"]:
                    raise EmbeddingError("INDEX_INCOMPLETE")
                for field, requested in (("repository", query.repository), ("revision", query.revision),
                        ("snapshot", query.snapshot), ("configurationDigest", query.configuration_digest),
                        ("embeddingDigest", query.embedding_digest)):
                    if generation[field] != requested:
                        raise EmbeddingError("INDEX_MISMATCH")
                from aep.embedding_provider import EmbeddingResponse
                vector = validate_vectors(EmbeddingResponse(((0, query.vector),)), 1,
                    generation["dimensions"], generation["normalization"])[0]
                candidates = []
                for chunk_id, body, raw_vector in db.execute("SELECT m.chunk_id,m.body,e.vector FROM membership m LEFT JOIN embeddings e ON e.id=m.embedding_id WHERE m.generation=?", (query.generation_id,)):
                    if raw_vector is None:
                        raise EmbeddingError("INDEX_INCOMPLETE")
                    source, stored = json.loads(body), json.loads(raw_vector)
                    stored = validate_vectors(EmbeddingResponse(((0, stored),)), 1, generation["dimensions"], "none")[0]
                    score = math.fsum(a * b for a, b in zip(vector, stored))
                    if generation["metric"] == "cosine":
                        score /= math.hypot(*vector) * math.hypot(*stored)
                    if not math.isfinite(score):
                        raise EmbeddingError("INVALID_SCORE")
                    if score >= query.score_threshold and _matches_path_filters(source["path"], scope.path_prefixes, scope.suffixes):
                        candidates.append({**source, "chunkId": chunk_id, "score": score,
                            "selectionReason": "SEMANTIC_SIMILARITY", "generationId": query.generation_id,
                            "revision": query.revision, "snapshot": query.snapshot,
                            "embeddingDigest": query.embedding_digest, "configurationDigest": query.configuration_digest})
                candidates.sort(key=lambda c: (-c["score"], c["path"], c["startLine"], c["chunkId"]))
                selected = []
                used = 2
                for candidate in candidates:
                    size = len(_json(candidate).encode("utf-8")) + (1 if selected else 0)
                    if used + size > query.max_bytes:
                        continue
                    selected.append(candidate)
                    used += size
                    if len(selected) == query.top_k:
                        break
                evidence.update(status="SUCCEEDED", outcome="SUCCEEDED", candidates=selected,
                    metric=generation["metric"], normalization=generation["normalization"],
                    modelRef=generation["modelRef"], truncated=len(selected) < len(candidates))
        except Exception as error:
            code = error.code if isinstance(error, EmbeddingError) else "QUERY_FAILURE"
            evidence.update(status="FAILED", outcome=code)
            evidence["id"] = "semantic-retrieval-" + digest([evidence["id"], code])[7:31]
            with self._db() as db:
                db.execute("BEGIN IMMEDIATE")
                if not db.execute("SELECT 1 FROM evidence WHERE id=?", (evidence["id"],)).fetchone():
                    self._save(db, evidence)
            raise EmbeddingError(code) from None
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            # Identical logical retrievals preserve the first persisted selection.
            old = db.execute("SELECT body FROM evidence WHERE id=?", (evidence["id"],)).fetchone()
            if old and json.loads(old[0])["status"] == "SUCCEEDED":
                return json.loads(old[0])
            self._save(db, evidence)
        return evidence


def build_from_repository(*, index_file: Path, root: Path, revision: str,
                          knowledge: str, api_key: str, retry_of: str | None = None) -> dict:
    """Explicit single-worker operator entry point; no background indexing."""
    from aep.embedding_provider import OpenAIEmbeddingProvider
    from aep.execution_checkout import RepositoryIdentity
    from aep.repository_knowledge import MvpRepositoryScanner
    from aep.resource_loader import ResourceLoader
    try:
        name, version = knowledge.split(":")
        resources = ResourceLoader(root, schema_root=os.environ.get("AEP_RESOURCE_SCHEMA_ROOT")).load()
        reference = ResourceRef("KnowledgeBase", name, version)
        index = LocalSemanticIndex(index_file)
        config, model, _, _, _ = index._resolve(resources, reference)
        binding = resources.workspace.data["spec"]["repository"]
        repository = RepositoryIdentity(binding["provider"], binding["owner"], binding["name"]).canonical
        snapshot = MvpRepositoryScanner().scan(root, revision=revision)
    except Exception:
        raise EmbeddingError("INVALID_CONFIGURATION") from None
    if model["spec"]["provider"] != "openai" or not api_key.strip():
        raise EmbeddingError("INVALID_CONFIGURATION")
    rate = model["spec"]["rateLimitPolicy"]
    coordinator = ProcessLocalModelAdmissionCoordinator(
        requests_per_minute=rate["requestsPerMinute"], tokens_per_minute=rate["tokensPerMinute"],
        state_path=index_file.with_suffix(index_file.suffix + ".admission.json"))
    return index.build(root=root, repository=repository, snapshot=snapshot, resources=resources,
        knowledge_ref=reference, provider=OpenAIEmbeddingProvider(api_key), coordinator=coordinator,
        retry_of=retry_of)
