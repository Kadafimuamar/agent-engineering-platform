"""Bounded static relationship extraction, provider and Context Builder acceptance."""

from dataclasses import asdict, replace
from hashlib import sha256
import json
from pathlib import Path
import subprocess

import pytest
from jsonschema import Draft202012Validator

from aep.context_builder import ContextBuilder, ContextInputValidationError, RequiredContextError, ContextBudgetExceededError
from aep.context_identity import context_identity
from aep.dogfood_runtime import _pinned_workspace_reader
from aep.python_definitions import extract, DefinitionQuery
from aep.relationship_context import prepare_relationship_context
from aep.repository_knowledge import CandidateFileQuery, MvpRepositoryScanner, InMemoryRepositoryKnowledgeProvider, scanner_for_tasks
from aep.repository_relationships import (
    LIMITS, PRODUCER, RelationshipBuildConfig, RelationshipIndex, RelationshipQuery,
    Seed, build_relationships, make_query, validate_config,
)
from test_repository_knowledge import _commit, _git, _initialize_repository, _write
from test_context_builder import CREATED_AT, artifact_store, event, task, task_execution, workflow_execution


FIXTURES = Path(__file__).parents[1] / "fixtures/repository-relationships"
CONFIG = json.loads((FIXTURES / "config.json").read_text())


def graph(files, config=None):
    definitions = tuple(d for p, raw in sorted(files.items()) if p.endswith((".py", ".pyi")) and raw is not None
                        for d in extract(p, raw)[0])
    return build_relationships(tuple(sorted(files)), definitions, sorted(files.items()), config or RelationshipBuildConfig()), definitions


def query(index, **config):
    c = CONFIG | {"seedMode": "EXPLICIT", "seeds": [{"mode": "PATH", "value": "service.py"}]} | config
    return index.query(make_query(c, None, index.revision, index.snapshot))


@pytest.fixture
def indexed(tmp_path):
    _initialize_repository(tmp_path)
    for path in sorted((FIXTURES / "repository").rglob("*")):
        if path.is_file():
            _write(tmp_path, path.relative_to(FIXTURES / "repository").as_posix(), path.read_text())
    _write(tmp_path, "unrelated.py", "def irrelevant():\n    return '" + "padding" * 5000 + "'\n")
    revision = _commit(tmp_path)
    snapshot = MvpRepositoryScanner(relationship_config=RelationshipBuildConfig()).scan(tmp_path, revision=revision)
    return tmp_path, snapshot, InMemoryRepositoryKnowledgeProvider(snapshot)


def context(indexed, config=None, *, optional=False, budget=100000, extra=None, title="Service.handle"):
    root, snapshot, provider = indexed
    resource = task("analyze-issue", ["task"] + ([] if optional else ["repository-relationships"]))
    if optional:
        resource["spec"]["optionalContext"] = ["repository-relationships"]
    resource["spec"]["relationshipRetrieval"] = CONFIG | (config or {})
    resource["spec"]["inputContextTokenBudget"] = budget
    if extra:
        extra(resource)
    execution = task_execution(resource)
    execution["provenance"]["repositoryRevision"] = snapshot.repository_revision
    workflow = workflow_execution()
    workflow["repositoryRevision"] = snapshot.repository_revision
    workflow["knowledgeGraphVersion"] = snapshot.snapshot_version
    ev = event()
    ev["issue"].update(title=title, body="")
    return ContextBuilder(repository_knowledge=provider, artifact_store=artifact_store(),
        repository_file_reader=_pinned_workspace_reader(root, snapshot.repository_revision)).build(
            task=resource, task_execution=execution, workflow_execution=workflow, event=ev, created_at=CREATED_AT)


def source_elements(package):
    return [e for e in package["elements"] if "text" in e["content"]]


def report(package):
    return package["selection"]["relationshipRetrieval"]


def test_static_aliases_relative_imports_references_and_no_execution():
    files = {"pkg/__init__.py": b"", "pkg/helper.py": b"def normalize(v): return v\n",
        "pkg/service.py": b"from .helper import normalize as clean\ndef run(v): return clean(v)\nraise RuntimeError('must not execute')\n",
        "dotted.py": b"import pkg.helper\nimport pkg.helper as h\ndef run(v):\n    return pkg.helper.normalize(h.normalize(v))\n"}
    g, definitions = graph(files)
    targets = {n.key: n for n in g.nodes}
    refs = [e for e in g.edges if e.kind == "REFERENCES" and e.status == "RESOLVED"]
    assert len([e for e in refs if targets[e.target].qualified_name == "normalize"]) == 3
    assert all(e.confidence == "DETERMINISTIC" for e in refs)
    assert any(e.locator == "pkg.helper.normalize" and e.kind == "IMPORTS" for e in g.edges)
    assert all(e.line >= 1 and e.end_line >= e.line for e in g.edges)
    index = RelationshipIndex(g, "rev", "snapshot", definitions)
    response = query(index, seeds=[{"mode": "QUALIFIED_NAME", "value": "run", "path": "pkg/service.py"}],
                     direction="OUTGOING", maxHops=1)
    assert any(n.node.qualified_name == "normalize" for n in response.nodes)
    assert all(e.producer == PRODUCER and e.repository_revision == "rev" and e.snapshot_version == "snapshot" for e in response.edges)


@pytest.mark.parametrize("binding", ["clean = unknown", "def run(clean): return clean(1)",
    "def run():\n    clean(1)\n    clean = unknown", "if enabled:\n    from helper import normalize as clean"])
def test_shadowing_and_conditional_imports_are_not_resolved(binding):
    source = "from helper import normalize as clean\n" + binding + "\nclean(1)\n"
    g, _ = graph({"service.py": source.encode(), "helper.py": b"def normalize(v): return v\n"})
    affected = [e for e in g.edges if e.kind == "REFERENCES" and e.locator == "clean"]
    assert affected
    assert any(e.status == "UNRESOLVED" and "BINDING" in e.reason for e in affected)


def test_ambiguous_external_dynamic_wildcard_reexport_and_instance_targets():
    g, _ = graph({"helper.py": b"def normalize(v): return v\n", "helper.pyi": b"def normalize(v): ...\n",
        "exports.py": b"from helper import normalize\n",
        "service.py": b"import external\nfrom helper import normalize\nfrom exports import normalize as forwarded\nfrom helper import *\nimport importlib\nimportlib.import_module(name)\n__import__(name)\nclass S:\n    def run(self): return self.method()\n"})
    assert any(e.status == "AMBIGUOUS" and len(e.candidates) == 2 for e in g.edges)
    assert any(e.status == "EXTERNAL" for e in g.edges)
    assert len([e for e in g.edges if e.reason == "DYNAMIC_IMPORT"]) == 2
    assert any(e.reason == "WILDCARD_IMPORT" for e in g.edges)
    assert not any(e.target and e.locator in {"exports.normalize", "self.method"} for e in g.edges)


