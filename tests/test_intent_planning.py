"""Real two-handler/Context Builder flow against a committed fixture repository."""

from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest

from aep.analyze_issue import AnalyzeIssueTaskHandler
from aep.build_implementation_plan import BuildImplementationPlanTaskHandler
from aep.context_builder import ContextBuilder, ContextInputValidationError
from aep.context_identity import context_identity
from aep.execution_replay import ExecutionReplayService
from aep.dogfood_runtime import _pinned_workspace_reader
from aep.generated_artifact_store import InMemoryGeneratedArtifactStore
from aep.intent_grounding import request_sources, target_id
from aep.intent_contracts import content_digest
from aep.intent_planning import MODE, proposal_schema
from aep.model_invocation import FakeModelAdapter, ModelResponse, ModelUsage
from aep.provider_schema import validate_openai_strict_schema
from aep.repository_knowledge import InMemoryRepositoryKnowledgeProvider, scanner_for_tasks
from aep.resource_loader import ResourceLoader, ResourceValidationError, ResourceRef
from aep.runtime_store import InMemoryRuntimeObjectStore
from aep.task_dag import resolve_task_dag, InvalidWorkflowGraphError
from aep.workflow_execution import WorkflowExecutionCreator
from aep.workflow_scheduler import WorkflowScheduler


ROOT = Path(__file__).parents[1]
FIXTURES = ROOT / "fixtures/intent-planning"
NOW = "2026-12-06T00:00:00Z"


def git(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True).stdout.decode().strip()


def fixture():
    return json.loads((FIXTURES / "issue-and-responses.json").read_text(encoding="utf-8"))


def setup(tmp_path, data=None, mutate_resources=None, provider_mutation=None, reader_mutation=None, duplicate=False,
          propagate_errors=False, max_attempts=1, replay_from=None, workflow_version="1.0.0"):
    data = data or fixture()
    definitions = json.loads((FIXTURES / "resources.json").read_text(encoding="utf-8"))
    if mutate_resources:
        mutate_resources(definitions)
    root = tmp_path / "repo"
    root.mkdir(exist_ok=True)
    for item in definitions:
        dest = root / ".ai" / ("workspace.yaml" if item["kind"] == "Workspace" else item["kind"].lower() + "s/" + item["metadata"]["name"] + ".json")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(json.dumps(item), encoding="utf-8")
    for name, text in data["files"].items():
        dest = root / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(text.encode())
    git(root, "init", "-q")
    git(root, "config", "core.autocrlf", "false")
    git(root, "add", ".")
    if replay_from is None:
        git(root, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "Fixture")
    revision = git(root, "rev-parse", "HEAD")
    resources = ResourceLoader(root).load()
    workflow_resource = resources.get(ResourceRef("Workflow", "intent-analysis-plan", workflow_version))
    plan = resolve_task_dag(workflow_resource, resources)
    snapshot = scanner_for_tasks(r for r in definitions if r["kind"] == "Task").scan(root, revision=revision, scanned_at=NOW)
    provider = InMemoryRepositoryKnowledgeProvider(provider_mutation(snapshot) if provider_mutation else snapshot)
    store = replay_from.store if replay_from else InMemoryRuntimeObjectStore()
    artifacts = InMemoryGeneratedArtifactStore(runtime_store=store)
    reader = _pinned_workspace_reader(root, revision)
    if reader_mutation:
        reader = reader_mutation(reader)
    builder = ContextBuilder(repository_knowledge=provider, artifact_store=artifacts,
        runtime_store=store, repository_file_reader=reader,
        expected_context_identities={tuple(p["taskRef"][k] for k in ("kind", "name", "version")): context_identity(p)
            for p in store.list_by_workflow_execution(replay_from.workflow["id"]) if p.get("kind") == "ContextPackage"}
            if replay_from else None,
        require_expected_context_identity=bool(replay_from))
    adapter = FakeModelAdapter([ModelResponse(output=data[name], usage=ModelUsage(20, 20), latency_ms=1)
                                for name in ("analysis", "plan")])
    workflow = ExecutionReplayService(store).replay(replay_from.workflow["id"], context_mode="rebuild", timestamp=NOW) if replay_from else WorkflowExecutionCreator(store).create(event=data["event"], workflow=workflow_resource,
        event_resource=resources.get(ResourceRef("Event", "github-issue-created", "1.0.0")),
        repository_revision=revision, knowledge_graph_version=snapshot.snapshot_version, timestamp=NOW)
    if replay_from:
        workflow = store.update_status(workflow["id"], status="RUNNING", expected_status="PENDING", updated_at=NOW)
    common = dict(resources=resources, runtime_store=store, context_builder=builder, artifact_store=artifacts,
        model_adapter=adapter, event_resolver=lambda _: data["event"], clock=lambda: NOW)
    handlers = {"analyze-issue": AnalyzeIssueTaskHandler(**common),
                "build-implementation-plan": BuildImplementationPlanTaskHandler(**common)}
    results = []
    class Executor:
        def execute(self, task, execution):
            try:
                result = handlers[task.name].execute(task, execution)
            except Exception as error:
                if propagate_errors:
                    raise
                pytest.fail(str(error))
            results.append(result)
            if duplicate and result.succeeded:
                again = handlers[task.name].execute(task, store.get(execution["id"]))
                assert again.succeeded, again
            return result
    scheduler = WorkflowScheduler(store, Executor(), clock=lambda: NOW, max_attempts=max_attempts)
    return SimpleNamespace(root=root, resources=resources, store=store, artifacts=artifacts, adapter=adapter,
        workflow=workflow, plan=plan, scheduler=scheduler, results=results, data=data, snapshot=snapshot, handlers=handlers)


def step(run):
    return run.scheduler.reconcile(run.plan, run.store.get(run.workflow["id"]))


def payloads(run, kind):
    records = run.store.list_by_workflow_execution(run.workflow["id"])
    return [json.loads(run.artifacts.get_content(r["id"])) for r in records
            if r.get("kind") == "GeneratedArtifact" and r.get("artifactType") == kind]


