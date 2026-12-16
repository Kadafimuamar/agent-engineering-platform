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

    def revalidate(self, **kwargs):
        pass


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
        mode = "HYBRID"
        def retrieve(self, **kwargs):
            return {"id": "semantic-query-" + kwargs["execution"]["id"],
                "taskExecutionId": kwargs["execution"]["id"], "workflowExecutionId": kwargs["workflow"]["id"],
                "createdAt": kwargs["execution"]["createdAt"], "consumption": {"latencyMs": len(kwargs["execution"]["id"])},
                "mode": self.mode, "candidates": [
                {"path": "src/session.py", "startLine": 1, "endLine": 2,
                 "selectionReason": "SEMANTIC", "contentDigest": "sha256:test"}]}
    builder = ContextBuilder(repository_knowledge=knowledge_provider(),
        artifact_store=InMemoryGeneratedArtifactStore(), hybrid_retriever=Retriever())
    result = builder.build(task=t, task_execution=task_execution(t), workflow_execution=workflow_execution(),
                           event=event(), created_at=CREATED_AT)
    assert any("hybridCandidate" in e["content"] for e in result["elements"])
    assert not any("planningEvidence" in e["content"] for e in result["elements"])
    from aep.context_identity import context_identity
    replay_workflow, replay_execution = workflow_execution(), task_execution(t)
    replay_workflow["id"] = "workflowexecution-dddddddddddd"
    replay_execution.update(id="taskexecution-eeeeeeeeeeee", workflowExecutionId=replay_workflow["id"])
    replay_builder = ContextBuilder(repository_knowledge=knowledge_provider(),
        artifact_store=InMemoryGeneratedArtifactStore(), hybrid_retriever=Retriever(),
        expected_context_identities={("Task", "analyze", "1.0.0"): context_identity(result)})
    rebuilt = replay_builder.build(
            task=t, task_execution=replay_execution, workflow_execution=replay_workflow,
            event=event(), created_at=CREATED_AT)
    assert context_identity(rebuilt) == context_identity(result)
    from aep.context_builder import ContextInputValidationError
    Retriever.mode = "LEXICAL_ONLY"
    with pytest.raises(ContextInputValidationError, match="identity mismatch"):
        replay_builder.build(task=t, task_execution=replay_execution, workflow_execution=replay_workflow,
                             event=event(), created_at=CREATED_AT)


def retrieval_case(setup, provider=None, budget=None):
    record = build(setup)
    _, resources, snapshot, index = setup
    p = policy()
    p["generationId"] = record["generationId"]
    retriever = HybridRetriever(index=index, resources=resources, knowledge_ref=KNOWLEDGE,
        provider=provider or Provider(), coordinator=ProcessLocalModelAdmissionCoordinator(
            requests_per_minute=100000, tokens_per_minute=100000000), budget_factory=lambda *args: budget or Budget())
    args = dict(knowledge=InMemoryRepositoryKnowledgeProvider(snapshot, semantic_index=index),
        task={"metadata": {"name": "analyze", "version": "1.0.0"}, "spec": {"objective": "Analyze", "hybridRetrieval": p}},
        event={"issue": {"title": "session"}}, workflow={"id": "workflow", "repositoryRevision": snapshot.repository_revision,
        "knowledgeGraphVersion": snapshot.snapshot_version}, execution={"id": "task"}, terms=("session",))
    return retriever, args, record


def test_admitted_query_waits_within_original_deadline(setup):
    retriever, args, _ = retrieval_case(setup)
    current, waits = [0.0001], []
    def sleep(delay):
        waits.append(delay)
        current[0] += delay
    retriever.index.clock = lambda: current[0]
    retriever.index.sleep = sleep
    retriever.coordinator.admit(now=0, deadline=10, estimated_input_tokens=1, output_token_allowance=0)
    assert retriever.retrieve(**args)["status"] == "SUCCEEDED"
    assert waits and sum(waits) == pytest.approx(.0005)