def test_conventional_test_and_document_associations_are_advisory():
    files = {"service.py": b"def run(): pass\n", "tests/test_service.py": b"pass\n",
        "other/test_service.py": b"pass\n", "docs/guide.md": b"[yes](../service.py#run)\n[escape](../../service.py)\n[web](https://x/service.py)\n![image](../service.py)\n```md\n[code](../service.py)\n```\n"}
    g, _ = graph(files)
    tests = [e for e in g.edges if e.kind == "TEST_HINT"]
    docs = [e for e in g.edges if e.kind == "DOCUMENT_HINT"]
    assert len(tests) == 1 and tests[0].locator == "tests/test_service.py"
    assert len(docs) == 1 and docs[0].line == 1
    assert all(e.confidence == "INFERRED" and e.status == "RESOLVED" for e in [*tests, *docs])


def test_cycles_directions_limits_and_terminal_hints():
    files = {"service.py": b"from helper import other\ndef run(): return other()\n",
        "helper.py": b"from service import run\ndef other(): return run()\n",
        "tests/test_service.py": b"from unrelated import far\ndef test_run(): far()\n",
        "unrelated.py": b"def far(): pass\n"}
    g, ds = graph(files)
    index = RelationshipIndex(g, "rev", "snap", ds)
    c = {"seeds": [{"mode": "NAME", "value": "run"}], "maxHops": 3}
    both = query(index, **c)
    assert len({n.id for n in both.nodes}) == len(both.nodes)
    assert len(both.edges) <= CONFIG["maxEdges"]
    assert not any(n.node.path == "unrelated.py" for n in both.nodes)
    outgoing = query(index, **c, direction="OUTGOING")
    assert not any(n.node.path.startswith("tests/") for n in outgoing.nodes)
    assert any(n.node.path.startswith("tests/") for n in both.nodes)
    limited = query(index, **c, maxNodes=1)
    assert len(limited.nodes) == 1 and any(reason == "NODE_LIMIT" for _, reason in limited.outcomes)
    edges = query(index, **c, maxEdges=1)
    assert len(edges.edges) == 1 and any(reason == "EDGE_LIMIT" for _, reason in edges.outcomes)
    hops = query(index, seeds=c["seeds"], maxHops=0)
    assert len(hops.nodes) == 1 and any(reason == "HOP_LIMIT" for _, reason in hops.outcomes)
    results = query(index, **c, maxResults=1)
    assert len(results.nodes) == 1 and any(reason == "RESULT_LIMIT" for _, reason in results.outcomes)


@pytest.mark.parametrize("field,ceiling", LIMITS.items())
@pytest.mark.parametrize("bad", [True, -1, None, "1", 1.5])
def test_query_configuration_bounds(field, ceiling, bad):
    with pytest.raises((ValueError, TypeError)):
        validate_config(CONFIG | {field: bad})
    with pytest.raises(ValueError):
        validate_config(CONFIG | {field: ceiling + 1})
    validate_config(CONFIG | {field: ceiling})


@pytest.mark.parametrize("change", [{"sourceRoots": ["../escape"]}, {"sourceRoots": ["C:/repo"]},
    {"sourceRoots": [".", "."]}, {"sourceRoots": "src"}, {"edgeKinds": ["CALLS"]}, {"version": "2"},
    {"unexpected": True}, {"direction": "ANY"}, {"fallback": "SILENT"}, {"seeds": []}])
def test_strict_config(change):
    with pytest.raises((ValueError, TypeError)):
        validate_config(CONFIG | change)


def test_task_schema_requires_config_and_rejects_unsafe_inputs():
    from aep.context_builder import _resource_validator
    resource = task("relationships", ["repository-relationships"])
    validator = _resource_validator("Task")
    assert list(validator.iter_errors(resource))
    resource["spec"]["relationshipRetrieval"] = CONFIG
    assert not list(validator.iter_errors(resource))
    for change in ({"maxNodes": True}, {"sourceRoots": ["../escape"]}, {"extra": 1}, {"maxHops": 4}):
        resource["spec"]["relationshipRetrieval"] = CONFIG | change
        assert list(validator.iter_errors(resource))


def test_snapshot_capability_revision_producer_dirty_tree_and_exclusions(indexed):
    root, snapshot, provider = indexed
    legacy = MvpRepositoryScanner().scan(root, revision=snapshot.repository_revision)
    assert legacy.relationships is None
    assert legacy.snapshot_version != snapshot.snapshot_version
    request = make_query(CONFIG, {"issue": {"title": "Service.handle"}}, legacy.repository_revision, legacy.snapshot_version)
    assert InMemoryRepositoryKnowledgeProvider(legacy).query_relationships(request).capability == "UNSUPPORTED"
    _write(root, "helper.py", "raise RuntimeError('dirty')\n")
    same = MvpRepositoryScanner(relationship_config=RelationshipBuildConfig()).scan(root, revision=snapshot.repository_revision)
    assert same.relationships == snapshot.relationships and same.snapshot_version == snapshot.snapshot_version
    _write(root, "vendor/ignored.py", "def ignored(): pass\n")
    _write(root, "generated/ignored.py", "def ignored(): pass\n")
    newer = MvpRepositoryScanner(relationship_config=RelationshipBuildConfig()).scan(root, revision=_commit(root))
    assert newer.snapshot_version != snapshot.snapshot_version
    assert not any("ignored.py" in n.path for n in newer.relationships.nodes)
    configured = MvpRepositoryScanner(relationship_config=RelationshipBuildConfig(source_roots=(".",))).scan(root, revision=snapshot.repository_revision)
    assert configured.snapshot_version != snapshot.snapshot_version
    with pytest.raises(ValueError, match="mismatch"):
        provider.query_relationships(replace(request, snapshot_version="stale"))


def test_build_diagnostics_bounds_and_canonical_definition_order():
    files = {"service.py": b"def run(): pass\nrun()\nrun()\n", "bad.py": b"def broken(:\n",
             "encoded.py": b"# coding: utf-8\n\xff", "large.py": None, "notes.md": b"x" * 20,
             "other.js": b"export function run() {}"}
    g, ds = graph(files, RelationshipBuildConfig(max_file_edges=1, max_document_bytes=10))
    assert dict(g.diagnostics)["bad.py"] == "PARSE_FAILURE"
    assert dict(g.diagnostics)["encoded.py"] == "DECODE_FAILURE"
    assert dict(g.diagnostics)["large.py"] == "SOURCE_SIZE_LIMIT"
    assert dict(g.diagnostics)["notes.md"] == "DOCUMENT_SIZE_LIMIT"
    assert "service.py" in g.incomplete_paths
    other = next(n for n in g.nodes if n.path == "other.js")
    assert other.analysis == "UNSUPPORTED"
    rebuilt = build_relationships(tuple(reversed(sorted(files))), tuple(reversed(ds)), sorted(files.items()), g.config)
    assert rebuilt.canonical() == g.canonical()