def test_two_task_route_publishes_grounded_non_insertion_plan_and_preserves_checkout(tmp_path):
    run = setup(tmp_path, duplicate=True)
    step(run)
    step(run)
    step(run)
    assert all(r.succeeded for r in run.results), run.results
    assert len(run.results) == 2, json.dumps([dict(r) for r in run.store.list_by_workflow_execution(run.workflow["id"]) if r.get("kind") == "TaskExecution"])
    assert len(run.adapter.requests) == 2
    assert run.store.get(run.workflow["id"])["budgetConsumption"]["workflow"]["modelInvocations"] == 2
    assert git(run.root, "status", "--porcelain") == ""
    intent = payloads(run, "INTENT_CONTRACT")[0]
    assert intent["constraints"]["allowedPaths"] == ["README.md"]
    assert len(intent["criteria"]) == 3
    assert intent["criteria"][0]["source"]["requestDigest"] == request_sources(run.data["event"])["requestDigest"]
    grounding = payloads(run, "GROUNDED_CONTEXT")[0]
    assert grounding["targets"][0]["unitKind"] == "DOCUMENT_SECTION"
    plan = payloads(run, "OUTCOME_PLAN")[0]
    assert {a["kind"] for a in plan["assertions"]} == {"ABSENCE", "PRESENCE"}
    assert any(len(a["criterionIds"]) == 2 for a in plan["assertions"])
    assert not payloads(run, "SCOPE_GRANT")
    assert not payloads(run, "REQUIREMENT_RESULTS")
    reports = payloads(run, "EVALUATION_REPORT")
    assert all(r["status"] == "UNKNOWN" for report in reports for r in report["results"])
    assert reports[-1]["routing"] == "READY_FOR_SCOPE"
    packages = [r for r in run.store.list_by_workflow_execution(run.workflow["id"]) if r.get("kind") == "ContextPackage"]
    assert len(packages) == 2
    grounded = [e["content"]["intentGrounding"] for p in packages for e in p["elements"] if "intentGrounding" in e["content"]]
    assert "Obsolete sentence." in grounded[0]["units"][0]["text"]


@pytest.mark.parametrize("schema", ["analysisProposal", "planProposal"])
def test_model_proposals_are_provider_compatible(schema):
    validate_openai_strict_schema(proposal_schema(schema))


@pytest.mark.parametrize("mutation,reason", [
    (lambda d: d["analysis"]["interpretations"].pop(), "SOURCE_COVERAGE_MISMATCH"),
    (lambda d: d["analysis"]["interpretations"][0]["outcomes"].append({"kind": "DIFF_CHECK", "expected": "git diff --check"}), "INVENTED_DIFF_CHECK_OBLIGATION"),
    (lambda d: d["analysis"]["interpretations"][1]["outcomes"][0].update(expected="> Updated wording"), "ISSUE_QUOTE_CONTAMINATION"),
    (lambda d: d["analysis"]["interpretations"][0].update(literalMode="EXACT_BYTES", literal="Obsolete sentence."), "UNSUPPORTED_EXACT_LITERAL"),
])
def test_invalid_analysis_keeps_decisive_invocation_evidence_without_authoritative_artifacts(tmp_path, mutation, reason):
    data = fixture()
    mutation(data)
    run = setup(tmp_path, data)
    step(run)
    assert not run.results[0].succeeded
    assert run.results[0].failure_class.value == "EVALUATION"
    assert reason in run.results[0].message
    assert not payloads(run, "INTENT_CONTRACT")
    invocations = [r for r in run.store.list_by_workflow_execution(run.workflow["id"]) if r.get("kind") == "AgentInvocation"]
    assert invocations[0]["status"] == "FAILED"


@pytest.mark.parametrize("mutation,reason", [
    (lambda d: d["plan"]["assertions"].pop(), "MISSING_CRITERION_OR_OUTCOME"),
    (lambda d: d["plan"]["assertions"][0].update(criterionIds=["invented"]), "UNKNOWN_CRITERION"),
    (lambda d: d["plan"]["assertions"][0].update(targetIds=["invented"]), "UNKNOWN_GROUNDING"),
    (lambda d: d["plan"]["assertions"][0].update(kind="BUILD"), "INVENTED_ASSERTION_OBLIGATION"),
])
def test_invalid_plan_does_not_publish_grounding_or_plan(tmp_path, mutation, reason):
    data = fixture()
    mutation(data)
    run = setup(tmp_path, data)
    step(run)
    step(run)
    assert run.results[0].succeeded
    assert not run.results[1].succeeded
    assert run.results[1].failure_class.value == "EVALUATION"
    assert reason in run.results[1].message
    assert not payloads(run, "OUTCOME_PLAN")
    assert not payloads(run, "GROUNDED_CONTEXT")


@pytest.mark.parametrize("ambiguous", [False, True])
def test_unsupported_or_ambiguous_requirement_can_produce_a_safe_plan_with_review(tmp_path, ambiguous):
    data = fixture()
    first = data["analysis"]["interpretations"][0]
    if ambiguous:
        first.update(role="AMBIGUOUS", ambiguities=["Meaning of obsolete requires confirmation."])
    else:
        first["outcomes"] = [{"kind": "BEHAVIOR", "expected": "Behavior matches the updated description."}]
        data["plan"]["assertions"][0].update(kind="BEHAVIOR", expected="Paraphrased behavioral objective.")
    run = setup(tmp_path, data)
    step(run)
    step(run)
    assert all(r.succeeded for r in run.results), run.results
    assert len(payloads(run, "OUTCOME_PLAN")) == 1
    report = payloads(run, "EVALUATION_REPORT")[-1]
    assert report["routing"] == "REVIEW_REQUIRED"
    assert report["results"][0]["status"] == "UNKNOWN"
    assert report["results"][0]["support"] == ("AMBIGUOUS" if ambiguous else "UNSUPPORTED")