@pytest.mark.parametrize("reported", [-1, True, "10", 1.5])
def test_invalid_usage_reconciles_real_execution_ledger(setup, reported):
    from aep.embedding_provider import EmbeddingResponse
    from test_execution_budgets import budget_runtime, prepare, WORKFLOW_ID
    store, workflow, execution, resources = budget_runtime(task_budget={"maxInputTokens": 100000})
    budget = prepare(store, resources, workflow, execution)
    class InvalidUsage:
        def embed(self, **kwargs):
            return EmbeddingResponse(((0, (1., 0., 0.)),), reported)
    retriever, args, _ = retrieval_case(setup, provider=InvalidUsage(), budget=budget)
    with pytest.raises(EmbeddingError, match="INVALID_RESPONSE"):
        retriever.retrieve(**args)
    evidence = next(r for r in retriever.index.inspect() if r["kind"] == "SemanticQuery")
    ledger = store.get(WORKFLOW_ID)["budgetConsumption"]["workflow"]
    assert ledger["modelInvocations"] == 1
    assert ledger["inputTokens"] == evidence["reservedInputTokens"]
    assert ledger["reservedModelInvocations"] == ledger["reservedInputTokens"] == 0


@pytest.mark.parametrize("per_path", [1, 2])
def test_chunk_expansion_preserves_later_lexical_files(setup, per_path):
    from aep.repository_knowledge import CandidateFileQuery
    retriever, args, record = retrieval_case(setup)
    p = args["task"]["spec"]["hybridRetrieval"]
    p.update(lexicalLimit=2, maxPerPath=per_path)
    with retriever.index._db() as db:
        rows = db.execute("SELECT body,embedding_id FROM membership WHERE generation=?", (record["generationId"],)).fetchall()
        body, embedding_id = next(r for r in rows if json.loads(r[0])["path"] == "docs/design.md")
        extra = json.loads(body)
        extra.update(startLine=20, endLine=21)
        db.execute("INSERT INTO membership VALUES(?,?,?,?)", (record["generationId"], "extra-chunk", embedding_id, json.dumps(extra)))
    provider = args["knowledge"]
    class Lexical:
        def search_candidate_files(self, query):
                return provider.search_candidate_files(CandidateFileQuery(terms=("design", "session"), limit=2))
    hits = retriever._lexical(Lexical(), {"policy": p, "revision": record["revision"], "snapshot": record["snapshot"]},
                              ("src/session.py",), {"id": record["generationId"]})
    assert {h["path"] for h in hits} == {"docs/design.md", "src/session.py"}
    assert {h["path"] for h in fuse(hits, [], p)[0]} == {"docs/design.md", "src/session.py"}


@pytest.mark.parametrize("scope", [{"pathPrefixes": ["src"]}, {"pathPrefixes": ["src/"]}, {"suffixes": [".py"]}])
def test_semantic_scope_precedes_result_limit(setup, scope):
    from aep.embedding_provider import EmbeddingResponse
    class QueryProvider:
        def embed(self, **kwargs):
            return EmbeddingResponse(((0, (0., 1., 0.)),), 1)
    retriever, args, _ = retrieval_case(setup, provider=QueryProvider())
    args["task"]["spec"]["hybridRetrieval"].update(semanticLimit=1, **scope)
    args["terms"] = ("not-found",)
    result = retriever.retrieve(**args)
    assert [h["path"] for h in result["candidates"]] == ["src/session.py"]
    evidence = next(r for r in retriever.index.inspect() if r["kind"] == "SemanticRetrieval")
    assert evidence.get("pathPrefixes", []) == [p.rstrip("/") for p in scope.get("pathPrefixes", [])]
    assert evidence.get("suffixes", []) == scope.get("suffixes", [])