def test_context_complete_sources_and_comparison(indexed):
    package = context(indexed)
    r = report(package)
    source = source_elements(package)
    paths = {e["content"]["source"]["path"] for e in source}
    assert {"service.py", "helper.py", "tests/test_service.py", "docs/service.md"} <= paths
    assert "unrelated.py" not in paths
    assert all(e["content"]["complete"] for e in source)
    assert r["fallback"] == "NONE" and r["capability"] == "repository-relationships/1"
    assert package == context(indexed)
    assert context_identity(package) == context_identity(context(indexed))
    expected = json.loads((FIXTURES / "expected.json").read_text())
    assert any(o["path"] == "tests/test_service.py" and o["depth"] <= expected["testHops"] for o in r["outcomes"])
    _, _, provider = indexed
    baseline = provider.lookup_definitions(DefinitionQuery(("Service.handle",), "QUALIFIED_NAME"))
    assert len(baseline.results) == 1
    baseline_paths = {e.provenance.source.path for e in baseline.results}
    assert "helper.py" not in baseline_paths and "helper.py" in paths
    assert r["sourceBytes"] == sum(len(e["content"]["text"].encode()) for e in source)
    assert r["categoryTokens"] <= CONFIG["maxTokens"]
    assert all("grant" not in e["content"] and "editable" not in e["content"] for e in source)


def test_context_omissions_fallback_and_source_budgets(indexed):
    tiny = context(indexed, {"maxUnitBytes": 1}, optional=True)
    assert not source_elements(tiny)
    assert any(o["reason"] == "UNIT_BYTE_LIMIT" for o in report(tiny)["outcomes"])
    total = context(indexed, {"maxTotalBytes": 1}, optional=True)
    assert any(o["reason"] == "TOTAL_BYTE_LIMIT" for o in report(total)["outcomes"])
    with pytest.raises(RequiredContextError):
        context(indexed, {"maxTokens": 1})
    token = context(indexed, {"maxTokens": 1}, optional=True)
    assert any(o["reason"] == "TOKEN_BUDGET" for o in report(token)["outcomes"])
    fallback = context(indexed, title="service")
    assert report(fallback)["fallback"] == "EXACT_LEXICAL"
    root, snapshot, _ = indexed
    legacy = MvpRepositoryScanner().scan(root, revision=snapshot.repository_revision)
    legacy_indexed = root, legacy, InMemoryRepositoryKnowledgeProvider(legacy)
    fallback = context(legacy_indexed)
    assert report(fallback)["capability"] == "UNSUPPORTED" and source_elements(fallback)
    with pytest.raises(RequiredContextError):
        context(legacy_indexed, {"fallback": "NONE"})
    optional = context(legacy_indexed, {"fallback": "NONE"}, optional=True)
    assert not source_elements(optional)


def test_binding_failures_include_empty_response_and_digest(indexed):
    root, snapshot, provider = indexed
    original = provider.query_relationships
    for mutation in (lambda r: replace(r, snapshot_version="stale", nodes=(), edges=()),
                     lambda r: replace(r, nodes=(replace(r.nodes[0], repository_revision="stale"),)),
                     lambda r: replace(r, edges=(replace(r.edges[0], repository_revision="stale"),))):
        provider.query_relationships = lambda q: mutation(original(q))
        with pytest.raises(ContextInputValidationError):
            context(indexed)
    provider.query_relationships = lambda q: replace(original(q), nodes=tuple(
        replace(n, node=replace(n.node, source_digest="sha256:" + "0" * 64)) for n in original(q).nodes))
    with pytest.raises(ContextInputValidationError, match="metadata|binding"):
        context(indexed)


def test_cross_category_overlap_and_final_token_pruning(indexed):
    def definitions(resource):
        resource["spec"]["requiredContext"].append("python-definitions")
        resource["spec"]["definitionRetrieval"] = {"version": "1", "mode": "QUALIFIED_NAME",
            "identifiers": ["Service.handle"], "maxIdentifiers": 16, "maxResults": 20,
            "maxDefinitionBytes": 16384, "maxTotalBytes": 65536}
    combined = context(indexed, extra=definitions)
    sources = source_elements(combined)
    service = [e for e in sources if e["content"]["source"]["path"] == "service.py"]
    assert len(service) == 1
    assert set(service[0]["content"]["selectionReasons"]) == {"python-definitions", "repository-relationships"}
    assert combined["selection"]["definitionRetrieval"]["outcomes"][0]["reason"] == "COVERED"
    full = context(indexed, optional=True)
    summary_tokens = sum(e["tokenCount"] for e in full["elements"] if "relationshipRetrieval" in e["content"])
    reduced = context(indexed, optional=True, budget=full["tokenCount"] - summary_tokens - 100)
    assert any(o["reason"] == "TOKEN_BUDGET" for o in report(reduced)["outcomes"])
    with pytest.raises(ContextBudgetExceededError):
        context(indexed, budget=1)


def test_inspection_redacts_issue_and_expression_copies(indexed):
    from aep.inspection_cli import ExecutionInspector
    # Reuse the public safe_output method without constructing stores or a CLI command.
    inspector = object.__new__(ExecutionInspector)
    package = context(indexed)
    safe = inspector.safe_output(package)
    r = safe["selection"]["relationshipRetrieval"]
    assert r["seeds"] == "[REDACTED]"
    assert all(e["edge"]["locator"] == "[REDACTED]" for e in r["edges"])
    assert inspector.safe_output(package, unsafe=True)["selection"]["relationshipRetrieval"]["seeds"] != "[REDACTED]"