def test_missing_grounding_emits_clarification_without_fabricating_a_plan(tmp_path):
    data = fixture()
    for record in data["analysis"]["interpretations"][:3]:
        record["targets"][0]["selector"] = "Missing section"
    data["plan"]["assertions"] = []
    cid = request_sources(data["event"])["sources"][0]["id"].replace("source-", "criterion-")
    data["plan"]["requests"] = [{"kind": "CLARIFICATION", "criterionIds": [cid], "questions": ["Which section should change?"]}]
    run = setup(tmp_path, data)
    step(run)
    step(run)
    assert all(r.succeeded for r in run.results), run.results
    assert not payloads(run, "OUTCOME_PLAN")
    report = payloads(run, "EVALUATION_REPORT")[-1]
    assert report["routing"] == "CONTEXT_REQUIRED"
    assert len(payloads(run, "FOLLOWUP_PROPOSAL")) == 1
    assert len(run.adapter.requests) == 2


def test_mixed_legacy_downstream_route_is_rejected_before_execution(tmp_path):
    def mutate(resources):
        task = deepcopy(next(r for r in resources if r["kind"] == "Task"))
        task["metadata"].update(name="generate-patch", version="1.0.0")
        task["spec"].pop("executionContract")
        resources.append(task)
        wf = next(r for r in resources if r["kind"] == "Workflow")
        wf["spec"]["tasks"].append({"taskRef": {"kind": "Task", "name": "generate-patch", "version": "1.0.0"}})
    with pytest.raises(InvalidWorkflowGraphError, match="isolated two-Task"):
        setup(tmp_path, mutate_resources=mutate)


def test_stale_repository_snapshot_is_rejected_before_planner_dispatch(tmp_path):
    run = setup(tmp_path, provider_mutation=lambda s: replace(s, repository_revision="b" * 40,
        files=tuple(replace(f, provenance=replace(f.provenance, repository_revision="b" * 40)) for f in s.files)))
    step(run)
    step(run)
    assert run.results[0].succeeded
    assert not run.results[1].succeeded
    assert len(run.adapter.requests) == 1
    assert not payloads(run, "OUTCOME_PLAN")


@pytest.mark.parametrize("kind,path,selector", [("FILE", "README.md", None),
    ("ABSENT_FILE", "new-file.md", None), ("DEFINITION", "helpers.py", "launch")])
def test_existing_exact_file_absence_and_definition_materialization(tmp_path, kind, path, selector):
    data = fixture()
    target = {"kind": kind, "path": path, "selector": selector}
    for r in data["analysis"]["interpretations"][:3]:
        r["targets"] = [target]
    for a in data["plan"]["assertions"]:
        a["targetIds"] = [target_id(target)]
    run = setup(tmp_path, data)
    step(run)
    step(run)
    assert all(r.succeeded for r in run.results), run.results
    target = payloads(run, "GROUNDED_CONTEXT")[0]["targets"][0]
    assert target["unitKind"] == kind
    assert (target["preimageDigest"] is None) == (kind == "ABSENT_FILE")
    assert git(run.root, "status", "--porcelain") == ""


def test_absence_only_plan_never_requires_an_insertion(tmp_path):
    data = fixture()
    for record in data["analysis"]["interpretations"][:3]:
        record["outcomes"] = [{"kind": "ABSENCE", "expected": "Obsolete sentence."}]
    cids = [s["id"].replace("source-", "criterion-") for s in request_sources(data["event"])["sources"][:3]]
    data["plan"]["assertions"] = [{"criterionIds": cids, "targetIds": data["plan"]["assertions"][0]["targetIds"],
        "kind": "ABSENCE", "expected": "Obsolete sentence."}]
    run = setup(tmp_path, data)
    step(run)
    step(run)
    assert all(r.succeeded for r in run.results), run.results
    assert [a["kind"] for a in payloads(run, "OUTCOME_PLAN")[0]["assertions"]] == ["ABSENCE"]


def test_context_and_scope_requests_are_bound_proposals_without_execution(tmp_path):
    data = fixture()
    data["analysis"]["requests"] = [{"kind": "CONTEXT", "paths": ["helpers.py"], "reason": "Read supporting code."}]
    data["plan"]["requests"] = [{"kind": "SCOPE", "targetIds": data["plan"]["assertions"][0]["targetIds"],
        "operations": ["REPLACE", "DELETE"], "reason": "Request bounded edit authority."}]
    run = setup(tmp_path, data)
    step(run)
    step(run)
    assert all(r.succeeded for r in run.results), run.results
    proposals = payloads(run, "FOLLOWUP_PROPOSAL")
    assert {p["response"]["kind"] for p in proposals} == {"CONTEXT", "SCOPE"}
    assert next(p for p in proposals if p["response"]["kind"] == "SCOPE")["response"]["context"]["contractType"] == "GROUNDED_CONTEXT"
    assert not payloads(run, "SCOPE_GRANT")
    assert len(run.adapter.requests) == 2


@pytest.mark.parametrize("ambiguous", [False, True])
def test_byte_or_ambiguous_region_omissions_are_explicit_and_never_truncated(tmp_path, ambiguous):
    data = fixture()
    if ambiguous:
        data["files"]["README.md"] += "\n## Overview\nDuplicate section.\n"
    else:
        data["files"]["README.md"] += "x" * 65536
    data["plan"]["assertions"] = []
    run = setup(tmp_path, data)
    step(run)
    step(run)
    assert all(r.succeeded for r in run.results), run.results
    assert not payloads(run, "OUTCOME_PLAN")
    packages = [r for r in run.store.list_by_workflow_execution(run.workflow["id"]) if r.get("kind") == "ContextPackage"]
    grounding = next(e["content"]["intentGrounding"] for p in packages for e in p["elements"] if "intentGrounding" in e["content"])
    assert grounding["targets"] == []
    assert grounding["omissions"][0]["reason"] == ("AMBIGUOUS" if ambiguous else "BYTE_LIMIT")
    assert payloads(run, "EVALUATION_REPORT")[-1]["routing"] == "CONTEXT_REQUIRED"