@pytest.mark.parametrize("prefix", ["src", "src/"])
def test_retrieval_scope_respects_path_boundaries(prefix):
    p = policy()
    p["pathPrefixes"] = [prefix]
    assert HybridRetriever._allowed({"path": "src/session.py"}, p)
    assert not HybridRetriever._allowed({"path": "src-other/session.py"}, p)


@pytest.mark.parametrize("version", ["v1.0.0", "1.0.0-rc.1", "1.0.0+build.1", "v1.0.0-rc.1+build.1"])
def test_disclosure_accepts_resource_model_versions(version):
    from jsonschema import Draft202012Validator
    from referencing import Registry, Resource as SchemaResource
    from aep.semantic_index import _schema_path
    p = policy()
    p["disclosure"]["modelRef"]["version"] = version
    for root in (Path(__file__).parents[1] / "schemas", _schema_path("resources/v1/hybrid-retrieval.schema.json").parents[2]):
        schema = json.loads((root / "resources/v1/hybrid-retrieval.schema.json").read_text())
        definitions = json.loads((root / "resources/v1/resource-definitions.schema.json").read_text())
        registry = Registry().with_resource(definitions["$id"], SchemaResource.from_contents(definitions))
        Draft202012Validator(schema, registry=registry).validate(p)


@pytest.mark.parametrize("phase", ["admit", "sleep", "revalidate", "save"])
def test_admission_exceptions_release_undispatched_execution_budget(setup, phase):
    from aep.model_rate_limits import CoordinatorStateError
    from test_execution_budgets import budget_runtime, prepare, WORKFLOW_ID
    store, workflow, execution, resources = budget_runtime(task_budget={"maxInputTokens": 100000})
    budget = prepare(store, resources, workflow, execution)
    retriever, args, _ = retrieval_case(setup, budget=budget)
    def broken(*args, **kwargs):
        raise CoordinatorStateError("bad checkpoint")
    if phase == "sleep":
        retriever.index.clock = lambda: .0001
        retriever.index.sleep = broken
        retriever.coordinator.admit(now=0, deadline=10, estimated_input_tokens=1, output_token_allowance=0)
    elif phase == "save":
        save = retriever._save
        def broken_save(record):
            if record["providerDispatched"]:
                broken()
            save(record)
        retriever._save = broken_save
    else:
        setattr(retriever.coordinator, phase, broken)
    with pytest.raises(EmbeddingError, match="QUERY_FAILURE"):
        retriever.retrieve(**args)
    assert not retriever.provider.calls
    ledger = store.get(WORKFLOW_ID)["budgetConsumption"]["workflow"]
    assert ledger["reservedModelInvocations"] == ledger["reservedInputTokens"] == 0
    assert ledger["modelInvocations"] == ledger["inputTokens"] == 0
    evidence = next(r for r in retriever.index.inspect() if r["kind"] == "SemanticQuery")
    assert evidence["status"] == "FAILED" and not evidence["providerDispatched"]


def test_admission_wait_rechecks_real_elapsed_budget(setup, monkeypatch):
    import aep.hybrid_retrieval as module
    from test_execution_budgets import budget_runtime, prepare, WORKFLOW_ID, TIMESTAMP, LATER
    store, workflow, execution, resources = budget_runtime(task_budget={"maxElapsedMs": 1})
    budget = prepare(store, resources, workflow, execution)
    retriever, args, _ = retrieval_case(setup, budget=budget)
    current = [.0001]
    retriever.index.clock = lambda: current[0]
    retriever.index.sleep = lambda delay: current.__setitem__(0, current[0] + delay)
    monkeypatch.setattr(module, "_now", lambda: TIMESTAMP if current[0] == .0001 else LATER)
    retriever.coordinator.admit(now=0, deadline=10, estimated_input_tokens=1, output_token_allowance=0)
    with pytest.raises(EmbeddingError, match="BUDGET_EXHAUSTED"):
        retriever.retrieve(**args)
    assert not retriever.provider.calls
    ledger = store.get(WORKFLOW_ID)["budgetConsumption"]["workflow"]
    assert ledger["reservedInputTokens"] == ledger["reservedModelInvocations"] == ledger["modelInvocations"] == 0
    evidence = next(r for r in retriever.index.inspect() if r["kind"] == "SemanticQuery")
    assert evidence["budgetDecision"]["dimension"] == "maxElapsedMs"