def test_isolated_versioned_planning_route_cannot_turn_neighbors_into_grounding_or_grants(tmp_path):
    from test_intent_planning import fixture, setup, step, payloads, git
    overrides = json.loads((FIXTURES / "route-overrides.json").read_text())
    data = fixture()
    for path in (FIXTURES / "repository").rglob("*"):
        if path.is_file():
            data["files"][path.relative_to(FIXTURES / "repository").as_posix()] = path.read_text()

    def mutate(resources):
        def refs(value):
            if isinstance(value, dict):
                if value.get("kind") == "Task":
                    value["version"] = overrides["taskVersion"]
                for child in value.values():
                    refs(child)
            elif isinstance(value, list):
                for child in value:
                    refs(child)
        for resource in resources:
            if resource["kind"] == "Task":
                resource["metadata"]["version"] = overrides["taskVersion"]
                resource["spec"]["optionalContext"] = ["repository-relationships"]
                resource["spec"]["relationshipRetrieval"] = overrides["relationshipRetrieval"]
            if resource["kind"] == "Workflow":
                resource["metadata"]["version"] = overrides["workflowVersion"]
                refs(resource["spec"])
    run = setup(tmp_path, data=data, mutate_resources=mutate, workflow_version=overrides["workflowVersion"])
    for _ in range(3):
        step(run)
    assert len(run.results) == 2 and all(r.succeeded for r in run.results)
    packages = [r for r in run.store.list_by_workflow_execution(run.workflow["id"]) if r["kind"] == "ContextPackage"]
    assert len(packages) == 2
    assert all({"helper.py", "tests/test_service.py", "docs/service.md"} <=
               {e["content"]["source"]["path"] for e in source_elements(p)} for p in packages)
    ground = payloads(run, "GROUNDED_CONTEXT")[0]
    assert {t["path"] for t in ground["targets"]} == {"README.md"}
    allowed_ids = {t["id"] for t in ground["targets"]}
    assert all(set(a["targetIds"]) <= allowed_ids for p in payloads(run, "OUTCOME_PLAN") for a in p["assertions"])
    assert not payloads(run, "SCOPE_GRANT") and not payloads(run, "REQUIREMENT_RESULTS")
    assert all(r["status"] == "UNKNOWN" for report in payloads(run, "EVALUATION_REPORT") for r in report["results"])
    assert git(run.root, "status", "--porcelain") == ""
    run.store.update_status(run.workflow["id"], status="SUCCEEDED", expected_status="RUNNING", updated_at=CREATED_AT)
    replay = setup(tmp_path, data=data, mutate_resources=mutate, workflow_version=overrides["workflowVersion"], replay_from=run)
    for _ in range(3):
        step(replay)
    assert len(replay.results) == 2 and all(r.succeeded for r in replay.results)


def test_scanner_configuration_is_resolved_from_exact_tasks():
    plain = task("legacy", ["task"])
    opted = task("new-version", ["repository-relationships"])
    opted["spec"]["relationshipRetrieval"] = CONFIG
    assert scanner_for_tasks([plain])._relationship_config is None
    assert scanner_for_tasks([plain, opted])._relationship_config == RelationshipBuildConfig()
    conflicting = task("different-roots", ["repository-relationships"])
    conflicting["spec"]["relationshipRetrieval"] = CONFIG | {"sourceRoots": ["."]}
    with pytest.raises(ValueError, match="sourceRoots"):
        scanner_for_tasks([opted, conflicting])


def test_forward_import_of_conditional_definition_and_wildcard_shadowing():
    g, _ = graph({"a.py": b"from z import maybe\ndef use(): return maybe()\n",
        "z.py": b"if flag:\n    def maybe(): pass\n",
        "service.py": b"from helper import normalize\nfrom external import *\ndef run(): return normalize(1)\n",
        "helper.py": b"def normalize(v): return v\n"})
    assert not any(e.status == "RESOLVED" and e.kind in {"IMPORTS", "REFERENCES"}
                   and e.locator in {"z.maybe", "maybe", "normalize"} for e in g.edges)


def test_association_path_and_dense_adjacency_work_bound(indexed):
    _, snapshot, provider = indexed
    response = provider.query_relationships(make_query(CONFIG | {"edgeKinds": ["CONTAINS", "REFERENCES", "TEST_HINT"]},
        {"issue": {"title": "Service.handle"}}, snapshot.repository_revision, snapshot.snapshot_version))
    assert any(n.node.path == "tests/test_service.py" and n.node.kind == "FILE" and n.depth == 3 for n in response.nodes)
    files = {"service.py": ("def run(): pass\n" + "run()\n" * 1000).encode()}
    g, ds = graph(files, RelationshipBuildConfig(max_file_edges=10))
    assert len(g.edges) == 10 and g.incomplete_paths == ("service.py",)
    index = RelationshipIndex(g, "r", "s", ds)
    result = query(index, maxEdges=2)
    assert result.examined_edges == 2 and len(result.edges) <= 2


def test_exact_unit_total_and_token_boundaries_and_oversized_outer(indexed):
    _, snapshot, _ = indexed
    definition = next(d for d in snapshot.definitions if d.qualified_name == "Service.handle")
    single = {"seedMode": "EXPLICIT", "seeds": [{"mode": "QUALIFIED_NAME", "value": "Service.handle"}], "maxHops": 0}
    exact = context(indexed, single | {"maxUnitBytes": definition.byte_count, "maxTotalBytes": definition.byte_count})
    assert len(source_elements(exact)) == 1 and report(exact)["sourceBytes"] == definition.byte_count
    for field in ("maxUnitBytes", "maxTotalBytes"):
        small = context(indexed, single | {field: definition.byte_count - 1}, optional=True)
        assert not source_elements(small)
    tokens = source_elements(exact)[0]["tokenCount"]
    exact_tokens = context(indexed, single | {"maxTokens": tokens})
    assert source_elements(exact_tokens) and report(exact_tokens)["categoryTokens"] == tokens
    assert not source_elements(context(indexed, single | {"maxTokens": tokens - 1}, optional=True))
    nested = context(indexed, single | {"seeds": [{"mode": "QUALIFIED_NAME", "value": "Service"},
        {"mode": "QUALIFIED_NAME", "value": "Service.handle"}], "maxUnitBytes": definition.byte_count})
    assert len(source_elements(nested)) == 1
    assert {o["reason"] for o in report(nested)["outcomes"]} == {"UNIT_BYTE_LIMIT", "MATERIALIZED"}


def test_covering_units_charge_union_and_oversized_neighbor_does_not_block_later_units(indexed):
    root, snapshot, _ = indexed
    raw = subprocess.run(["git", "-C", str(root), "show", snapshot.repository_revision + ":service.py"],
        check=True, capture_output=True).stdout
    config = {"seedMode": "EXPLICIT", "seeds": [{"mode": "QUALIFIED_NAME", "value": "Service.handle"}],
              "edgeKinds": ["CONTAINS"], "direction": "INCOMING", "maxHops": 2, "maxTotalBytes": len(raw)}
    package = context(indexed, config)
    assert len(source_elements(package)) == 1 and report(package)["sourceBytes"] == len(raw)
    assert all(o["reason"] in {"MATERIALIZED", "COVERED"} for o in report(package)["outcomes"])
    later = context(indexed, {"seedMode": "EXPLICIT", "seeds": [{"mode": "PATH", "value": "unrelated.py"},
        {"mode": "PATH", "value": "tests/test_service.py"}], "maxHops": 0, "maxUnitBytes": 1024})
    assert {o["reason"] for o in report(later)["outcomes"]} == {"MATERIALIZED", "UNIT_BYTE_LIMIT"}


def test_empty_bom_and_unsupported_file_materialization(tmp_path):
    _initialize_repository(tmp_path)
    (tmp_path / "empty.py").write_bytes(b"")
    (tmp_path / "bom.py").write_bytes(b"\xef\xbb\xbf")
    _write(tmp_path, "unsupported.js", "export const value = 1;\n")
    rev = _commit(tmp_path)
    snapshot = MvpRepositoryScanner(relationship_config=RelationshipBuildConfig()).scan(tmp_path, revision=rev)
    package = context((tmp_path, snapshot, InMemoryRepositoryKnowledgeProvider(snapshot)), {
        "seedMode": "EXPLICIT", "seeds": [{"mode": "PATH", "value": p} for p in ("empty.py", "bom.py", "unsupported.js")], "maxHops": 0})
    sources = {e["content"]["source"]["path"]: e["content"] for e in source_elements(package)}
    assert sources["empty.py"]["text"] == sources["bom.py"]["text"] == ""
    assert sources["unsupported.js"]["relationshipEvidence"]["analysis"] == "UNSUPPORTED"
    assert sources["unsupported.js"]["text"].startswith("export const")