@pytest.mark.parametrize("field,value", [("workflowExecutionId", "workflowexecution-abcdef123456"),
    ("repositoryRevision", "b" * 40)])
def test_foreign_prior_evidence_is_rejected_before_planner_dispatch(tmp_path, monkeypatch, field, value):
    run = setup(tmp_path)
    step(run)
    original = run.artifacts.list_by_task_execution
    def foreign(producer_id):
        result = [deepcopy(dict(m)) for m in original(producer_id)]
        for metadata in result:
            if metadata["artifactType"] == "EVALUATION_REPORT":
                metadata["provenance"][field] = value
        return tuple(result)
    monkeypatch.setattr(run.artifacts, "list_by_task_execution", foreign)
    step(run)
    assert not run.results[-1].succeeded
    assert len(run.adapter.requests) == 1
    assert not payloads(run, "OUTCOME_PLAN")


def test_quoted_example_can_never_become_an_exact_byte_obligation(tmp_path):
    data = fixture()
    data["analysis"]["interpretations"][3].update(role="REQUIREMENT", literalMode="EXACT_BYTES", literal="> Updated wording")
    run = setup(tmp_path, data)
    step(run)
    assert not run.results[0].succeeded
    assert "UNSUPPORTED_EXACT_LITERAL" in run.results[0].message


def test_title_only_request_preserves_null_body_and_uses_title_anchors():
    event = fixture()["event"]
    event["issue"]["body"] = None
    units = request_sources(event)
    assert len(units["sources"]) == 1
    assert units["sources"][0]["location"].startswith("issue.title:")


def reanchor(data):
    """Refresh model fixture references after changing the original request."""
    mapping = {}
    for record, source in zip(data["analysis"]["interpretations"], request_sources(data["event"])["sources"]):
        mapping[record["sourceId"].replace("source-", "criterion-")] = source["id"].replace("source-", "criterion-")
        record["sourceId"] = source["id"]
    for assertion in data["plan"]["assertions"]:
        assertion["criterionIds"] = [mapping[cid] for cid in assertion["criterionIds"]]


def test_exact_bytes_are_asserted_only_when_explicitly_requested(tmp_path):
    data = fixture()
    lines = data["event"]["issue"]["body"].splitlines(keepends=True)
    lines[0] = "Add exactly `Required bytes.` to `README.md`.\n"
    data["event"]["issue"]["body"] = "".join(lines)
    reanchor(data)
    record = data["analysis"]["interpretations"][0]
    record.update(literalMode="EXACT_BYTES", literal="Required bytes.",
        outcomes=[{"kind": "EXACT_BYTES", "expected": "Required bytes."}])
    data["plan"]["assertions"][0].update(kind="EXACT_BYTES", expected="Required bytes.")
    run = setup(tmp_path, data)
    step(run)
    step(run)
    assert all(r.succeeded for r in run.results), run.results
    assert any(a["kind"] == "EXACT_BYTES" for a in payloads(run, "OUTCOME_PLAN")[0]["assertions"])


def test_bounded_structural_condition_keeps_its_identity_without_claiming_postimage_success(tmp_path):
    data = fixture()
    lines = data["event"]["issue"]["body"].splitlines(keepends=True)
    lines[2] = "Ensure the `Overview` section exists in `README.md`.\n"
    data["event"]["issue"]["body"] = "".join(lines)
    reanchor(data)
    record = data["analysis"]["interpretations"][2]
    record["outcomes"] = [{"kind": "STRUCTURE", "expected": "MARKDOWN_SECTION_EXISTS"}]
    shared = data["plan"]["assertions"][1]
    structural = deepcopy(shared)
    structural.update(criterionIds=shared["criterionIds"][1:], kind="STRUCTURE", expected="MARKDOWN_SECTION_EXISTS")
    shared["criterionIds"] = shared["criterionIds"][:1]
    data["plan"]["assertions"].append(structural)
    run = setup(tmp_path, data)
    step(run)
    step(run)
    assert all(r.succeeded for r in run.results), run.results
    report = payloads(run, "EVALUATION_REPORT")[-1]
    assert report["results"][2]["support"] == "GROUNDED_STRUCTURE"
    assert report["results"][2]["status"] == "UNKNOWN"


def test_unsupported_version_is_rejected_at_resource_load(tmp_path):
    def mutate(resources):
        next(r for r in resources if r["kind"] == "Task")["spec"]["executionContract"] = "intent-grounded/v999"
    with pytest.raises(ResourceValidationError):
        setup(tmp_path, mutate_resources=mutate)


def test_unresolved_user_restriction_stays_review_required(tmp_path):
    data = fixture()
    data["event"]["issue"]["body"] = data["event"]["issue"]["body"].replace("Only modify `README.md`.", "Only make safe changes.")
    reanchor(data)
    run = setup(tmp_path, data)
    step(run)
    step(run)
    assert all(r.succeeded for r in run.results), run.results
    assert all(c["ambiguities"] for c in payloads(run, "INTENT_CONTRACT")[0]["criteria"])
    assert payloads(run, "EVALUATION_REPORT")[-1]["routing"] == "REVIEW_REQUIRED"


def test_model_cannot_supply_grant_or_result_authority(tmp_path):
    data = fixture()
    data["plan"]["grant"] = {"allowAll": True}
    run = setup(tmp_path, data)
    step(run)
    step(run)
    assert run.results[1].failure_class.value == "EVALUATION"
    assert not payloads(run, "SCOPE_GRANT")
    assert not payloads(run, "OUTCOME_PLAN")


