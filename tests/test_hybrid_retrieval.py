"""Fixed-vector hybrid selection and failure contracts."""
import json
from pathlib import Path

import pytest

from aep.embedding_provider import EmbeddingError
from aep.hybrid_retrieval import HybridRetriever, canonical_query, fuse
from aep.model_rate_limits import ProcessLocalModelAdmissionCoordinator
from aep.repository_knowledge import InMemoryRepositoryKnowledgeProvider
from test_semantic_index import setup, build, Provider, KNOWLEDGE


def policy():
    return json.loads((Path(__file__).parents[1] / "fixtures/semantic-index/hybrid-policy.json").read_text())


class Budget:
    def __init__(self):
        self.calls = []

    def preflight(self, **kw):
        self.calls.append(("reserve", kw))

    def record(self, **kw):
        self.calls.append(("debit", kw))
        return kw

    def release(self):
        self.calls.append(("release", {}))


@pytest.mark.parametrize("failure", [None, "EGRESS_DENIED", "GENERATION_UNAVAILABLE", "PROVIDER_FAILURE"])
def test_query_replay_and_inspection(setup, failure):
    record = build(setup)
    root, resources, snapshot, index = setup
    p = policy()
    p["generationId"] = record["generationId"]
    if failure == "EGRESS_DENIED":
        p["disclosure"]["provider"] = "wrong"
    if failure == "GENERATION_UNAVAILABLE":
        p["generationId"] = "missing"
    task = {"kind": "Task", "metadata": {"name": "analyze", "version": "1.0.0"},
            "spec": {"objective": "Analyze issue", "hybridRetrieval": p}}
    workflow = {"id": "workflow", "repositoryRevision": snapshot.repository_revision,
                "knowledgeGraphVersion": snapshot.snapshot_version}
    provider, budget = Provider(), Budget()
    if failure == "PROVIDER_FAILURE":
        provider.failure = EmbeddingError(failure)
    retriever = HybridRetriever(index=index, resources=resources, knowledge_ref=KNOWLEDGE,
        provider=provider, coordinator=ProcessLocalModelAdmissionCoordinator(
            requests_per_minute=100000, tokens_per_minute=100000000), budget_factory=lambda *args: budget)
    args = dict(knowledge=InMemoryRepositoryKnowledgeProvider(snapshot, semantic_index=index), task=task,
                event={"issue": {"title": "session", "body": "recover authentication"}}, workflow=workflow,
                execution={"id": "task"}, terms=("unmatched",))
    if failure:
        with pytest.raises(EmbeddingError, match=failure):
            retriever.retrieve(**args)
        evidence = [r for r in index.inspect() if r["kind"] == "SemanticQuery"][0]
        assert evidence["status"] == "FAILED"
        assert evidence["providerDispatched"] == (failure == "PROVIDER_FAILURE")
        with pytest.raises(EmbeddingError, match=failure):
            retriever.retrieve(**args)
        assert len(provider.calls) == (1 if failure == "PROVIDER_FAILURE" else 0)
        return
    first = retriever.retrieve(**args)
    assert first["mode"] == "HYBRID"
    assert first["candidates"][0]["path"] == "src/session.py"
    assert first["queryVectorDigest"]
    index.invalidate(record["generationId"])
    assert retriever.retrieve(**args) == first
    assert len(provider.calls) == 1
    assert [c[0] for c in budget.calls] == ["reserve", "debit"]
    assert index.inspect(first["id"]) == first


def test_explicit_lexical_fallback_without_generation(setup):
    from test_context_builder import InspectionReader
    root, resources, snapshot, index = setup
    p = policy()
    p["generationId"] = "missing"
    p["fallbackErrors"] = ["GENERATION_UNAVAILABLE"]
    provider = Provider()
    retriever = HybridRetriever(index=index, resources=resources, knowledge_ref=KNOWLEDGE,
        provider=provider, coordinator=ProcessLocalModelAdmissionCoordinator(
            requests_per_minute=100000, tokens_per_minute=100000000), budget_factory=lambda *args: Budget(),
        source_reader=InspectionReader(lambda path, revision, limit: (root / path).read_text()))
    result = retriever.retrieve(knowledge=InMemoryRepositoryKnowledgeProvider(snapshot),
        task={"metadata": {"name": "analyze", "version": "1.0.0"},
              "spec": {"objective": "Analyze", "hybridRetrieval": p}}, event={},
        workflow={"id": "workflow", "repositoryRevision": snapshot.repository_revision,
                  "knowledgeGraphVersion": snapshot.snapshot_version}, execution={"id": "task"}, terms=("session",))
    assert result["mode"] == "LEXICAL_ONLY"
    assert result["degradedReason"] == "GENERATION_UNAVAILABLE"
    assert result["candidates"][0]["path"] == "src/session.py"
    assert not provider.calls