@pytest.mark.parametrize("missing_vector", [False, True])
def test_explicit_execution_replay_reuses_real_query_without_provider(setup, missing_vector):
    retriever, args, _ = retrieval_case(setup)
    original = retriever.retrieve(**args)
    if missing_vector:
        with retriever.index._db() as db:
            db.execute("DELETE FROM embeddings WHERE id=?", (original["queryVectorDigest"],))
    retriever.provider.failure = EmbeddingError("PROVIDER_FAILURE")
    args["workflow"] = {**args["workflow"], "id": "replay-workflow", "sourceExecutionId": "workflow"}
    args["execution"] = {"id": "replay-task"}
    if missing_vector:
        with pytest.raises(EmbeddingError, match="QUERY_REPLAY_VECTOR_UNAVAILABLE"):
            retriever.retrieve(**args)
    else:
        replay = retriever.retrieve(**args)
        assert replay["reusedQueryId"] == original["id"] and not replay["providerDispatched"]
        assert replay["candidates"] == original["candidates"] and replay["queryVectorDigest"] == original["queryVectorDigest"]
    assert len(retriever.provider.calls) == 1


@pytest.mark.parametrize("scope", [{"pathPrefixes": ["src/"]}, {"suffixes": [".py"]}])
def test_lexical_fallback_scope_precedes_file_limit(setup, scope):
    from test_context_builder import InspectionReader
    retriever, args, _ = retrieval_case(setup)
    p = args["task"]["spec"]["hybridRetrieval"]
    p.update(generationId="missing", fallbackErrors=["GENERATION_UNAVAILABLE"], lexicalLimit=1, **scope)
    root = setup[0]
    retriever.source_reader = InspectionReader(lambda path, revision, limit: (root / path).read_text())
    args["terms"] = ("design", "session")
    result = retriever.retrieve(**args)
    assert result["mode"] == "LEXICAL_ONLY"
    assert [h["path"] for h in result["candidates"]] == ["src/session.py"]


@pytest.mark.parametrize("optional", [False, True])
def test_large_outcome_ledger_stays_out_of_mandatory_context(optional):
    from aep.context_builder import ContextBuilder
    from aep.generated_artifact_store import InMemoryGeneratedArtifactStore
    from test_context_builder import task, task_execution, workflow_execution, event, knowledge_provider, CREATED_AT
    t = task("analyze", ["task"] + ([] if optional else ["candidate-files"]))
    t["spec"].update(hybridRetrieval=policy(), inputContextTokenBudget=8000)
    if optional:
        t["spec"]["optionalContext"] = ["candidate-files"]
    class Retriever:
        def retrieve(self, **kwargs):
            return {"mode": "HYBRID", "candidates": [{"path": "src/session.py", "startLine": 1, "endLine": 2,
                "contentDigest": "sha256:test", "selectionReason": "LEXICAL"}],
                "outcomes": [{"path": "src/session.py", "reason": "SELECTED"}] + [
                    {"path": "src/rejected-" + str(i) + ".py", "reason": "CANDIDATE_LIMIT"} for i in range(1000)]}
    result = ContextBuilder(repository_knowledge=knowledge_provider(), artifact_store=InMemoryGeneratedArtifactStore(),
        hybrid_retriever=Retriever()).build(task=t, task_execution=task_execution(t), workflow_execution=workflow_execution(),
            event=event(), created_at=CREATED_AT)
    summary = next(e["content"]["hybridRetrieval"] for e in result["elements"] if "hybridRetrieval" in e["content"])
    assert summary["outcomeCounts"] == {"SELECTED": 1, "CANDIDATE_LIMIT": 1000}
    assert "outcomes" not in summary and result["tokenCount"] <= 8000