@pytest.mark.parametrize("partition,outcome_count", [
    ("combined", 1), ("split", 1), ("omit_target", 1),
    ("combined", 2), ("split", 2), ("omit_target", 2), ("distributed", 2),
])
def test_criterion_retains_all_declared_outcomes_and_targets(tmp_path, partition, outcome_count):
    data = fixture()
    lines = data["event"]["issue"]["body"].splitlines(keepends=True)
    lines[0] = ("Remove `Obsolete sentence.` from both Overview and Keep of `README.md`.\n" if outcome_count == 1 else
        "Remove `Obsolete sentence.` from Overview and include `Updated wording` in Keep of `README.md`.\n")
    data["event"]["issue"]["body"] = "".join(lines)
    reanchor(data)
    record = data["analysis"]["interpretations"][0]
    record["targets"].append({"path": "README.md", "kind": "MARKDOWN_SECTION", "selector": "Keep"})
    if outcome_count == 2:
        record["outcomes"].append({"kind": "PRESENCE", "expected": "Updated wording"})
    cid = data["plan"]["assertions"][0]["criterionIds"][0]
    target_ids = [target_id(t) for t in record["targets"]]
    assertions = []
    for index, outcome in enumerate(record["outcomes"]):
        groups = [[t] for t in target_ids] if partition == "split" else [
            target_ids if partition == "combined" else [target_ids[index if partition == "distributed" else 0]]]
        for group in groups:
            assertions.append({"criterionIds": [cid], "targetIds": group,
                "kind": outcome["kind"], "expected": outcome["expected"]})
    data["plan"]["assertions"] = assertions + data["plan"]["assertions"][1:]
    run = setup(tmp_path, data)
    step(run)
    step(run)
    assert run.results[0].succeeded, run.results
    if partition == "omit_target":
        assert not run.results[1].succeeded
        assert run.results[1].failure_class.value == "EVALUATION"
        assert "MISSING_REQUIRED_TARGET" in run.results[1].message
        assert not payloads(run, "OUTCOME_PLAN")
        assert not payloads(run, "GROUNDED_CONTEXT")
    else:
        assert run.results[1].succeeded, run.results
        plan = payloads(run, "OUTCOME_PLAN")[0]
        applicable = [a for a in plan["assertions"] if cid in a["criterionIds"]]
        assert {t for a in applicable for t in a["targetIds"]} == set(target_ids)
        assert {(a["kind"], a["expected"]) for a in applicable} == {(o["kind"], o["expected"]) for o in record["outcomes"]}
        assert payloads(run, "EVALUATION_REPORT")[-1]["routing"] == "READY_FOR_SCOPE"


@pytest.mark.parametrize("position,bom,newline", [
    ("first", True, "\n"), ("first", True, "\r\n"), ("first", False, "\n"),
    ("later", True, "\n"), ("later", True, "\r\n"),
    ("decorated", True, "\n"), ("decorated", False, "\r\n"),
])
def test_definition_decoding_preserves_original_blob_byte_spans(tmp_path, position, bom, newline):
    data = fixture()
    prefix = "# caf\u00e9\n\n" if position == "later" else "@decorator\n" if position == "decorated" else ""
    source = prefix + 'def launch():\n    return "ready \u2713"\n'
    data["files"]["helpers.py"] = ("\ufeff" if bom else "") + source.replace("\n", newline)
    target = {"path": "helpers.py", "kind": "DEFINITION", "selector": "launch"}
    for record in data["analysis"]["interpretations"][:3]:
        record["targets"] = [target]
    for assertion in data["plan"]["assertions"]:
        assertion["targetIds"] = [target_id(target)]
    run = setup(tmp_path, data)
    step(run)
    step(run)
    assert all(r.succeeded for r in run.results), run.results
    grounded = payloads(run, "GROUNDED_CONTEXT")[0]["targets"][0]
    raw = data["files"]["helpers.py"].encode("utf-8")
    expected_start = raw.index(b"@decorator" if position == "decorated" else b"def launch")
    assert grounded["preimageDigest"] == content_digest(raw)
    assert grounded["span"] == {"startByte": expected_start, "endByte": len(raw)}
    packages = [r for r in run.store.list_by_workflow_execution(run.workflow["id"]) if r.get("kind") == "ContextPackage"]
    unit = next(e["content"]["intentGrounding"]["units"][0] for p in packages for e in p["elements"] if "intentGrounding" in e["content"])
    assert unit["text"].encode("utf-8") == raw[expected_start:]
    definition = next(d for d in run.snapshot.definitions if d.qualified_name == "launch")
    assert content_digest(unit["text"].encode("utf-8")) == definition.source_digest


@pytest.mark.parametrize("digest_field", ["blob_digest", "source_digest"])
def test_bom_definition_still_rejects_stale_index_digests(tmp_path, digest_field):
    data = fixture()
    data["files"]["helpers.py"] = "\ufeff" + data["files"]["helpers.py"]
    target = {"path": "helpers.py", "kind": "DEFINITION", "selector": "launch"}
    for record in data["analysis"]["interpretations"][:3]:
        record["targets"] = [target]
    def stale(snapshot):
        return replace(snapshot, definitions=tuple(replace(d, **{digest_field: content_digest(b"stale")}) for d in snapshot.definitions))
    run = setup(tmp_path, data, provider_mutation=stale)
    step(run)
    step(run)
    assert run.results[0].succeeded
    assert not run.results[1].succeeded
    assert "intent definition digest mismatch" in run.results[1].message
    assert len(run.adapter.requests) == 1
    assert not payloads(run, "OUTCOME_PLAN")