def test_report_schema_and_invalid_transport_paths_are_rejected(indexed):
    from aep.context_builder import _context_package_validator, _json_copy
    package = _json_copy(context(indexed))
    validator = _context_package_validator()
    assert not list(validator.iter_errors(package))
    package["selection"]["relationshipRetrieval"]["edges"][0]["edge"]["invented"] = True
    assert list(validator.iter_errors(package))
    _, _, provider = indexed
    original = provider.query_relationships
    provider.query_relationships = lambda q: replace(original(q), nodes=tuple(
        replace(n, edge_path=()) if n.depth else n for n in original(q).nodes))
    with pytest.raises(ContextInputValidationError):
        context(indexed)


def test_generated_target_diagnostics_and_symlinks_are_not_indexed(tmp_path):
    _initialize_repository(tmp_path)
    _write(tmp_path, "service.py", "from generated.helpers import run\ndef use(): return run()\n")
    _write(tmp_path, "generated/helpers.py", "def run(): pass\n")
    rev = _commit(tmp_path)
    blob = _git(tmp_path, "rev-parse", rev + ":service.py")
    _git(tmp_path, "update-index", "--add", "--cacheinfo", f"120000,{blob},link.py")
    _git(tmp_path, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "Add index symlink")
    snapshot = MvpRepositoryScanner(relationship_config=RelationshipBuildConfig()).scan(tmp_path, revision=_git(tmp_path, "rev-parse", "HEAD"))
    assert not any(n.path == "link.py" or n.path.startswith("generated/") for n in snapshot.relationships.nodes)
    assert any(e.reason == "EXCLUDED_TARGET" and e.target is None for e in snapshot.relationships.edges)


def test_build_snapshot_candidate_and_diagnostic_ceilings():
    files = {"service.py": b"from helper import f\nf()\nf()\n", "helper.py": b"def f(): pass\n",
             "helper.pyi": b"def f(): ...\n", "scope.py": b"[f(x) for x in xs]\n[f(x) for x in xs]\n"}
    g, ds = graph(files, RelationshipBuildConfig(max_snapshot_edges=3, max_candidates=1, max_diagnostics=1))
    assert len(g.edges) == 3
    assert g.incomplete_paths
    assert len([d for d in g.diagnostics if d[0] == "scope.py"]) == 1
    full, _ = graph(files, RelationshipBuildConfig(max_candidates=1))
    ambiguous = [e for e in full.edges if e.status == "AMBIGUOUS"]
    assert ambiguous and all(len(e.candidates) == 1 and e.candidate_overflow for e in ambiguous)
    index = RelationshipIndex(full, "r", "s", ds)
    result = query(index, maxEdges=1)
    assert len(result.outcomes) <= 1 and len(result.diagnostics) <= 1


def test_lexical_and_definition_comparison_records_recall_omissions_bytes_and_tokens(indexed, record_property):
    root, snapshot, provider = indexed
    package = context(indexed)
    baseline = provider.search_candidate_files(CandidateFileQuery(terms=("service", "handle"), limit=CONFIG["maxResults"]))
    reader = _pinned_workspace_reader(root, snapshot.repository_revision)
    baseline_source = {r.provenance.source.path: reader(r.provenance.source.path, snapshot.repository_revision, CONFIG["maxUnitBytes"])
                       for r in baseline}
    graph_source = {e["content"]["source"]["path"]: e["content"]["text"] for e in source_elements(package)}
    relevant_paths = {"service.py", "helper.py", "tests/test_service.py", "docs/service.md"}
    metrics = {"baseline": {"relevantFound": len(relevant_paths & baseline_source.keys()),
        "omissions": sorted(relevant_paths - baseline_source.keys()),
        "sourceBytes": sum(len(s.encode()) for s in baseline_source.values())},
        "relationships": {"relevantFound": len(relevant_paths & graph_source.keys()),
        "omissions": sorted(relevant_paths - graph_source.keys()), "sourceBytes": report(package)["sourceBytes"],
        "serializedTokens": package["tokenCount"]}}
    for value in metrics.values():
        value["sourceTokenEstimate"] = (value["sourceBytes"] + 3) // 4
        assert value["sourceBytes"] <= CONFIG["maxTotalBytes"]
    assert metrics["relationships"]["relevantFound"] == 4
    assert "helper.py" in metrics["baseline"]["omissions"]
    assert metrics["relationships"]["relevantFound"] > metrics["baseline"]["relevantFound"]
    record_property("relationship_retrieval_comparison", json.dumps(metrics, sort_keys=True))