def test_null_issue_body_has_same_projection_and_query_identity_as_empty_body(setup):
    retriever, args, _ = retrieval_case(setup)
    args["event"] = {"issue": {"title": "session", "body": None}}
    result = retriever.retrieve(**args)
    assert result["status"] == "SUCCEEDED"
    assert args["event"]["issue"]["body"] is None
    assert json.loads(retriever.provider.calls[0]["inputs"][0])["body"] == ""
    args["event"] = {"issue": {"title": "session", "body": ""}}
    assert retriever.retrieve(**args) == result
    assert len(retriever.provider.calls) == 1


@pytest.mark.parametrize("body", [False, 0, [], {}])
def test_non_string_issue_bodies_still_fail_projection(body):
    with pytest.raises(EmbeddingError, match="INVALID_QUERY"):
        canonical_query({"spec": {"objective": "Analyze"}}, {"issue": {"body": body}}, policy())


def test_installed_wheel_validates_hybrid_policy_without_checkout(tmp_path):
    import os
    import shutil
    import subprocess
    import sys
    import zipfile
    root = Path(__file__).parents[1]
    project = tmp_path / "project"
    project.mkdir()
    shutil.copy2(root / "pyproject.toml", project / "pyproject.toml")
    shutil.copytree(root / "src", project / "src", ignore=shutil.ignore_patterns("__pycache__", "*.egg-info"))
    wheels = tmp_path / "wheels"
    built = subprocess.run([sys.executable, "-m", "pip", "wheel", "--no-deps", "--no-index",
        "--find-links", str(root / "deploy/validation/wheelhouse"), "--wheel-dir", str(wheels), "."],
        cwd=project, capture_output=True, text=True)
    assert built.returncode == 0, built.stdout + built.stderr
    installed = tmp_path / "site-packages"
    with zipfile.ZipFile(next(wheels.glob("*.whl"))) as wheel:
        shared = "aep/schemas/resources/v1/resource-definitions.schema.json"
        assert wheel.read(shared) == (root / "schemas/resources/v1/resource-definitions.schema.json").read_bytes()
        wheel.extractall(installed)
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    (runtime / "policy.json").write_text(json.dumps(policy()), encoding="utf-8")
    script = '''
import json
from pathlib import Path
from aep.hybrid_retrieval import HybridRetriever
from aep.semantic_index import LocalSemanticIndex, _schema_path
assert _schema_path("resources/v1/resource-definitions.schema.json").is_relative_to(Path(__import__("aep").__file__).parent)
class Retriever(HybridRetriever):
    def _retrieve(self, *args):
        return {"mode": "LEXICAL_ONLY", "degradedReason": "GENERATION_UNAVAILABLE", "candidates": [], "outcomes": []}
p = json.loads(Path("policy.json").read_text())
p["disclosure"]["modelRef"]["version"] = "v1.0.0-rc.1+build.1"
retriever = Retriever(index=LocalSemanticIndex(Path("index.sqlite")), resources=None, knowledge_ref=None,
    provider=None, coordinator=None, budget_factory=None)
result = retriever.retrieve(knowledge=None, task={"metadata": {"name": "analyze", "version": "1.0.0"},
    "spec": {"objective": "Analyze", "hybridRetrieval": p}}, event={"issue": {"title": "title only", "body": None}},
    workflow={"id": "workflow", "repositoryRevision": "rev", "knowledgeGraphVersion": "snapshot"},
    execution={"id": "task"}, terms=())
assert result["status"] == "SUCCEEDED" and not result["providerDispatched"]
'''
    completed = subprocess.run([sys.executable, "-c", script], cwd=runtime,
        env={**os.environ, "PYTHONPATH": str(installed)}, capture_output=True, text=True)
    assert completed.returncode == 0, completed.stdout + completed.stderr