@pytest.mark.parametrize("model_reports_ambiguity", [False, True])
def test_example_derived_replacement_retains_unique_ambiguities_and_review(tmp_path, model_reports_ambiguity):
    data = fixture()
    lines = data["event"]["issue"]["body"].splitlines(keepends=True)
    lines[0] = "Replace the wording according to the example below in `README.md`.\n"
    lines[3] = "> Old example text -> New example text\n"
    data["event"]["issue"]["body"] = "".join(lines)
    reanchor(data)
    record = data["analysis"]["interpretations"][0]
    record["outcomes"] = [{"kind": "ABSENCE", "expected": "Old example text"},
        {"kind": "PRESENCE", "expected": "New example text"}]
    reason = "Text condition comes from an example/context, not an explicit requirement."
    if model_reports_ambiguity:
        record["ambiguities"] = [reason, "Meaning needs confirmation."]
    old = data["plan"]["assertions"][0]
    first = [dict(old, kind=o["kind"], expected=o["expected"]) for o in record["outcomes"]]
    data["plan"]["assertions"] = first + data["plan"]["assertions"][1:]
    run = setup(tmp_path, data)
    step(run)
    step(run)
    assert all(r.succeeded for r in run.results), run.results
    ambiguity = payloads(run, "INTENT_CONTRACT")[0]["criteria"][0]["ambiguities"]
    expected = [reason, "Meaning needs confirmation."] if model_reports_ambiguity else [reason]
    assert ambiguity == expected
    assert len(payloads(run, "OUTCOME_PLAN")) == 1
    assert all(r["results"][0]["status"] == "UNKNOWN" and r["routing"] == "REVIEW_REQUIRED" for r in payloads(run, "EVALUATION_REPORT"))


@pytest.mark.parametrize("condition,target_kind,extra,ambiguous,missing,support,routing", [
    ("FILE_EXISTS", "FILE", False, False, False, "GROUNDED_STRUCTURE", "READY_FOR_SCOPE"),
    ("MARKDOWN_SECTION_EXISTS", "MARKDOWN_SECTION", False, False, False, "GROUNDED_STRUCTURE", "READY_FOR_SCOPE"),
    ("DEFINITION_EXISTS", "DEFINITION", False, False, False, "GROUNDED_STRUCTURE", "READY_FOR_SCOPE"),
    ("UNSUPPORTED_AST_CONDITION", "FILE", False, False, False, "UNSUPPORTED", "REVIEW_REQUIRED"),
    ("FILE_EXISTS", "MARKDOWN_SECTION", False, False, False, "UNSUPPORTED", "REVIEW_REQUIRED"),
    ("FILE_EXISTS", "FILE", True, False, False, "UNSUPPORTED", "REVIEW_REQUIRED"),
    ("FILE_EXISTS", "FILE", False, True, False, "AMBIGUOUS", "REVIEW_REQUIRED"),
    ("MARKDOWN_SECTION_EXISTS", "MARKDOWN_SECTION", False, False, True, "UNGROUNDED", "CONTEXT_REQUIRED"),
])
def test_mixed_outcome_support_is_aggregated_without_losing_blocking_conditions(
        tmp_path, condition, target_kind, extra, ambiguous, missing, support, routing):
    data = fixture()
    lines = data["event"]["issue"]["body"].splitlines(keepends=True)
    lines[0] = "Ensure the named target exists and remove `Obsolete sentence.` from `README.md`.\n"
    data["event"]["issue"]["body"] = "".join(lines)
    reanchor(data)
    target = {"path": "helpers.py" if target_kind == "DEFINITION" else "README.md", "kind": target_kind,
        "selector": "launch" if target_kind == "DEFINITION" else "Missing section" if missing else
                    "Overview" if target_kind == "MARKDOWN_SECTION" else None}
    record = data["analysis"]["interpretations"][0]
    record["targets"] = [target]
    record["outcomes"].append({"kind": "STRUCTURE", "expected": condition})
    if extra:
        record["outcomes"].append({"kind": "BEHAVIOR", "expected": "Requested behavior."})
    if ambiguous:
        record["ambiguities"] = ["Target meaning requires confirmation."]
    first = data["plan"]["assertions"][0]
    first["targetIds"] = [target_id(target)]
    data["plan"]["assertions"].append(dict(first, kind="STRUCTURE", expected=condition))
    if extra:
        data["plan"]["assertions"].append(dict(first, kind="BEHAVIOR", expected="Requested behavior."))
    if missing:
        data["plan"]["assertions"] = []
    run = setup(tmp_path, data)
    step(run)
    step(run)
    assert all(r.succeeded for r in run.results), run.results
    report = payloads(run, "EVALUATION_REPORT")[-1]
    assert report["results"][0]["support"] == support
    assert report["results"][0]["status"] == "UNKNOWN"
    assert report["routing"] == routing
    assert bool(payloads(run, "OUTCOME_PLAN")) == (not missing)
    if not ambiguous and not missing:
        assert payloads(run, "EVALUATION_REPORT")[0]["routing"] == routing


@pytest.mark.parametrize("violation", ["line-limit", "unit-limit", "byte-limit"])
def test_request_bound_violations_are_nonretryable_and_keep_the_actual_reason(tmp_path, violation):
    data = fixture()
    body = "x" * 4097 if violation == "line-limit" else "\n".join(["line"] * 129) if violation == "unit-limit" else "x" * 524289
    message = "intent request exceeds byte ceiling" if violation == "byte-limit" else "intent source units exceed contract bounds"
    data["event"]["issue"]["body"] = body
    run = setup(tmp_path, data, propagate_errors=True, max_attempts=3)
    for _ in range(3):
        step(run)
    attempts = [r for r in run.store.list_by_workflow_execution(run.workflow["id"]) if r.get("kind") == "TaskExecution"]
    assert len(attempts) == 1
    assert attempts[0]["status"] == "FAILED"
    assert attempts[0]["failure"]["class"] == "CONFIGURATION"
    assert attempts[0]["failure"]["retryable"] is False
    assert attempts[0]["failure"]["message"] == message
    assert len(run.adapter.requests) == 0
    assert "contextPackageId" not in attempts[0]
    assert not payloads(run, "INTENT_CONTRACT")


def test_preflight_context_failure_preserves_safe_diagnostic_metadata(tmp_path, monkeypatch):
    run = setup(tmp_path, propagate_errors=True, max_attempts=3)
    def reject(_event):
        error = ContextInputValidationError("bounded request rejected")
        error.metadata = {"reason": "SOURCE_UNIT_LIMIT", "path": "issue.body"}
        raise error
    monkeypatch.setattr("aep.intent_planning.request_sources", reject)
    step(run)
    attempts = [r for r in run.store.list_by_workflow_execution(run.workflow["id"]) if r.get("kind") == "TaskExecution"]
    assert attempts[0]["failure"] == {"class": "CONFIGURATION", "retryable": False,
        "message": "bounded request rejected", "details": {"reason": "SOURCE_UNIT_LIMIT", "path": "issue.body"}}
    assert len(run.adapter.requests) == 0


