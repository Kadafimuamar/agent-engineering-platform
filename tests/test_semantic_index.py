"""AEP-069 acceptance tests use committed repositories and durable local state."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
import io
from pathlib import Path
import subprocess
from threading import Event

import pytest
from jsonschema import Draft202012Validator

from aep.embedding_provider import EmbeddingError, EmbeddingResponse, OpenAIEmbeddingProvider
from aep.inspection_cli import main
from aep.model_provider_runtime import ProviderHttpResponse, UrllibProviderTransport
from aep.model_rate_limits import ProcessLocalModelAdmissionCoordinator
from aep.repository_knowledge import MvpRepositoryScanner, InMemoryRepositoryKnowledgeProvider
from aep.resource_loader import ResourceLoader, ResourceRef
from aep.semantic_index import LocalSemanticIndex, SemanticQuery
from aep.semantic_sources import _chunks

ROOT = Path(__file__).parents[1]
FIXTURES = ROOT / "fixtures/semantic-index"
KNOWLEDGE = ResourceRef("KnowledgeBase", "semantic-repository", "1.0.0")


def git(root, *args):
    return subprocess.run(("git", "-C", str(root), *args), check=True, capture_output=True).stdout.decode().strip()


def write(root, path, value):
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(value, encoding="utf-8", newline="")


def commit(root):
    git(root, "add", ".")
    git(root, "-c", "user.name=AEP", "-c", "user.email=aep@example.invalid",
        "commit", "--allow-empty", "-qm", "Fixture")
    return git(root, "rev-parse", "HEAD")


def resources(root, mutate=None, policies=()):
    knowledge = json.loads((FIXTURES / "knowledgebase.json").read_text())
    if mutate:
        mutate(knowledge["spec"]["indexing"]["semantic"])
    write(root, ".ai/knowledge/semantic.yaml", json.dumps(knowledge))
    write(root, ".ai/models/embedding.yaml", (FIXTURES / "model.json").read_text())
    write(root, ".ai/workspace.yaml", json.dumps({"apiVersion": "aep.dev/v1alpha1", "kind": "Workspace",
        "metadata": {"name": "widgets", "version": "1.0.0"},
        "spec": {"repository": {"provider": "github", "owner": "acme", "name": "widgets", "defaultBranch": "main"},
                 "resourceDiscovery": {"root": ".ai"}}}))
    for policy in policies:
        write(root, ".ai/policies/" + policy["metadata"]["name"] + ".yaml", json.dumps(policy))
    return ResourceLoader(root).load()


class Provider:
    def __init__(self, failure=None):
        self.calls = []
        self.failure = failure

    def embed(self, **request):
        self.calls.append(request)
        if self.failure:
            raise self.failure
        vectors = []
        for i, text in enumerate(request["inputs"]):
            # Controlled recorded semantic vectors: the query shares no lexical
            # words with the relevant implementation. This is not a live recall benchmark.
            vector = (1.0, 0.0, 0.0) if "session" in text else (0.0, 1.0, 0.0)
            vectors.append((i, vector))
        return EmbeddingResponse(tuple(vectors), 1)


@pytest.fixture
def setup(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q")
    collection = resources(root)
    write(root, "src/session.py", "def restore_session():\n    return persisted_state\n")
    write(root, "docs/design.md", "# Design\nLayout description.\n")
    commit(root)
    snapshot = MvpRepositoryScanner().scan(root, revision="HEAD")
    index = LocalSemanticIndex(tmp_path / "index.sqlite")
    return root, collection, snapshot, index


def build(setup, provider=None, retry_of=None, **kwargs):
    root, collection, snapshot, index = setup
    coordinator = ProcessLocalModelAdmissionCoordinator(requests_per_minute=100000, tokens_per_minute=100000000)
    return index.build(root=root, repository="github:acme/widgets", snapshot=snapshot,
        resources=collection, knowledge_ref=KNOWLEDGE, provider=provider or Provider(),
        coordinator=coordinator, retry_of=retry_of, **kwargs)


def query(record, **kwargs):
    return SemanticQuery(**{**dict(repository=record["repository"], revision=record["revision"],
        snapshot=record["snapshot"], generation_id=record["generationId"],
        configuration_digest=record["configurationDigest"], embedding_digest=record["embeddingDigest"],
        vector=(1.0, 0.0, 0.0), top_k=10, score_threshold=-1, max_bytes=100000), **kwargs})


def test_local_query_provenance_schema_and_inspection(setup, capsys):
    provider = Provider()
    result = build(setup, provider)
    assert result["status"] == "SUCCEEDED", result
    index = LocalSemanticIndex(setup[3].path)
    knowledge = InMemoryRepositoryKnowledgeProvider(setup[2], semantic_index=index)
    mismatch = json.loads((FIXTURES / "vocabulary-mismatch.json").read_text())
    candidates = knowledge.query_semantic(query(result, top_k=mismatch["topK"], vector=tuple(mismatch["queryVector"])))["candidates"]
    assert [c["path"] for c in candidates] == [mismatch["expectedPath"]]
    import re
    issue_words = set(re.findall(r"[a-z_]+", mismatch["issue"].lower()))
    source_words = set(re.findall(r"[a-z_]+", " ".join(provider.calls[0]["inputs"]).lower()))
    assert not issue_words & source_words
    assert candidates[0]["selectionReason"] == "SEMANTIC_SIMILARITY"
    assert not {"intendedFiles", "planningPredicates", "editableTargets"} & candidates[0].keys()
    records = index.inspect()
    for record in records:
        if record["kind"] in {"SemanticIndexBuild", "EmbeddingInvocation"}:
            schema = json.loads((ROOT / "schemas/runtime/v1" / (record["kind"].lower() + ".schema.json")).read_text())
            Draft202012Validator(schema).validate(record)
    serialized = json.dumps(records)
    assert "return persisted_state" not in serialized
    assert main(["--output", "json", "semantic", "--index-file", str(index.path), "show", result["id"]]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "SUCCEEDED"


def test_revision_membership_reuse_rename_delete_add_and_dirty_checkout(setup):
    root, collection, first_snapshot, index = setup
    provider = Provider()
    first = build(setup, provider)
    calls = len(provider.calls)
    (root / "src/session.py").rename(root / "src/cache.py")
    (root / "docs/design.md").unlink()
    write(root, "src/new.py", "def fresh():\n    return 42\n")
    commit(root)
    snapshot = MvpRepositoryScanner().scan(root, revision="HEAD")
    write(root, "src/cache.py", "DIRTY WORKTREE CONTENT")
    second = build((root, collection, snapshot, index), provider)
    assert second["status"] == "SUCCEEDED"
    assert len(provider.calls) == calls + 1
    assert not any("restore_session" in text for call in provider.calls[calls:] for text in call["inputs"])
    assert {c["path"] for c in index.query(query(second))["candidates"]} == {"src/cache.py", "src/new.py"}
    assert {c["path"] for c in index.query(query(first))["candidates"]} == {"src/session.py", "docs/design.md"}
    with pytest.raises(EmbeddingError, match="INDEX_MISMATCH"):
        index.query(query(first, revision=snapshot.repository_revision))
    previous_digest = next(c["contentDigest"] for c in index.query(query(second))["candidates"] if c["path"] == "src/cache.py")
    write(root, "src/cache.py", "def restore_session():\n    return refreshed_state\n")
    commit(root)
    third_snapshot = MvpRepositoryScanner().scan(root, revision="HEAD")
    third = build((root, collection, third_snapshot, index), provider)
    assert third["status"] == "SUCCEEDED"
    changed = next(c for c in index.query(query(third))["candidates"] if c["path"] == "src/cache.py")
    assert changed["contentDigest"] != previous_digest
    assert len(provider.calls) == calls + 2


@pytest.mark.parametrize("failure,code", [(TimeoutError("private provider body"), "TIMEOUT"),
    (RuntimeError("secret-credential"), "PROVIDER_FAILURE"), (EmbeddingError("THROTTLED"), "THROTTLED")])
def test_failure_is_terminal_explicit_retry_supersedes_without_erasing(setup, failure, code):
    provider = Provider(failure)
    failed = build(setup, provider)
    assert failed["outcome"] == code
    assert len(provider.calls) == 1
    assert build(setup, provider) == failed
    assert len(provider.calls) == 1
    successor = build(setup, Provider(), retry_of=failed["id"])
    assert successor["status"] == "SUCCEEDED"
    assert successor["predecessorId"] == failed["id"]
    assert successor["attempt"] == 2
    assert setup[3].inspect(failed["id"]) == failed
    assert "secret-credential" not in json.dumps(setup[3].inspect())
    assert "private provider body" not in json.dumps(setup[3].inspect())


@pytest.mark.parametrize("vectors", [(), ((1, (1., 0., 0.)),), ((0, (1.,)),),
    ((0, (float("nan"), 0., 1.)),), ((0, (0., 0., 0.)),), ((0, (True, 0., 1.)),)])
def test_invalid_responses_never_publish(setup, vectors):
    class Bad(Provider):
        def embed(self, **request):
            return EmbeddingResponse(vectors)
    failed = build(setup, Bad())
    assert failed["outcome"] == "INVALID_RESPONSE"
    with setup[3]._db() as db:
        assert db.execute("SELECT count(*) FROM generations").fetchone()[0] == 0


@pytest.mark.parametrize("change,code", [
    (lambda c: c["egress"].update(repository="github:other/widgets"), "EGRESS_DENIED"),
    (lambda c: c["egress"].update(contentClasses=[]), "EGRESS_DENIED"),
    (lambda c: c["budgets"].update(maxInputTokens=1), "BUDGET_EXHAUSTED"),
    (lambda c: c["budgets"].update(maxFiles=1), "BUDGET_EXHAUSTED"),
    (lambda c: c["budgets"].update(maxCostUsd=0.000000001), "BUDGET_EXHAUSTED")])
def test_precall_authorization_and_budget_blocks(setup, change, code):
    root, _, snapshot, index = setup
    collection = resources(root, change)
    provider = Provider()
    result = build((root, collection, snapshot, index), provider)
    assert result["outcome"] == code
    assert not provider.calls
    assert result["consumption"]["invocations"] == 0
    if code == "BUDGET_EXHAUSTED":
        assert result["budgetDecision"]["outcome"] == "BLOCKED"


def test_policy_deny_wins_over_allow(setup):
    root, _, snapshot, index = setup
    reference = {"kind": "Policy", "name": "egress", "version": "1.0.0"}
    policy = {"apiVersion": "aep.dev/v1alpha1", "kind": "Policy", "metadata": {"name": "egress", "version": "1.0.0"},
        "spec": {"type": "pre-execution-capability", "rules": [
            {"effect": "allow", "capabilities": ["repository-content-egress"]},
            {"effect": "deny", "capabilities": ["repository-content-egress"],
             "conditions": {"properties": {"repository": {"const": "github:acme/widgets"}}}}]}}
    collection = resources(root, lambda c: c.update(policyRefs=[reference]), policies=[policy])
    provider = Provider()
    assert build((root, collection, snapshot, index), provider)["outcome"] == "EGRESS_DENIED"
    assert not provider.calls


def test_exclusions_and_scoped_sources(setup):
    root, collection, _, index = setup
    content = {"src/.env": "example", "src/credentials.json": "example", "src/binary.py": "\0bad",
        "src/private/file.py": "confidential", "vendor/v.py": "vendor", "src/generated.py": "# @generated\nx=1",
        "src/huge.py": "x" * 1048577, "src/unknown.xyz": "unsupported", "elsewhere/unlisted.py": "unlisted",
        "src/leak.py": "api_key = '" + "a" * 30 + "'\n"}
    for path, text in content.items():
        write(root, path, text)
    commit(root)
    snapshot = MvpRepositoryScanner().scan(root, revision="HEAD")
    provider = Provider()
    result = build((root, collection, snapshot, index), provider)
    assert result["status"] == "SUCCEEDED", result
    paths = {c["path"] for c in index.query(query(result))["candidates"]}
    assert paths == {"src/session.py", "docs/design.md"}
    assert {e["reason"] for e in result["exclusions"]} >= {"SENSITIVE_PATH", "BINARY", "GENERATED", "OVERSIZED", "SECRET_CONTENT", "IGNORED", "UNSUPPORTED"}
    assert "a" * 30 not in json.dumps(index.inspect())


def test_build_single_flight_and_concurrent_reader(setup):
    first = build(setup)
    root, collection, _, index = setup
    write(root, "src/addition.py", "def added():\n    return 10\n")
    commit(root)
    snapshot = MvpRepositoryScanner().scan(root, revision="HEAD")
    entered, release = Event(), Event()
    class Blocking(Provider):
        def embed(self, **request):
            entered.set()
            assert release.wait(10)
            return super().embed(**request)
    provider = Blocking()
    current = (root, collection, snapshot, index)
    with ThreadPoolExecutor() as pool:
        future = pool.submit(build, current, provider)
        try:
            assert entered.wait(10)
            assert index.query(query(first))["status"] == "SUCCEEDED"
            duplicate = build(current, provider)
            assert duplicate["status"] == "RUNNING"
            assert "generationId" not in duplicate
            with index._db() as db:
                assert db.execute("SELECT count(*) FROM generations").fetchone()[0] == 1
        finally:
            release.set()
        complete = future.result()
    assert complete["status"] == "SUCCEEDED"
    assert duplicate["id"] == complete["id"]
    assert len(provider.calls) == 1


def test_crash_recovery_and_cache_reuse(setup):
    root, _, _, index = setup
    collection = resources(root, lambda c: c.update(batchSize=1))
    setup = root, collection, setup[2], index
    class Crash(BaseException):
        pass
    class CrashSecond(Provider):
        def embed(self, **request):
            if self.calls:
                raise Crash()
            return super().embed(**request)
    provider = CrashSecond()
    with pytest.raises(Crash):
        build(setup, provider)
    interrupted = next(r for r in index.inspect() if r["kind"] == "SemanticIndexBuild")
    assert interrupted["status"] == "RUNNING"
    recovered = build(setup)
    assert recovered["outcome"] == "INTERRUPTED"
    assert any(r["kind"] == "EmbeddingInvocation" and r["outcome"] == "INTERRUPTED" for r in index.inspect())
    retry = Provider()
    result = build(setup, retry, retry_of=recovered["id"])
    assert result["status"] == "SUCCEEDED"
    assert len(retry.calls) == 1
    assert index.inspect(recovered["id"]) == recovered


def test_query_limits_ties_validation_and_invalidation(setup):
    result = build(setup)
    index = setup[3]
    q = query(result, vector=(0., 0., 1.))
    hits = index.query(q)
    assert [c["path"] for c in hits["candidates"]] == ["docs/design.md", "src/session.py"]
    assert index.query(q) == hits
    assert not index.query(replace(q, max_bytes=2))["candidates"]
    assert not index.query(replace(q, score_threshold=0.1))["candidates"]
    with pytest.raises(EmbeddingError, match="INVALID_QUERY"):
        index.query(replace(q, snapshot=None))
    with pytest.raises(EmbeddingError, match="INDEX_MISMATCH"):
        index.query(replace(q, embedding_digest="incompatible"))
    with pytest.raises(EmbeddingError):
        index.query(replace(q, vector=(float("nan"), 0., 1.)))
    index.invalidate(result["generationId"])
    with pytest.raises(EmbeddingError, match="GENERATION_UNAVAILABLE"):
        index.query(q)
    assert index.inspect(hits["id"]) == hits


def test_python_markdown_structure_and_bounded_fallback():
    raw = b"# module\n\ndef first():\n    pass\n\nclass Second:\n    pass\n"
    chunks = _chunks("a.py", raw, raw.decode(), 100)
    assert [(c.start_line, c.end_line) for c in chunks] == [(1, 2), (3, 4), (5, 5), (6, 7)]
    assert [c.content_digest for c in chunks] == [c.content_digest for c in _chunks("b.py", raw, raw.decode(), 100)]
    md = b"# One\nbody\n```\n# not heading\n```\n# Two\nlast\n"
    assert [(c.start_line, c.end_line) for c in _chunks("a.md", md, md.decode(), 100)] == [(1, 5), (6, 7)]
    fallback = b"one\ntwo\nthree\n"
    assert all(len(c.text.encode()) <= 8 for c in _chunks("a.txt", fallback, fallback.decode(), 8))


def test_openai_adapter_transport_is_bounded_and_credential_free():
    class Transport:
        def request(self, **kwargs):
            self.requested = kwargs
            return ProviderHttpResponse(200, {}, json.dumps({"data": [{"index": 0, "embedding": [1., 0., 0.]}], "usage": {"prompt_tokens": 1}}).encode())
    transport = Transport()
    provider = OpenAIEmbeddingProvider("private-key", transport)
    model = json.loads((FIXTURES / "model.json").read_text())
    response = provider.embed(model=model, inputs=("bounded text",), dimensions=3, timeout_ms=500)
    assert response.input_tokens == 1
    assert transport.requested["timeout_ms"] == 500
    assert "private-key" not in repr(provider)
    assert json.loads(transport.requested["body"])["model"] == model["spec"]["model"]


def test_batches_stop_at_invocation_limit_and_retry_reuses_success(setup):
    root, _, snapshot, index = setup
    collection = resources(root, lambda c: (c.update(batchSize=1), c["budgets"].update(maxInvocations=1)))
    provider = Provider()
    failed = build((root, collection, snapshot, index), provider)
    assert failed["outcome"] == "BUDGET_EXHAUSTED"
    assert len(provider.calls) == 1
    invocations = [r for r in index.inspect() if r["kind"] == "EmbeddingInvocation"]
    assert len(invocations) == 2
    assert any(not r["providerDispatched"] and r["outcome"] == "BUDGET_EXHAUSTED" for r in invocations)
    successor = build((root, collection, snapshot, index), provider, retry_of=failed["id"])
    assert successor["status"] == "SUCCEEDED"
    assert len(provider.calls) == 2


def test_deadline_and_shared_admission_are_enforced(setup):
    class Clock:
        value = 1.
        def now(self):
            return self.value
        def sleep(self, seconds):
            self.value += seconds
    clock = Clock()
    root, _, snapshot, index = setup
    collection = resources(root, lambda c: c["budgets"].update(maxDurationMs=1))
    index.clock, index.sleep = clock.now, clock.sleep
    coordinator = ProcessLocalModelAdmissionCoordinator(requests_per_minute=100000, tokens_per_minute=100000000)
    coordinator.observe_throttle(now=clock.now(), eligible_at=clock.now() + 1)
    provider = Provider()
    result = index.build(root=root, repository="github:acme/widgets", snapshot=snapshot,
        resources=collection, knowledge_ref=KNOWLEDGE, provider=provider, coordinator=coordinator)
    assert result["outcome"] == "ADMISSION_BLOCKED"
    assert not provider.calls
    class Slow(Provider):
        def embed(self, **request):
            clock.value += 1
            return super().embed(**request)
    successor = build((root, collection, snapshot, index), Slow(), retry_of=result["id"])
    assert successor["outcome"] == "TIMEOUT"


def _crash_worker(root, path):
    import os
    collection = ResourceLoader(root).load()
    snapshot = MvpRepositoryScanner().scan(root, revision="HEAD")
    class Exit(Provider):
        def embed(self, **request):
            os._exit(17)
    build((root, collection, snapshot, LocalSemanticIndex(path)), Exit())


def test_os_crash_releases_builder_fence(setup):
    import multiprocessing
    root, _, _, index = setup
    process = multiprocessing.get_context("spawn").Process(target=_crash_worker, args=(root, index.path))
    process.start()
    try:
        process.join(20)
        assert process.exitcode == 17
    finally:
        if process.is_alive():
            process.terminate()
            process.join(5)
    recovered = build(setup)
    assert recovered["outcome"] == "INTERRUPTED"
    successor = build(setup, retry_of=recovered["id"])
    assert successor["status"] == "SUCCEEDED"


def test_embedding_configuration_change_invalidates_cache(setup):
    provider = Provider()
    first = build(setup, provider)
    root, _, snapshot, index = setup
    collection = resources(root, lambda c: c.update(normalization="none", metric="dot"))
    second = build((root, collection, snapshot, index), provider)
    assert second["status"] == "SUCCEEDED"
    assert second["embeddingDigest"] != first["embeddingDigest"]
    assert len(provider.calls) == 2
    assert index.query(query(second))["metric"] == "dot"


def test_semantic_build_operator_command(setup, monkeypatch, capsys):
    root, _, _, index = setup
    monkeypatch.setenv("OPENAI_API_KEY", "operator-private-key")
    def embed(self, **kwargs):
        return Provider().embed(**kwargs)
    monkeypatch.setattr(OpenAIEmbeddingProvider, "embed", embed)
    revision = git(root, "rev-parse", "HEAD")
    assert main(["semantic", "--index-file", str(index.path), "build", "--root", str(root),
                 "--revision", revision, "--knowledge", "semantic-repository:1.0.0"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "SUCCEEDED"
    assert "operator-private-key" not in json.dumps(index.inspect())


@pytest.mark.parametrize("status,code", [(401, "ACCESS_DENIED"), (429, "THROTTLED"), (500, "PROVIDER_FAILURE")])
def test_openai_failures_have_safe_classifications(status, code):
    class Transport:
        def request(self, **kwargs):
            return ProviderHttpResponse(status, {}, b"unrestricted provider body")
    provider = OpenAIEmbeddingProvider("private", Transport())
    with pytest.raises(EmbeddingError, match=code):
        provider.embed(model=json.loads((FIXTURES / "model.json").read_text()),
                       inputs=("text",), dimensions=3, timeout_ms=500)


def test_posix_fence_branch_on_windows(setup, monkeypatch):
    import sys
    from types import SimpleNamespace
    import aep.semantic_index as module
    events = []
    fake = SimpleNamespace(LOCK_EX=2, LOCK_NB=4, LOCK_UN=8,
                           flock=lambda descriptor, mode: events.append(mode))
    monkeypatch.setitem(sys.modules, "fcntl", fake)
    monkeypatch.setattr(module, "os", SimpleNamespace(name="posix"))
    with module._builder_lock(setup[3].path.with_suffix(".branch.lock")) as owned:
        assert owned
    assert events == [6, 8]


def test_runtime_fixtures_and_packaged_schema_copies():
    for fixture in (FIXTURES / "runtime").glob("*.json"):
        record = json.loads(fixture.read_text())
        relative = "runtime/v1/" + record["kind"].lower() + ".schema.json"
        source = ROOT / "schemas" / relative
        packaged = ROOT / "src/aep/schemas" / relative
        assert source.read_bytes() == packaged.read_bytes()
        validator = Draft202012Validator(json.loads(source.read_text()))
        validator.validate(record)
        invalid = {**record, "sourceText": "must not be persisted"}
        assert not validator.is_valid(invalid)
    relative = "resources/v1/semantic-index.schema.json"
    assert (ROOT / "schemas" / relative).read_bytes() == (ROOT / "src/aep/schemas" / relative).read_bytes()


def test_bounded_results_and_concurrent_queries_reuse_evidence(setup):
    result = build(setup)
    index = setup[3]
    q = query(result)
    with ThreadPoolExecutor() as pool:
        results = list(pool.map(index.query, [q] * 8))
    assert all(r == results[0] for r in results)
    candidates = results[0]["candidates"]
    budget = len(json.dumps(candidates[:1], sort_keys=True, separators=(",", ":")).encode())
    bounded = index.query(replace(q, max_bytes=budget))["candidates"]
    assert bounded == candidates[:1]
    assert len(json.dumps(bounded, sort_keys=True, separators=(",", ":")).encode()) <= budget
    with pytest.raises(EmbeddingError, match="INVALID_QUERY"):
        index.query(replace(q, max_bytes=1))


def test_secret_in_json_and_unrecognized_provider_error_are_not_retained(setup):
    root, collection, _, index = setup
    write(root, "src/settings.json", json.dumps({"api_key": "unrestricted-private-value"}))
    commit(root)
    snapshot = MvpRepositoryScanner().scan(root, revision="HEAD")
    provider = Provider(EmbeddingError("unrestricted-provider-secret"))
    result = build((root, collection, snapshot, index), provider)
    assert result["outcome"] == "PROVIDER_FAILURE"
    assert any(e == {"path": "src/settings.json", "reason": "SECRET_CONTENT"} for e in result["exclusions"])
    assert "unrestricted-private-value" not in json.dumps(provider.calls)
    assert "unrestricted-provider-secret" not in json.dumps(index.inspect())


def test_unknown_or_unapproved_policy_blocks(setup):
    root, _, snapshot, index = setup
    policy = {"apiVersion": "aep.dev/v1alpha1", "kind": "Policy", "metadata": {"name": "approval", "version": "1.0.0"},
        "spec": {"type": "pre-execution-capability", "rules": [
            {"effect": "require-approval", "capabilities": ["repository-content-egress"]}]}}
    collection = resources(root, lambda c: c.update(policyRefs=[{"kind": "Policy", "name": "approval", "version": "1.0.0"}]), policies=[policy])
    provider = Provider()
    result = build((root, collection, snapshot, index), provider)
    assert result["outcome"] == "EGRESS_DENIED"
    assert result["authorization"]["outcome"] == "DENY"
    assert not provider.calls


def test_concurrent_explicit_retries_choose_one_successor(setup):
    failed = build(setup, Provider(EmbeddingError("PROVIDER_FAILURE")))
    entered, release = Event(), Event()
    class Blocking(Provider):
        def embed(self, **request):
            entered.set()
            assert release.wait(10)
            return super().embed(**request)
    provider = Blocking()
    with ThreadPoolExecutor() as pool:
        future = pool.submit(build, setup, provider, failed["id"])
        try:
            assert entered.wait(10)
            duplicate = build(setup, provider, retry_of=failed["id"])
            assert duplicate["predecessorId"] == failed["id"]
            assert duplicate["status"] == "RUNNING"
        finally:
            release.set()
        complete = future.result()
    assert complete["id"] == duplicate["id"]
    assert complete["status"] == "SUCCEEDED"
    assert len(provider.calls) == 1


@pytest.mark.parametrize("damage", ["membership", "embeddings"])
def test_missing_membership_or_vector_never_returns_partial_candidates(setup, damage):
    result = build(setup)
    index = setup[3]
    original = index.query(query(result))
    with index._db() as db:
        if damage == "membership":
            db.execute("DELETE FROM membership WHERE rowid=(SELECT min(rowid) FROM membership)")
        else:
            db.execute("DELETE FROM embeddings WHERE rowid=(SELECT min(rowid) FROM embeddings)")
    with pytest.raises(EmbeddingError, match="INDEX_INCOMPLETE"):
        index.query(query(result))
    assert index.inspect(original["id"]) == original


def test_publication_failure_rolls_back_generation_and_membership(setup, monkeypatch):
    index = setup[3]
    original = index._save
    def fail_publication(db, record):
        if record["kind"] == "SemanticIndexBuild" and record["status"] == "SUCCEEDED":
            raise RuntimeError("simulated publication failure")
        return original(db, record)
    monkeypatch.setattr(index, "_save", fail_publication)
    failed = build(setup)
    assert failed["outcome"] == "INDEX_FAILURE"
    assert "generationId" not in failed
    with index._db() as db:
        assert db.execute("SELECT count(*) FROM generations").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM membership").fetchone()[0] == 0
    monkeypatch.setattr(index, "_save", original)
    provider = Provider()
    successor = build(setup, provider, retry_of=failed["id"])
    assert successor["status"] == "SUCCEEDED"
    assert not provider.calls


def test_semantic_references_follow_repository_version_syntax():
    schema = json.loads((ROOT / "schemas/resources/v1/semantic-index.schema.json").read_text())
    config = json.loads((FIXTURES / "knowledgebase.json").read_text())["spec"]["indexing"]["semantic"]
    validator = Draft202012Validator(schema)
    for version in ("v1.0.0", "1.0.0+embedding", "1.0.0-preview.1"):
        config["modelRef"]["version"] = version
        assert validator.is_valid(config)
    for version in ("latest", "01.0.0", "vlatest"):
        config["modelRef"]["version"] = version
        assert not validator.is_valid(config)


def _streamed_provider_response(monkeypatch, payload):
    import aep.model_provider_runtime as runtime
    responses = []
    class Response(io.BytesIO):
        status = 200
        headers = {}
        bytes_read = 0
        def read(self, size=-1):
            part = super().read(size)
            self.bytes_read += len(part)
            return part
        read1 = read
    class Opener:
        def open(self, *args, **kwargs):
            response = Response(payload)
            responses.append(response)
            return response
    monkeypatch.setattr(runtime, "build_opener", lambda *args: Opener())
    return responses


def test_embedding_transport_accepts_large_configured_batch_without_raising_shared_default(monkeypatch):
    count, dimensions = 256, 1536
    payload = json.dumps({"data": [{"index": i, "embedding": [0.12345678901234567] * dimensions}
                                   for i in range(count)], "usage": {"prompt_tokens": count}}).encode()
    assert len(payload) > 5 * 1024 * 1024
    responses = _streamed_provider_response(monkeypatch, payload)
    model = json.loads((FIXTURES / "model.json").read_text())
    result = OpenAIEmbeddingProvider("private").embed(model=model, inputs=("bounded",) * count,
        dimensions=dimensions, timeout_ms=5000)
    assert len(result.vectors) == count
    assert all(index == i and len(vector) == dimensions for i, (index, vector) in enumerate(result.vectors))
    assert responses[0].bytes_read == len(payload)
    assert responses[0].closed
    with pytest.raises(ConnectionError, match="provider transport failed"):
        UrllibProviderTransport().request(url="https://api.openai.com/v1/responses", headers={},
                                         body=b"{}", timeout_ms=5000)
    assert responses[1].bytes_read == 2 * 1024 * 1024 + 1
    assert responses[1].closed


def test_embedding_transport_still_bounds_unexpected_response_bytes(monkeypatch):
    responses = _streamed_provider_response(monkeypatch, b" " * (4 * 1024 * 1024))
    model = json.loads((FIXTURES / "model.json").read_text())
    with pytest.raises(EmbeddingError, match="PROVIDER_FAILURE"):
        OpenAIEmbeddingProvider("private").embed(model=model, inputs=("bounded",), dimensions=3, timeout_ms=5000)
    assert responses[0].bytes_read < 128 * 1024
    assert responses[0].closed


@pytest.mark.parametrize("prefix", ["src/", "./src/", "././src//", " ./src/ ", ".\\src\\"])
def test_source_prefixes_normalize_like_existing_knowledge_queries(setup, prefix):
    root, _, snapshot, index = setup
    collection = resources(root)
    knowledge = collection.get(KNOWLEDGE)
    knowledge.data["spec"]["sources"] = [{"type": "repository", "path": prefix}]
    write(root, ".ai/knowledge/semantic.yaml", json.dumps(knowledge.data))
    collection = ResourceLoader(root).load()
    provider = Provider()
    result = build((root, collection, snapshot, index), provider)
    assert result["status"] == "SUCCEEDED", result
    assert [c["path"] for c in index.query(query(result))["candidates"]] == ["src/session.py"]
    assert provider.calls


@pytest.mark.parametrize("prefix", [".", "./", "././"])
def test_explicit_repository_root_source_scopes_are_preserved(setup, prefix):
    root, collection, snapshot, index = setup
    collection.get(KNOWLEDGE).data["spec"]["sources"] = [{"type": "repository", "path": prefix}]
    result = build((root, collection, snapshot, index))
    assert result["status"] == "SUCCEEDED", result
    assert {"src/session.py", "docs/design.md"} <= {c["path"] for c in index.query(query(result))["candidates"]}


@pytest.mark.parametrize("prefix", ["../src", "src/../docs", "/src", "C:\\src", "   "])
def test_source_path_normalization_keeps_unsafe_scopes_closed(setup, prefix):
    root, collection, snapshot, index = setup
    collection.get(KNOWLEDGE).data["spec"]["sources"] = [{"type": "repository", "path": prefix}]
    provider = Provider()
    with pytest.raises(EmbeddingError, match="INVALID_CONFIGURATION"):
        build((root, collection, snapshot, index), provider)
    assert not provider.calls


@pytest.mark.parametrize("path", ["large.txt", "large.py"])
def test_chunk_hashing_reads_whole_file_once_and_total_bytes_linearly(monkeypatch, path):
    import aep.semantic_sources as sources
    raw = (b"# " + b"x" * 61 + b"\n") * 1024
    original = sources.content_digest
    hashed_sizes = []
    def tracked_digest(value):
        hashed_sizes.append(len(value))
        return original(value)
    monkeypatch.setattr(sources, "content_digest", tracked_digest)
    chunks = sources._chunks(path, raw, raw.decode(), 128)
    assert len(chunks) > 100
    assert hashed_sizes.count(len(raw)) == 1
    assert sum(hashed_sizes) == 2 * len(raw)
    expected_digest = original(raw)
    assert all(chunk.file_digest == expected_digest for chunk in chunks)