@pytest.mark.parametrize("identifier", ["src/exact.py", "ResolvedAgent", "Model", "maxInputTokens", "AEP-070"])
def test_exact_lexical_regression(identifier):
    p = policy()
    p.update(maxCandidates=1, exactSlots=1)
    lexical = [{"path": identifier, "startLine": 1, "endLine": 1, "contentDigest": "sha256:fixed",
                "score": 1, "exact": True}]
    semantic = [{"path": "unrelated.py", "startLine": 1, "endLine": 1, "contentDigest": "sha256:other", "score": 1}]
    assert fuse(lexical, semantic, p)[0][0]["path"] == identifier


def test_vocabulary_mismatch():
    p = policy()
    semantic = [{"path": "src/session.py", "startLine": 1, "endLine": 2, "contentDigest": "sha256:fixed", "score": .9}]
    assert fuse([], [], p)[0] == []
    assert fuse([], semantic, p)[0][0]["path"] == "src/session.py"


def test_shared_execution_budget_reservation_and_debit():
    from aep.execution_budgets import TaskBudget, resolve_execution_budget, ExecutionBudgetExceeded
    from aep.runtime_store import InMemoryRuntimeObjectStore
    from test_context_builder import task, task_execution, workflow_execution, CREATED_AT
    store = InMemoryRuntimeObjectStore()
    t = task("analyze", ["candidate-files"])
    w, e = workflow_execution(), task_execution(t)
    store.create(w, deterministic_key="workflow")
    store.create(e, deterministic_key="task")
    resolved = resolve_execution_budget(workflow_budget={"maxModelInvocations": 1},
                                        task_budget={"maxInputTokens": 100})
    def budget():
        return TaskBudget(store=store, workflow_execution_id=w["id"], task_execution_id=e["id"],
                          task_key="Task:analyze:1.0.0", agent_key="Agent:analyze:1.0.0", resolved=resolved,
                          provider="openai", model="embedding")
    b = budget()
    b.preflight(estimated_input_tokens=50, configured_output_token_limit=0,
                configured_provider_attempts=1, timestamp=CREATED_AT)
    b.record(input_tokens=10, output_tokens=0, timestamp=CREATED_AT)
    with pytest.raises(ExecutionBudgetExceeded):
        budget().preflight(estimated_input_tokens=50, configured_output_token_limit=0,
                           configured_provider_attempts=1, timestamp=CREATED_AT)


def test_fusion_exact_protection_dedup_and_bounds():
    p = policy()
    p.update(maxCandidates=2, exactSlots=1)
    def hit(path, score, exact=False):
        return dict(path=path, startLine=1, endLine=2, contentDigest="sha256:test", score=score, exact=exact)
    lexical = [hit("exact.py", 2, True), hit("other.py", 1)]
    semantic = [hit("natural.py", 1), hit("other.py", .5)]
    a, _ = fuse(lexical, semantic, p)
    b, _ = fuse(list(reversed(lexical)), list(reversed(semantic)), p)
    assert a == b
    assert [x["path"] for x in a] == ["exact.py", "other.py"]
    assert a[1]["selectionReason"] == "BOTH"
    p["maxBytes"] = 1
    assert fuse(lexical, semantic, p)[0] == []


def test_projection_normalization_and_ceiling():
    p = policy()
    task = {"spec": {"objective": "Analyze"}}
    assert canonical_query(task, {"issue": {"title": "a\r\nb"}}, p) == canonical_query(
        task, {"issue": {"title": "a\nb"}}, p)
    p["maxQueryBytes"] = 1
    with pytest.raises(EmbeddingError, match="QUERY_LIMIT"):
        canonical_query(task, None, p)


def test_context_builder_integration():
    from test_context_builder import task, task_execution, workflow_execution, event, knowledge_provider, CREATED_AT
    from aep.context_builder import ContextBuilder
    from aep.generated_artifact_store import InMemoryGeneratedArtifactStore
    t = task("analyze", ["candidate-files"])
    t["spec"]["hybridRetrieval"] = policy()
    class Retriever:
        def retrieve(self, **kwargs):
            return {"id": "semantic-query-example", "mode": "HYBRID", "candidates": [
                {"path": "src/session.py", "startLine": 1, "endLine": 2,
                 "selectionReason": "SEMANTIC", "contentDigest": "sha256:test"}]}
    builder = ContextBuilder(repository_knowledge=knowledge_provider(),
        artifact_store=InMemoryGeneratedArtifactStore(), hybrid_retriever=Retriever())
    result = builder.build(task=t, task_execution=task_execution(t), workflow_execution=workflow_execution(),
                           event=event(), created_at=CREATED_AT)
    assert any("hybridCandidate" in e["content"] for e in result["elements"])
    assert not any("planningEvidence" in e["content"] for e in result["elements"])