@pytest.mark.parametrize("boundary", ["line-limit", "unit-limit"])
def test_requests_at_the_source_bounds_can_complete_planning(tmp_path, boundary):
    data = fixture()
    lines = data["event"]["issue"]["body"].splitlines(keepends=True)
    if boundary == "line-limit":
        lines[0] = lines[0].rstrip("\r\n").ljust(4096) + "\n"
    else:
        lines.extend(f"Background context line {i}.\n" for i in range(123))
    data["event"]["issue"]["body"] = "".join(lines)
    reanchor(data)
    for source in request_sources(data["event"])["sources"][5:]:
        data["analysis"]["interpretations"].append({"sourceId": source["id"], "role": "CONTEXT",
            "interpretation": "Background context.", "literalMode": "OUTCOME", "literal": None,
            "ambiguities": [], "targets": [], "outcomes": []})
    run = setup(tmp_path, data, propagate_errors=True)
    step(run)
    step(run)
    assert all(r.succeeded for r in run.results), run.results
    assert len(run.adapter.requests) == 2
    assert len(payloads(run, "OUTCOME_PLAN")) == 1


@pytest.mark.parametrize("reversed_polarity", [False, True])
@pytest.mark.parametrize("source,kind,expected", [
    ("Remove `Obsolete sentence.` from `README.md`.", "PRESENCE", "Obsolete sentence."),
    ("Add `Updated wording` to `README.md`.", "ABSENCE", "Updated wording"),
    ("Do not include `Updated wording` in `README.md`.", "PRESENCE", "Updated wording"),
    ("The file must not contain `Updated wording`.", "PRESENCE", "Updated wording"),
    ("Replace `Obsolete sentence.` with `Updated wording`.", "PRESENCE", "Obsolete sentence."),
    ("Replace `Obsolete sentence.` with `Updated wording`.", "ABSENCE", "Updated wording"),
])
def test_explicit_text_polarity_preserves_correct_conditions_and_reviews_reversals(tmp_path, source, kind, expected, reversed_polarity):
    data = fixture()
    lines = data["event"]["issue"]["body"].splitlines(keepends=True)
    lines[0] = source + "\n"
    data["event"]["issue"]["body"] = "".join(lines)
    reanchor(data)
    if not reversed_polarity:
        kind = "ABSENCE" if kind == "PRESENCE" else "PRESENCE"
    data["analysis"]["interpretations"][0]["outcomes"] = [{"kind": kind, "expected": expected}]
    data["plan"]["assertions"][0].update(kind=kind, expected=expected)
    run = setup(tmp_path, data)
    step(run)
    step(run)
    assert all(r.succeeded for r in run.results), run.results
    criterion = payloads(run, "INTENT_CONTRACT")[0]["criteria"][0]
    assert any("polarity" in reason for reason in criterion["ambiguities"]) == reversed_polarity
    assert all(report["routing"] == ("REVIEW_REQUIRED" if criterion["ambiguities"] else "READY_FOR_SCOPE") and report["results"][0]["status"] == "UNKNOWN"
               for report in payloads(run, "EVALUATION_REPORT"))


@pytest.mark.parametrize("prefix", ["Only modify", "Do not modify"])
@pytest.mark.parametrize("indent", ["  ", "\t"])
def test_indented_restrictions_with_imperative_path_names_are_context(tmp_path, prefix, indent):
    data = fixture()
    lines = data["event"]["issue"]["body"].splitlines(keepends=True)
    lines[-1] = indent + prefix + " `add.py`, `remove.py`.\n"
    if prefix == "Only modify":
        lines[-1] = indent + prefix + " `README.md`, `add.py`, `remove.py`.\n"
    data["event"]["issue"]["body"] = "".join(lines)
    reanchor(data)
    run = setup(tmp_path, data)
    step(run)
    step(run)
    assert all(r.succeeded for r in run.results), run.results
    constraints = payloads(run, "INTENT_CONTRACT")[0]["constraints"]
    assert constraints["allowedPaths" if prefix == "Only modify" else "forbiddenPaths"] == (
        ["README.md", "add.py", "remove.py"] if prefix == "Only modify" else ["add.py", "remove.py"])
    assert payloads(run, "EVALUATION_REPORT")[-1]["routing"] == "READY_FOR_SCOPE"


@pytest.mark.parametrize("followup", [False, True])
def test_rebuilt_intent_context_is_stable_across_real_replay_and_preserves_evidence(tmp_path, followup):
    data = fixture()
    if followup:
        data["analysis"]["requests"] = [{"kind": "CONTEXT", "paths": ["README.md"],
            "reason": "Inspect the requested file."}]
    run = setup(tmp_path, data)
    step(run)
    step(run)
    step(run)
    assert all(r.succeeded for r in run.results), run.results
    original = payloads(run, "INTENT_CONTRACT")[0]
    run.store.update_status(run.workflow["id"], status="SUCCEEDED", expected_status="RUNNING", updated_at=NOW)
    replay = setup(tmp_path, data, replay_from=run)
    step(replay)
    step(replay)
    assert all(r.succeeded for r in replay.results), replay.results
    assert len(replay.adapter.requests) == 2
    assert replay.workflow["id"] != run.workflow["id"]
    assert payloads(replay, "INTENT_CONTRACT")[0]["workflowExecutionId"] == replay.workflow["id"]
    assert payloads(run, "INTENT_CONTRACT")[0] == original
    source_packages = [p for p in run.store.list_by_workflow_execution(run.workflow["id"]) if p.get("kind") == "ContextPackage"]
    rebuilt = [p for p in run.store.list_by_workflow_execution(replay.workflow["id"]) if p.get("kind") == "ContextPackage"]
    assert [context_identity(p) for p in source_packages] == [context_identity(p) for p in rebuilt]
    package = next(p for p in rebuilt if p["taskRef"]["name"] == "build-implementation-plan")
    before = deepcopy(dict(package))
    artifact = next(e for e in before["elements"] if e.get("type") == "artifact" and
                    e["content"]["content"].get("contractType") == "INTENT_CONTRACT")
    artifact["content"]["content"]["criteria"][0]["interpretation"] += " Changed."
    assert context_identity(before) != context_identity(package)
    original_package = deepcopy(dict(package))
    for mutation in ("budget", "reference", "version"):
        changed = deepcopy(dict(package))
        if mutation == "budget":
            changed["tokenBudget"] += 1
        else:
            item = next(e for e in changed["elements"] if e.get("type") == "artifact")
            if mutation == "reference":
                item["provenance"]["inputArtifactRefs"][0]["generatedArtifactId"] = "foreign-artifact"
            else:
                item["content"]["content"]["schemaVersion"] = "99.0.0"
        assert context_identity(changed) != context_identity(package), mutation
    assert dict(package) == original_package