def test_optional_outer_unit_never_forces_required_inner_over_global_budget(indexed):
    root, _, _ = indexed
    source = "# unrelated padding\n" * 500 + (FIXTURES / "repository/service.py").read_text()
    _write(root, "service.py", source)
    snapshot = MvpRepositoryScanner(relationship_config=RelationshipBuildConfig()).scan(root, revision=_commit(root))
    bound = root, snapshot, InMemoryRepositoryKnowledgeProvider(snapshot)
    config = {"seedMode": "EXPLICIT", "seeds": [{"mode": "QUALIFIED_NAME", "value": "Service.handle"}],
              "direction": "INCOMING", "edgeKinds": ["CONTAINS"], "maxHops": 2}

    def required_definition(resource):
        resource["spec"]["requiredContext"].append("python-definitions")
        resource["spec"]["definitionRetrieval"] = {"version": "1", "mode": "QUALIFIED_NAME",
            "identifiers": ["Service.handle"], "maxIdentifiers": 16, "maxResults": 20,
            "maxDefinitionBytes": 16384, "maxTotalBytes": 65536}
    full = context(bound, config, optional=True, extra=required_definition)
    assert len(source_elements(full)) == 1
    assert "unrelated padding" in source_elements(full)[0]["content"]["text"]
    reduced = context(bound, config, optional=True, extra=required_definition,
                      budget=full["tokenCount"] - len(source.encode()) // 8)
    assert len(source_elements(reduced)) == 1
    assert "unrelated padding" not in source_elements(reduced)[0]["content"]["text"]
    assert "return clean(value)" in source_elements(reduced)[0]["content"]["text"]
    assert any(o["reason"] == "TOKEN_BUDGET" for o in report(reduced)["outcomes"])
    # The fitting class is now retained as an alternative to the oversized file;
    # it can supply the complete required method without duplicating its source.
    selected = source_elements(reduced)[0]["content"]
    outcome = reduced["selection"]["definitionRetrieval"]["outcomes"][0]
    assert selected["source"]["symbol"] == "Service"
    assert outcome["reason"] == "COVERED" and outcome["coveringDefinitionId"] == selected["id"]
    assert selected["source"]["startLine"] <= outcome["startLine"] <= outcome["endLine"] <= selected["source"]["endLine"]


def test_optional_relationship_metadata_does_not_exhaust_mandatory_source_budget(indexed):
    config = {"seedMode": "EXPLICIT", "seeds": [{"mode": "QUALIFIED_NAME", "value": "Service.handle"}], "maxHops": 0}

    def required_class(resource):
        resource["spec"]["requiredContext"].append("python-definitions")
        resource["spec"]["definitionRetrieval"] = {"version": "1", "mode": "QUALIFIED_NAME", "identifiers": ["Service"],
            "maxIdentifiers": 16, "maxResults": 20, "maxDefinitionBytes": 16384, "maxTotalBytes": 65536}
    baseline = context(indexed, config | {"maxTokens": 1}, optional=True, extra=required_class)
    bounded = context(indexed, config, optional=True, extra=required_class, budget=baseline["tokenCount"] + 10)
    assert len(source_elements(bounded)) == 1
    assert "class Service:" in source_elements(bounded)[0]["content"]["text"]
    assert bounded["tokenCount"] <= bounded["tokenBudget"]
    assert report(bounded)["outcomes"][0]["reason"] == "COVERED"


def test_oversized_import_locator_is_bounded_without_prefix_expansion():
    locator = ".".join(["module"] * 200)
    g, _ = graph({"service.py": ("import " + locator + "\n").encode()})
    edge = next(e for e in g.edges if e.kind == "IMPORTS")
    assert edge.status == "UNRESOLVED" and edge.reason == "IDENTIFIER_LIMIT"
    assert len(edge.locator) == 512


@pytest.mark.parametrize("selector", ["Service.handle", "Service"])
def test_required_relationship_source_is_deduplicated_before_budget_admission(indexed, selector):
    config = {"seedMode": "EXPLICIT", "seeds": [{"mode": "QUALIFIED_NAME", "value": "Service.handle"}], "maxHops": 0}

    def required_definition(resource):
        resource["spec"]["requiredContext"].append("python-definitions")
        resource["spec"]["definitionRetrieval"] = {"version": "1", "mode": "QUALIFIED_NAME", "identifiers": [selector],
            "maxIdentifiers": 16, "maxResults": 20, "maxDefinitionBytes": 16384, "maxTotalBytes": 65536}
    full = context(indexed, config, extra=required_definition)
    summary_tokens = sum(e["tokenCount"] for e in full["elements"] if "relationshipRetrieval" in e["content"])
    bounded = context(indexed, config, extra=required_definition, budget=full["tokenCount"] - summary_tokens + 5)
    assert len(source_elements(bounded)) == 1
    assert set(source_elements(bounded)[0]["content"]["selectionReasons"]) == {"python-definitions", "repository-relationships"}
    assert bounded["tokenCount"] <= bounded["tokenBudget"]


@pytest.mark.parametrize("relationships", [True, False])
@pytest.mark.parametrize("optional", [True, False])
def test_unsupported_encoding_is_omitted_before_later_valid_candidates(tmp_path, relationships, optional):
    _initialize_repository(tmp_path)
    (tmp_path / "a-invalid.md").write_bytes(b"\xff")
    (tmp_path / "b-binary.bin").write_bytes(b"binary\0data")
    _write(tmp_path, "z-valid.txt", "Complete valid source.\n")
    revision = _commit(tmp_path)
    snapshot = MvpRepositoryScanner(relationship_config=RelationshipBuildConfig() if relationships else None).scan(tmp_path, revision=revision)
    bound = tmp_path, snapshot, InMemoryRepositoryKnowledgeProvider(snapshot)
    config = {"seedMode": "EXPLICIT", "seeds": [{"mode": "PATH", "value": p}
        for p in ("a-invalid.md", "b-binary.bin", "z-valid.txt")], "maxHops": 0}
    package = context(bound, config, optional=optional)
    assert [e["content"]["source"]["path"] for e in source_elements(package)] == ["z-valid.txt"]
    assert [o["reason"] for o in report(package)["outcomes"]] == ["UNSUPPORTED", "UNSUPPORTED", "MATERIALIZED"]


@pytest.mark.parametrize("declaration", [
    "@helper\ndef run(value: helper = helper(), *, option=helper()) -> helper:\n    from b import helper\n    return helper()\n",
    "@helper\nasync def run(value=helper()):\n    from b import helper\n    return helper()\n",
    "@helper\nclass C(helper):\n    from b import helper\n    value = helper()\n",
    "def outer():\n    from a import helper\n    @helper\n    def run(value=helper()):\n        from b import helper\n        return helper()\n",
])
def test_definition_headers_use_enclosing_bindings_while_bodies_use_local_bindings(declaration):
    files = {"a.py": b"def helper(): return 1\n", "b.py": b"def helper(): return 2\n",
             "service.py": ("from a import helper\n" + declaration).encode()}
    g, _ = graph(files)
    nodes = {n.key: n for n in g.nodes}
    references = [e for e in g.edges if e.occurrence_path == "service.py" and e.kind == "REFERENCES" and e.locator == "helper"]
    assert references and all(e.status == "RESOLVED" for e in references)
    body_line = len(files["service.py"].decode().splitlines())
    assert all(nodes[e.target].path == ("b.py" if e.line == body_line else "a.py") for e in references)


@pytest.mark.parametrize("initializer", [
    "from impl import target as api\n", "api = 42\n", "if enabled:\n    from impl import target as api\n",
])
@pytest.mark.parametrize("consumer", [
    "from pkg import api as chosen\ndef run(): return chosen()\n",
    "from pkg import api as chosen\ndef run(): return chosen.unrelated()\n",
    "import pkg\ndef run(): return pkg.api.unrelated()\n",
])
def test_package_bindings_prevent_same_named_submodule_resolution(initializer, consumer):
    files = {"a-consumer.py": consumer.encode(),
             "impl.py": b"def target(): pass\n", "pkg/__init__.py": initializer.encode(),
             "pkg/api.py": b"def unrelated(): pass\n"}
    g, _ = graph(files)
    selected = [e for e in g.edges if e.occurrence_path == "a-consumer.py" and e.kind in {"IMPORTS", "REFERENCES"}]
    affected = [e for e in selected if e.locator != "pkg"]
    assert affected and all(e.target is None for e in affected)
    assert all(e.status == "UNRESOLVED" for e in affected)


def test_direct_package_definition_takes_precedence_over_submodule_and_plain_submodule_remains_supported():
    files = {"consumer.py": b"from pkg import api\nfrom plain import api as module\ndef run(): return api()\n",
             "pkg/__init__.py": b"def api(): pass\n", "pkg/api.py": b"def unrelated(): pass\n",
             "plain/__init__.py": b"", "plain/api.py": b"def helper(): pass\n"}
    g, _ = graph(files)
    nodes = {n.key: n for n in g.nodes}
    api = [e for e in g.edges if e.occurrence_path == "consumer.py" and e.locator in {"pkg.api", "api"}]
    assert api and all(e.status == "RESOLVED" and nodes[e.target].path == "pkg/__init__.py" for e in api)
    assert any(e.locator == "plain.api" and e.status == "RESOLVED" and nodes[e.target].path == "plain/api.py" for e in g.edges)


def test_definition_resolution_preserves_ambiguous_parent_module():
    files = {"helper.py": b"def normalize(v): return v\n",
             "src/helper.py": b"from impl import normalize\n", "impl.py": b"def normalize(v): return v\n",
             "consumer.py": b"from helper import normalize\ndef run(v): return normalize(v)\n"}
    g, _ = graph(files)
    nodes = {n.key: n for n in g.nodes}
    affected = [e for e in g.edges if e.occurrence_path == "consumer.py" and e.locator in {"helper.normalize", "normalize"}]
    assert affected and all(e.status == "AMBIGUOUS" and e.target is None for e in affected)
    assert all({nodes[key].path for key in e.candidates} == {"helper.py", "src/helper.py"} for e in affected)


def test_explicit_module_import_uses_submodule_namespace_without_following_package_attributes():
    files = {"consumer.py": b"from pkg import api as function\nimport pkg.api as module\nimport pkg.api\ndef run():\n    function()\n    module.helper()\n    pkg.api.helper()\n",
             "pkg/__init__.py": b"def api(): pass\n", "pkg/api.py": b"def helper(): pass\n"}
    g, _ = graph(files)
    nodes = {n.key: n for n in g.nodes}
    imports = [e for e in g.edges if e.kind == "IMPORTS" and e.occurrence_path == "consumer.py"]
    assert [nodes[e.target].kind for e in imports] == ["DEFINITION", "FILE", "FILE"]
    refs = [e for e in g.edges if e.kind == "REFERENCES" and e.occurrence_path == "consumer.py"]
    assert {e.locator: nodes[e.target].path for e in refs if e.target is not None} == {
        "function": "pkg/__init__.py", "module.helper": "pkg/api.py", "pkg.api.helper": "pkg/api.py"}


@pytest.mark.parametrize("optional", [False, True])
@pytest.mark.parametrize("outer_first", [False, True])
def test_covering_alternatives_preserve_fitting_units_until_task_budget_admission(tmp_path, optional, outer_first):
    _initialize_repository(tmp_path)
    _write(tmp_path, "large.py", "# padding\n" * 1000 + "def f(): return 1\n")
    snapshot = MvpRepositoryScanner(relationship_config=RelationshipBuildConfig()).scan(tmp_path, revision=_commit(tmp_path))
    bound = tmp_path, snapshot, InMemoryRepositoryKnowledgeProvider(snapshot)
    config = {"seedMode": "EXPLICIT", "seeds": [{"mode": "PATH", "value": "large.py"}] if outer_first else
        [{"mode": "NAME", "value": "f"}], "direction": "OUTGOING" if outer_first else "INCOMING",
        "edgeKinds": ["CONTAINS"], "maxHops": 1}
    if not outer_first:
        baseline = context(bound, config | {"maxHops": 0}, optional=optional, budget=2500)
        assert "def f(): return 1" in source_elements(baseline)[0]["content"]["text"]
    bounded = context(bound, config, optional=optional, budget=2500)
    sources = source_elements(bounded)
    assert len(sources) == 1
    assert "def f(): return 1" in sources[0]["content"]["text"] and "# padding" not in sources[0]["content"]["text"]
    assert bounded["tokenCount"] <= bounded["tokenBudget"]
    outcomes = report(bounded)["outcomes"]
    assert {o["reason"] for o in outcomes} == {"MATERIALIZED", "TOKEN_BUDGET"}
    assert all("coveringNodeId" not in o for o in outcomes if o["reason"] == "MATERIALIZED")
    assert report(bounded)["sourceBytes"] == len(sources[0]["content"]["text"].encode())
    assert bounded == context(bound, config, optional=optional, budget=2500)

    full = context(bound, config, optional=optional)
    assert len(source_elements(full)) == 1
    assert "# padding" in source_elements(full)[0]["content"]["text"]
    assert {o["reason"] for o in report(full)["outcomes"]} == {"MATERIALIZED", "COVERED"}
    assert report(full)["sourceBytes"] == len(source_elements(full)[0]["content"]["text"].encode())


@pytest.mark.parametrize("consumer", [
    "import pkg.sub.helper as h\ndef run(): return h.helper()\n",
    "import pkg.sub.helper\ndef run(): return pkg.sub.helper.helper()\n",
    "from pkg.sub.helper import helper\ndef run(): return helper()\n",
    "from pkg.sub import helper as h\ndef run(): return h.helper()\n",
])
@pytest.mark.parametrize("ancestor", ["module", "ambiguous", "namespace", "package"])
def test_dotted_targets_validate_all_package_ancestors(consumer, ancestor):
    files = {"consumer.py": consumer.encode(), "pkg/sub/helper.py": b"def helper(): return 1\n"}
    if ancestor == "module":
        files["pkg.py"] = b""
    elif ancestor == "ambiguous":
        files.update({"pkg/__init__.py": b"", "src/pkg/__init__.py": b""})
    elif ancestor == "package":
        files["pkg/__init__.py"] = b""
    g, definitions = graph(files)
    affected = [e for e in g.edges if e.occurrence_path == "consumer.py" and e.kind in {"IMPORTS", "REFERENCES"}]
    assert len(affected) == 2
    if ancestor in {"namespace", "package"}:
        assert all(e.status == "RESOLVED" and e.target is not None for e in affected)
    else:
        expected = ("UNRESOLVED", "NON_PACKAGE_PARENT") if ancestor == "module" else ("AMBIGUOUS", "DUPLICATE_PARENT_MODULE")
        assert all((e.status, e.reason) == expected and e.target is None for e in affected)
        if ancestor == "ambiguous":
            nodes = {n.key: n for n in g.nodes}
            assert all({nodes[key].path for key in e.candidates} == {"pkg/__init__.py", "src/pkg/__init__.py"} for e in affected)
        response = query(RelationshipIndex(g, "rev", "snapshot", definitions),
            seeds=[{"mode": "PATH", "value": "consumer.py"}], direction="OUTGOING", edgeKinds=["IMPORTS", "REFERENCES"])
        assert {n.node.path for n in response.nodes} == {"consumer.py"}


@pytest.mark.parametrize("expression", [
    "[(helper := value) for value in values]",
    "{(helper := value) for value in values}",
    "{value: (helper := value) for value in values}",
    "((helper := value) for value in values)",
    "[value for value in values if (helper := value)]",
    "[[(helper := value) for value in values] for other in values]",
])
@pytest.mark.parametrize("local", [False, True])
def test_comprehension_walrus_bindings_shadow_enclosing_imports(expression, local):
    body = "assigned = " + expression + "\nhelper()\n"
    source = "from helper import helper\n" + ("def run(values):\n" + "".join("    " + line + "\n" for line in body.splitlines()) if local else body)
    g, definitions = graph({"helper.py": b"def helper(): return 1\n", "consumer.py": source.encode()})
    affected = [e for e in g.edges if e.occurrence_path == "consumer.py" and e.kind == "REFERENCES" and e.locator == "helper"]
    assert len(affected) == 1
    assert affected[0].status == "UNRESOLVED" and affected[0].reason == "SHADOWED_OR_CONDITIONAL_BINDING"
    response = query(RelationshipIndex(g, "rev", "snapshot", definitions), seeds=[{
        "mode": "QUALIFIED_NAME", "value": "run", "path": "consumer.py"}] if local else [{"mode": "PATH", "value": "consumer.py"}],
        direction="OUTGOING", edgeKinds=["REFERENCES"])
    assert {n.node.path for n in response.nodes} == {"consumer.py"}


@pytest.mark.parametrize("expression", [
    "[helper for helper in values]",
    "[(lambda: (helper := value)) for value in values]",
])
def test_comprehension_iteration_and_lambda_bindings_do_not_escape(expression):
    source = "from helper import helper\ndef run(values):\n    assigned = " + expression + "\n    return helper()\n"
    g, _ = graph({"helper.py": b"def helper(): return 1\n", "consumer.py": source.encode()})
    references = [e for e in g.edges if e.occurrence_path == "consumer.py" and e.kind == "REFERENCES" and e.locator == "helper"]
    assert len(references) == 1 and references[0].status == "RESOLVED"


@pytest.mark.parametrize("declaration", [
    "def inner(value=(helper := 42)): pass",
    "async def inner(*, value=(helper := 42)): pass",
    "@(helper := decorate)\ndef inner(): pass",
    "class Inner((helper := Base)): pass",
    "class Inner(metaclass=(helper := Meta)): pass",
    "inner = lambda value=(helper := 42): None",
    "inner = [lambda value=(helper := value): None for value in values]",
])
@pytest.mark.parametrize("local", [False, True])
def test_definition_header_assignments_shadow_enclosing_imports(declaration, local):
    body = declaration + "\nhelper()\n"
    source = "from helper import helper\n" + ("def run():\n" + "".join("    " + line + "\n" for line in body.splitlines()) if local else body)
    g, definitions = graph({"helper.py": b"def helper(): pass\n", "consumer.py": source.encode()})
    calls = [e for e in g.edges if e.kind == "REFERENCES" and e.occurrence_path == "consumer.py" and e.locator == "helper"]
    assert len(calls) == 1 and calls[0].status == "UNRESOLVED"
    assert calls[0].reason == "SHADOWED_OR_CONDITIONAL_BINDING"
    response = query(RelationshipIndex(g, "rev", "snapshot", definitions), seeds=[{
        "mode": "QUALIFIED_NAME", "value": "run", "path": "consumer.py"}] if local else [{"mode": "PATH", "value": "consumer.py"}],
        direction="OUTGOING", edgeKinds=["REFERENCES"])
    assert {n.node.path for n in response.nodes} == {"consumer.py"}


@pytest.mark.parametrize("declaration", [
    "def inner():\n    helper = 42",
    "class Inner:\n    helper = 42",
    "inner = lambda: (helper := 42)",
])
def test_nested_definition_body_assignments_do_not_shadow_enclosing_imports(declaration):
    source = "from helper import helper\ndef run():\n" + "".join("    " + line + "\n" for line in declaration.splitlines()) + "    return helper()\n"
    g, _ = graph({"helper.py": b"def helper(): pass\n", "consumer.py": source.encode()})
    calls = [e for e in g.edges if e.kind == "REFERENCES" and e.occurrence_path == "consumer.py" and e.locator == "helper"]
    assert len(calls) == 1 and calls[0].status == "RESOLVED"


@pytest.mark.parametrize("consumer, resolves", [
    ("import pkg\ndef run(): return pkg.helper.normalize(1)\n", False),
    ("import pkg as p\ndef run(): return p.helper.normalize(1)\n", False),
    ("import pkg.helper\ndef run(): return pkg.helper.normalize(1)\n", True),
    ("import pkg.helper as h\ndef run(): return h.normalize(1)\n", True),
    ("from pkg import helper as h\ndef run(): return h.normalize(1)\n", True),
])
@pytest.mark.parametrize("namespace", [False, True])
def test_package_attributes_require_explicit_submodule_imports(consumer, resolves, namespace):
    files = {"pkg/helper.py": b"def normalize(v): return v\n", "consumer.py": consumer.encode()}
    if not namespace:
        files["pkg/__init__.py"] = b""
    g, definitions = graph(files)
    refs = [e for e in g.edges if e.kind == "REFERENCES" and e.occurrence_path == "consumer.py"]
    assert len(refs) == 1
    if resolves:
        assert refs[0].status == "RESOLVED"
    else:
        assert refs[0].status == "UNRESOLVED" and refs[0].target is None
        response = query(RelationshipIndex(g, "rev", "snapshot", definitions),
            seeds=[{"mode": "QUALIFIED_NAME", "value": "run", "path": "consumer.py"}], direction="OUTGOING", edgeKinds=["REFERENCES"])
        assert {n.node.path for n in response.nodes} == {"consumer.py"}


@pytest.mark.parametrize("optional", [False, True])
def test_exact_fallback_counts_unique_candidates_before_result_limit(tmp_path, optional):
    _initialize_repository(tmp_path)
    _write(tmp_path, "service.py", "class Service:\n    def handle(self):\n        # " + "padding" * 100 + "\n        return 1\n\ndef small(): return 1\n")
    snapshot = MvpRepositoryScanner().scan(tmp_path, revision=_commit(tmp_path))
    bound = tmp_path, snapshot, InMemoryRepositoryKnowledgeProvider(snapshot)
    config = {"seedMode": "EXPLICIT", "seeds": [{"mode": "NAME", "value": "handle"},
        {"mode": "QUALIFIED_NAME", "value": "Service.handle"}, {"mode": "NAME", "value": "small"}],
        "maxResults": 2, "maxUnitBytes": 100, "fallback": "EXACT_LEXICAL"}
    package = context(bound, config, optional=optional)
    assert [e["content"]["source"]["symbol"] for e in source_elements(package)] == ["small"]
    assert report(package)["fallback"] == "EXACT_LEXICAL"
    assert [o["reason"] for o in report(package)["outcomes"]] == ["UNIT_BYTE_LIMIT", "MATERIALIZED"]
    assert package == context(bound, config, optional=optional)