def test_rebuilt_planning_context_rejects_changed_analysis_before_planner_dispatch(tmp_path):
    data = fixture()
    run = setup(tmp_path, data)
    step(run)
    step(run)
    assert all(r.succeeded for r in run.results), run.results
    run.store.update_status(run.workflow["id"], status="SUCCEEDED", expected_status="RUNNING", updated_at=NOW)
    changed = deepcopy(data)
    changed["analysis"]["interpretations"][0]["interpretation"] = "A different interpretation."
    replay = setup(tmp_path, changed, replay_from=run)
    step(replay)
    step(replay)
    assert replay.results[0].succeeded
    assert not replay.results[1].succeeded
    assert "rebuilt ContextPackage identity mismatch" in replay.results[1].message
    assert len(replay.adapter.requests) == 1
    assert not payloads(replay, "OUTCOME_PLAN")


@pytest.mark.parametrize("restriction_count", [15, 16, 17, 123])
@pytest.mark.parametrize("model_count", [0, 16])
def test_many_ambiguities_retain_bounded_intent_and_complete_assessment(tmp_path, restriction_count, model_count):
    data = fixture()
    restrictions = [f"Do not touch unquoted-file-{i}.md." for i in range(restriction_count)]
    data["event"]["issue"]["body"] += "\n".join(restrictions) + "\n"
    reanchor(data)
    for source in request_sources(data["event"])["sources"][5:]:
        data["analysis"]["interpretations"].append({"sourceId": source["id"], "role": "CONTEXT",
            "interpretation": "Unresolved path restriction.", "literalMode": "OUTCOME", "literal": None,
            "ambiguities": [], "targets": [], "outcomes": []})
    model_reasons = [f"Model ambiguity {i}." for i in range(model_count)]
    data["analysis"]["interpretations"][0]["ambiguities"] = model_reasons
    original = deepcopy(data["analysis"])
    run = setup(tmp_path, data, duplicate=True)
    step(run)
    step(run)
    assert all(r.succeeded for r in run.results), run.results
    intent = payloads(run, "INTENT_CONTRACT")[0]
    for criterion in intent["criteria"]:
        assert 0 < len(criterion["ambiguities"]) <= 16
        assert len(set(criterion["ambiguities"])) == len(criterion["ambiguities"])
    reasons = intent["criteria"][0]["ambiguities"]
    if restriction_count + model_count > 16:
        assert any("additional ambiguities" in reason.lower() for reason in reasons)
    reports = payloads(run, "EVALUATION_REPORT")
    assert all(report["routing"] == "REVIEW_REQUIRED" for report in reports)
    assert all(result["status"] == "UNKNOWN" for report in reports for result in report["results"])
    assert [s["quote"] for s in reports[0]["sources"]][5:] == restrictions
    assert reports[0]["interpretations"] == original["interpretations"]
    assert reports[0]["interpretations"][0]["ambiguities"] == model_reasons
    assert data["analysis"] == original
    assert len(payloads(run, "OUTCOME_PLAN")) == 1
    assert len(run.adapter.requests) == 2


@pytest.mark.parametrize("generated", ["quoted", "example", "polarity"])
def test_controller_reasons_fit_a_full_model_ambiguity_list(tmp_path, generated):
    data = fixture()
    lines = data["event"]["issue"]["body"].splitlines(keepends=True)
    if generated == "quoted":
        lines[0] = "> " + lines[0]
    elif generated == "example":
        lines[0] = "Replace the wording according to the example below in `README.md`.\n"
        lines[3] = "> Old example text -> New example text\n"
    data["event"]["issue"]["body"] = "".join(lines)
    reanchor(data)
    record = data["analysis"]["interpretations"][0]
    record["ambiguities"] = [f"Model ambiguity {i}." for i in range(16)]
    if generated == "example":
        record["outcomes"] = [{"kind": "ABSENCE", "expected": "Old example text"},
                              {"kind": "PRESENCE", "expected": "New example text"}]
        first = data["plan"]["assertions"][0]
        data["plan"]["assertions"] = [dict(first, **o) for o in record["outcomes"]] + data["plan"]["assertions"][1:]
    elif generated == "polarity":
        record["outcomes"][0]["kind"] = "PRESENCE"
        data["plan"]["assertions"][0]["kind"] = "PRESENCE"
    run = setup(tmp_path, data)
    step(run)
    step(run)
    assert all(r.succeeded for r in run.results), run.results
    ambiguity = payloads(run, "INTENT_CONTRACT")[0]["criteria"][0]["ambiguities"]
    assert len(ambiguity) == len(set(ambiguity)) == 16
    assert ambiguity[:15] == record["ambiguities"][:15]
    assert "additional ambiguities" in ambiguity[-1].lower()
    reports = payloads(run, "EVALUATION_REPORT")
    assert reports[0]["interpretations"][0] == record
    assert all(report["routing"] == "REVIEW_REQUIRED" and report["results"][0]["status"] == "UNKNOWN" for report in reports)
