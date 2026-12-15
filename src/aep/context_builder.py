"""Deterministic, provenance-complete ContextPackage construction."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from copy import deepcopy
from functools import cache
from hashlib import sha256
import json
from math import ceil
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
from types import MappingProxyType
from typing import Any, Final, Protocol

from jsonschema import Draft202012Validator, FormatChecker
from referencing import Registry, Resource as SchemaResource
from referencing.jsonschema import DRAFT202012

from aep.context_identity import context_identity
from aep.generated_artifact_store import GeneratedArtifactStore
from aep.observability import StructuredLifecycleLogger, propagation_fields
from aep.repository_knowledge import (
    CandidateFileQuery,
    DependencyManifestQuery,
    DocumentationQuery,
    FileQuery,
    KnowledgeResult,
    RepositoryKnowledgeProvider,
    TestHintQuery,
)
from aep.resource_loader import Resource
from aep.runtime_store import RuntimeObjectStore


JsonMapping = Mapping[str, Any]


class RepositoryPlanningEvidenceReader(Protocol):
    def inspect(self, path: str, revision: str, *, max_bytes: int,
                strategy: str, status_scan_bytes: int) -> Any: ...

    def verify_absent(self, path: str, revision: str) -> bool: ...

SUPPORTED_CONTEXT: Final = frozenset(
    {
        "task",
        "event",
        "issue",
        "repository-inventory",
        "candidate-files",
        "python-definitions",
        "repository-relationships",
        "planning-evidence",
        "editable-targets",
        "documentation",
        "dependency-manifests",
        "test-hints",
        "knowledge",
        "policies",
        "prior-artifacts",
        "intent-request",
        "intent-grounding",
    }
)
MAX_INPUT_CONTEXT_TOKENS: Final = 1_000_000
REPOSITORY_INVENTORY_LIMIT: Final = 20
CANDIDATE_FILE_LIMIT: Final = 20
DOCUMENTATION_LIMIT: Final = 8
KNOWLEDGE_SOURCE_LIMIT: Final = 8
DEFAULT_PLANNING_FILE_CEILING: Final = 256 * 1024
DEFAULT_PLANNING_TOTAL_CEILING: Final = 1024 * 1024
DEFAULT_STATUS_SCAN_CEILING: Final = 64 * 1024


class ContextBuilderError(Exception):
    """Base class for ContextPackage construction failures."""


class ContextInputValidationError(ContextBuilderError):
    """Raised when build inputs violate their declared relationships."""


class RequiredContextError(ContextBuilderError):
    """Raised when mandatory context cannot be resolved."""


class ContextBudgetExceededError(ContextBuilderError):
    """Raised when mandatory context alone exceeds the token budget."""


class ContextPackageValidationError(ContextBuilderError):
    """Raised when constructed output violates the runtime schema."""


class ImmutableContextPackageError(ContextBuilderError):
    """Raised when a TaskExecution's published package would be replaced."""


class ContextBuilder:
    """Build immutable ContextPackages without repository or model access."""

    def __init__(
        self,
        *,
        repository_knowledge: RepositoryKnowledgeProvider,
        artifact_store: GeneratedArtifactStore,
        runtime_store: RuntimeObjectStore | None = None,
        lifecycle_logger: StructuredLifecycleLogger | None = None,
        repository_file_reader: RepositoryPlanningEvidenceReader | None = None,
        reused_contexts: Mapping[tuple[str, str, str], JsonMapping] | None = None,
        expected_context_identities: Mapping[tuple[str, str, str], str] | None = None,
        require_reused_context: bool = False,
        require_expected_context_identity: bool = False,
        hybrid_retriever=None,
    ) -> None:
        if not isinstance(repository_knowledge, RepositoryKnowledgeProvider):
            raise TypeError("repository_knowledge must implement RepositoryKnowledgeProvider")
        if not isinstance(artifact_store, GeneratedArtifactStore):
            raise TypeError("artifact_store must implement GeneratedArtifactStore")
        self._repository_knowledge = repository_knowledge
        self._artifact_store = artifact_store
        self._runtime_store = runtime_store
        self._lifecycle_logger = lifecycle_logger
        if repository_file_reader is not None and not all(callable(
            getattr(repository_file_reader, method, None)
        ) for method in ("inspect", "verify_absent")):
            raise TypeError(
                "repository_file_reader must implement inspect and verify_absent"
            )
        self._repository_file_reader = repository_file_reader
        self._reused_contexts = dict(reused_contexts or {})
        self._expected_context_identities = dict(expected_context_identities or {})
        self._require_reused_context = require_reused_context
        self._require_expected_context_identity = require_expected_context_identity
        self._hybrid_retriever = hybrid_retriever

    def build(
        self,
        *,
        task: Resource | JsonMapping,
        task_execution: JsonMapping,
        workflow_execution: JsonMapping,
        event: JsonMapping | None,
        knowledge_bases: Sequence[Resource | JsonMapping] = (),
        policies: Sequence[Resource | JsonMapping] = (),
        prior_task_execution_ids: Sequence[str] = (),
        editable_targets: Sequence[JsonMapping] = (),
        intent_target_requests: Sequence[JsonMapping] = (),
        optional_context: Sequence[str] | None = None,
        token_budget: int | None = None,
        created_at: str,
    ) -> JsonMapping:
        """Construct and optionally persist one immutable ContextPackage."""
        task_data = _resource_data(task, expected_kind="Task")
        knowledge_data = tuple(
            _resource_data(item, expected_kind="KnowledgeBase")
            for item in knowledge_bases
        )
        policy_data = tuple(
            _resource_data(item, expected_kind="Policy") for item in policies
        )
        _validate_bound_resources(
            task_data, "knowledgeBases", knowledge_data, expected_kind="KnowledgeBase"
        )
        _validate_bound_resources(
            task_data, "policies", policy_data, expected_kind="Policy"
        )
        required = _context_names(
            task_data.get("spec", {}).get("requiredContext", ()),
            field="task.spec.requiredContext",
        )
        task_spec = task_data.get("spec", {})
        declared_optional = task_spec.get("optionalContext", ())
        optional = _context_names(
            declared_optional if optional_context is None else optional_context,
            field=(
                "task.spec.optionalContext"
                if optional_context is None
                else "optional_context"
            ),
        )
        if optional_context is not None and "optionalContext" in task_spec:
            configured = _context_names(
                declared_optional, field="task.spec.optionalContext"
            )
            if optional != configured:
                raise ContextInputValidationError(
                    "optional_context does not match Task.spec.optionalContext"
                )
        configured_budget = task_spec.get("inputContextTokenBudget")
        if token_budget is None:
            token_budget = configured_budget
        elif configured_budget is not None and token_budget != configured_budget:
            raise ContextInputValidationError(
                "token_budget does not match Task.spec.inputContextTokenBudget"
            )
        if required.intersection(optional):
            overlap = sorted(required.intersection(optional))
            raise ContextInputValidationError(
                f"context cannot be both required and optional: {overlap!r}"
            )
        if "hybridRetrieval" in task_spec and "candidate-files" not in required | optional:
            raise ContextInputValidationError("hybridRetrieval requires candidate-files context")
        _validate_inputs(
            task_data=task_data,
            task_execution=task_execution,
            workflow_execution=workflow_execution,
            event=event,
            required_context=required,
            prior_task_execution_ids=prior_task_execution_ids,
            token_budget=token_budget,
            created_at=created_at,
        )

        task_ref = _resource_ref(task_data)
        repository_revision = workflow_execution["repositoryRevision"]
        task_execution_id = task_execution["id"]
        if "hybridRetrieval" in task_spec and self._runtime_store is not None:
            published = [p for p in self._runtime_store.list_by_task_execution(task_execution_id)
                         if p.get("kind") == "ContextPackage"]
            if published:
                prior = _json_copy(published[0])
                tasks = [e.get("content") for e in prior["elements"] if e["type"] == "task"]
                events = [e.get("content") for e in prior["elements"] if e["type"] == "event"]
                if (prior["taskRef"] != task_ref or prior["repositoryRevision"] != repository_revision
                        or prior["tokenBudget"] != token_budget or task_data not in tasks
                        or event is not None and _json_copy(event) not in events):
                    raise ImmutableContextPackageError("HYBRID_REPLAY_INPUT_MISMATCH")
                _validate_context_package(prior)
                return _freeze(prior)
            if task_execution.get("contextPackageId"):
                raise RequiredContextError("HYBRID_REPLAY_RESULTS_UNAVAILABLE")
        correlation = propagation_fields(
            workflow_execution, task_execution_id=task_execution_id
        )
        trace_id = correlation["traceId"]
        workflow_execution_id = correlation["workflowExecutionId"]
        task_key = (
            str(task_ref["kind"]), str(task_ref["name"]), str(task_ref["version"]),
        )
        reused = self._reused_contexts.get(task_key)
        if reused is not None:
            historical_package = _json_copy(reused)
            if (
                historical_package.get("kind") != "ContextPackage"
                or historical_package.get("taskRef") != task_ref
                or historical_package.get("repositoryRevision") != repository_revision
            ):
                raise ContextInputValidationError(
                    "reused ContextPackage does not match the replay Task or repository revision"
                )
            event_elements = [
                element for element in historical_package.get("elements", ())
                if isinstance(element, Mapping) and element.get("type") == "event"
            ]
            if event is not None and "event" in required.union(optional) and (
                len(event_elements) != 1
                or event_elements[0].get("content") != _json_copy(event)
            ):
                raise ContextInputValidationError(
                    "reused ContextPackage does not contain the replay's historical Event"
                )
            _validate_context_package(historical_package)
            return _freeze(historical_package)
        if self._require_reused_context:
            raise ContextInputValidationError(
                f"historical ContextPackage is unavailable for replay Task {task_ref['name']}"
            )
        if self._require_expected_context_identity and task_key not in self._expected_context_identities:
            raise ContextInputValidationError(
                f"historical ContextPackage identity is unavailable for replay Task {task_ref['name']}"
            )
        base_provenance = {
            "actor": "context-builder",
            "workflowExecutionId": workflow_execution_id,
            "taskExecutionId": task_execution_id,
            "repositoryRevision": repository_revision,
            "resourceRefs": [task_ref],
        }
        knowledge_graph_version = workflow_execution.get("knowledgeGraphVersion")
        if knowledge_graph_version is not None:
            base_provenance["knowledgeGraphVersion"] = knowledge_graph_version

        mandatory: list[tuple[str, dict[str, Any]]] = []
        optional_candidates: list[tuple[str, dict[str, Any]]] = []
        mandatory.append(("task", _resource_element("task", task_data, task_ref)))
        if "intent-request" in required | optional:
            from aep.intent_grounding import request_sources
            mandatory.append(("intent-request", {"type": "repository",
                "content": {"intentRequest": request_sources(event)},
                "provenance": _json_copy(base_provenance)}))
        if "intent-grounding" in required | optional:
            from aep.intent_grounding import materialize_grounding
            evidence = materialize_grounding(
                self._repository_knowledge, self._repository_file_reader,
                repository_revision, knowledge_graph_version,
                task_spec["intentPlanning"], intent_target_requests)
            mandatory.append(("intent-grounding", {"type": "repository",
                "content": {"intentGrounding": evidence},
                "provenance": _json_copy(base_provenance)}))
        if "editable-targets" in required or "editable-targets" in optional:
            if not editable_targets:
                raise RequiredContextError("editable-targets requires every planned file preimage")
            target = mandatory if "editable-targets" in required else optional_candidates
            seen_targets: set[str] = set()
            for editable in sorted(
                editable_targets,
                key=lambda item: (str(item.get("path", "")).casefold(), str(item.get("path", ""))),
            ):
                path = editable.get("path")
                content = editable.get("content")
                digest = editable.get("preimageSha256")
                exists = editable.get("exists")
                if not isinstance(path, str) or not path or path in seen_targets:
                    raise RequiredContextError("editable targets must have unique non-empty paths")
                if not isinstance(content, str):
                    raise RequiredContextError(f"editable target {path!r} is not UTF-8 text")
                encoded = content.encode("utf-8")
                actual = sha256(encoded).hexdigest()
                if not isinstance(exists, bool):
                    raise RequiredContextError(f"editable target {path!r} must declare existence")
                if not exists and content:
                    raise RequiredContextError(f"absent editable target {path!r} must have an empty preimage")
                if digest != actual:
                    raise RequiredContextError(f"editable target {path!r} preimage digest is stale")
                if editable.get("repositoryRevision") != repository_revision:
                    raise RequiredContextError(f"editable target {path!r} revision is stale")
                seen_targets.add(path)
                target.append(("editable-targets", {
                    "type": "editable-target",
                    "content": {
                        "path": path,
                        "exists": exists,
                        "preimageState": "PRESENT" if exists else "ABSENT",
                        "content": content,
                        "contentAddress": f"sha256:{actual}",
                        "preimageSha256": actual,
                        "byteCount": len(encoded),
                        "tokenEstimate": max(1, ceil(len(encoded) / 4)),
                    },
                    "provenance": _json_copy(editable.get("provenance", {})),
                }))
        if event is not None:
            mandatory.append(
                (
                    "event",
                    {
                        "type": "event",
                        "content": _json_copy(event),
                        "provenance": {
                            "actor": "event-normalizer",
                            "repositoryRevision": repository_revision,
                            "resourceRefs": _event_refs(workflow_execution),
                        },
                    },
                )
            )

        terms = _search_terms(task_data, event)
        relationship_report = None
        relationship_elements = []
        if "repository-relationships" in required | optional:
            from aep.relationship_context import prepare_relationship_context
            relationship_elements, relationship_report = prepare_relationship_context(
                self._repository_knowledge, self._repository_file_reader,
                task_spec.get("relationshipRetrieval"), event, repository_revision,
                knowledge_graph_version, task_ref,
                lambda e: _with_token_metadata(_with_selection_reason(e, "repository-relationships"))["tokenCount"])
            if not relationship_elements and "repository-relationships" in required:
                raise RequiredContextError("repository-relationships requires complete source evidence")
        definition_report = None
        if "python-definitions" in required | optional:
            target = mandatory if "python-definitions" in required else optional_candidates
            definition_elements = self._definition_context(
                task_spec, event, repository_revision, knowledge_graph_version)
            definition_report = definition_elements[0]["content"]["definitionRetrieval"]
            target.extend(("python-definitions", element) for element in definition_elements)
        requested_repository = sorted(
            (required | optional)
            & {
                "repository-inventory",
                "candidate-files",
                "documentation",
                "dependency-manifests",
                "test-hints",
            }
        )
        repository_results: dict[str, tuple[KnowledgeResult, ...]] = {}
        for name in requested_repository:
            if name == "candidate-files" and "hybridRetrieval" in task_spec:
                if self._hybrid_retriever is None:
                    raise RequiredContextError("HYBRID_RETRIEVER_UNAVAILABLE")
                report = self._hybrid_retriever.retrieve(knowledge=self._repository_knowledge,
                    task=task_data, event=event, workflow=workflow_execution,
                    execution=task_execution, terms=terms)
                target = mandatory if name in required else optional_candidates
                for candidate in report["candidates"]:
                    target.append((name, {"type": "repository", "content": {
                        "source": {k: candidate[k] for k in ("path", "startLine", "endLine")},
                        "hybridCandidate": candidate}, "provenance": _json_copy(base_provenance)}))
                summary = {k: report[k] for k in (
                        "taskRef", "revision", "snapshot", "policy", "queryDigest", "termsDigest",
                        "derivationVersion", "indexBinding", "queryVectorDigest", "mode", "degradedReason",
                        "status", "outcome") if k in report}
                counts = {}
                for outcome in report.get("outcomes", ()):
                    reason = outcome.get("reason")
                    if reason not in {"SELECTED", "CANDIDATE_LIMIT", "SOURCE_LIMIT", "BYTE_LIMIT", "TOKEN_LIMIT"}:
                        reason = "OTHER"
                    counts[reason] = counts.get(reason, 0) + 1
                summary["outcomeCounts"] = counts
                mandatory.append(("task", {"type": "repository", "content": {
                    "hybridRetrieval": summary},
                    "provenance": _json_copy(base_provenance)}))
                continue
            if name == "planning-evidence":
                continue
            results = self._query_repository(name, terms)
            repository_results[name] = results
            _require_result_binding(
                results, repository_revision, knowledge_graph_version
            )
            target = mandatory if name in required else optional_candidates
            for result in results:
                target.append((name, _knowledge_element("repository", result)))

        if "planning-evidence" in required or "planning-evidence" in optional:
            if self._repository_file_reader is None:
                raise RequiredContextError("planning-evidence requires a revision-bound repository reader")
            from aep.planning_evidence import evaluate_path_predicates, finalize_planning_evidence
            declarations = self._planning_predicate_declarations(
                task_spec, prior_task_execution_ids
            )
            if isinstance(declarations, (str, bytes)) or not isinstance(declarations, Sequence) or not declarations:
                raise RequiredContextError("planning-evidence requires Task.spec.planningPredicates")
            candidates_by_id: dict[str, KnowledgeResult] = {}
            absent_exact_paths: set[str] = set()
            for declaration in declarations:
                if not isinstance(declaration, Mapping):
                    raise RequiredContextError("planning predicate declarations must be objects")
                declared_path = declaration.get(
                    "path", declaration.get("pathPrefix")
                )
                if not isinstance(declared_path, str) or not _planning_path_is_safe(
                    declared_path
                ):
                    failure = RequiredContextError(
                        "planning-evidence declaration failed closed: UNSAFE_PATH"
                    )
                    failure.metadata = {
                        "reason": "UNSAFE_PATH",
                        "path": _diagnostic_path(str(declared_path)),
                        "declaredMaxBytesHint": declaration.get("maxBytes"),
                        "blobSize": None,
                        "appliedTrustedCeiling": None,
                        "predicateType": None,
                        "inspectionStrategy": None,
                        "evaluationComplete": False,
                    }
                    raise failure
                if "pathPrefix" in declaration and "maxPaths" not in declaration:
                    raise RequiredContextError(
                        "planning-evidence prefix declarations require maxPaths"
                    )
                max_paths = int(declaration.get("maxPaths", 1))
                if isinstance(declaration.get("path"), str):
                    scoped = self._repository_knowledge.lookup_file(
                        FileQuery(path=str(declaration["path"]))
                    )
                    if len(scoped) > 1:
                        raise RequiredContextError(
                            f"planning-evidence exact target {declaration['path']!r} was not unique"
                        )
                    if not scoped:
                        absent_exact_paths.add(str(declaration["path"]))
                else:
                    scoped = self._repository_knowledge.search_candidate_files(
                        CandidateFileQuery(terms=(),
                            path_prefix=str(declaration.get("pathPrefix", "")),
                            limit=max_paths + 1)
                    )
                    if len(scoped) > max_paths:
                        raise RequiredContextError(
                            f"planning-evidence prefix {declaration.get('pathPrefix')!r} exceeds maxPaths"
                        )
                _require_result_binding(scoped, repository_revision, knowledge_graph_version)
                for result in scoped:
                    candidates_by_id[result.id] = result
            candidates = tuple(sorted(candidates_by_id.values(),
                key=lambda item: item.provenance.source.path))
            candidate_sources = [
                (item.provenance.source.path, item.id) for item in candidates
            ] + [
                (path, f"absent:{repository_revision}:{path}")
                for path in absent_exact_paths
                if path not in {item.provenance.source.path for item in candidates}
            ]
            candidate_sources.sort(key=lambda item: (item[0].casefold(), item[0]))
            evidence_target = mandatory if "planning-evidence" in required else optional_candidates
            matched = 0
            seen_paths: set[str] = set()
            for path, source_id in candidate_sources:
                if path in seen_paths:
                    raise RequiredContextError(
                        f"planning-evidence candidate {path!r} is duplicated"
                    )
                predicates = []
                postconditions = []
                reasons = []
                evaluator_requirements: list[Mapping[str, Any]] = []
                scoped_declarations: dict[str, dict[str, Any]] = {}
                declared_max_bytes: int | None = None
                for declaration in declarations:
                    if not isinstance(declaration, Mapping):
                        raise RequiredContextError("planning predicate declarations must be objects")
                    exact = declaration.get("path")
                    prefix = declaration.get("pathPrefix")
                    applies = exact == path or (isinstance(prefix, str) and (path == prefix or path.startswith(prefix.rstrip("/") + "/")))
                    if not applies:
                        continue
                    predicate = declaration.get("predicate")
                    postcondition = declaration.get("postcondition")
                    evaluator_requirement = declaration.get("_evaluatorRequirement")
                    if isinstance(evaluator_requirement, Mapping):
                        # Evaluator requirements are not document predicates:
                        # retain their identity without decoding or size-limiting
                        # the named file.
                        evaluator_requirements.append(evaluator_requirement)
                        continue
                    if not isinstance(predicate, Mapping) or not isinstance(postcondition, Mapping):
                        raise RequiredContextError("planning predicates require predicate and postcondition")
                    declared_region = declaration.get("region")
                    if declared_region is not None and not isinstance(
                        declared_region, Mapping
                    ):
                        raise RequiredContextError(
                            f"planning-evidence target {path!r} has malformed region selector"
                        )
                    # A path can have several independently trusted scopes.
                    # In particular, a whole-file criterion is evaluation
                    # evidence, never implicit authority to edit the file.
                    scope_key = json.dumps(declared_region, sort_keys=True, separators=(",", ":"))
                    scope = scoped_declarations.setdefault(scope_key, {
                        "region": declared_region, "predicates": [],
                        "postconditions": [], "reasons": [], "criterionBindings": [],
                    })
                    scope["predicates"].append(dict(predicate))
                    scope["postconditions"].append(dict(postcondition))
                    selection_reason = str(declaration.get(
                        "selectionReason", "TASK_DECLARED_PREDICATE"
                    ))
                    scope["reasons"].append(selection_reason)
                    criterion_id = declaration.get("criterionId")
                    # Preserve a positional placeholder for every predicate.
                    # Direct Task declarations predate criterion IDs, and a
                    # mixed scope must not shift a later bound predicate onto
                    # a legacy result during reconciliation.
                    scope["criterionBindings"].append(
                        None if not isinstance(criterion_id, str) or not criterion_id else {
                            "criterionId": criterion_id,
                            "predicate": dict(predicate),
                            "postcondition": dict(postcondition),
                            "selectionReason": selection_reason,
                        }
                    )
                    hint = declaration.get("maxBytes")
                    if hint is not None:
                        hint = int(hint)
                        declared_max_bytes = hint if declared_max_bytes is None else min(declared_max_bytes, hint)
                for requirement in evaluator_requirements:
                    requirement_id = str(requirement["requirementId"])
                    criterion = str(requirement["criterion"])
                    criterion_id = str(requirement["criterionId"])
                    selection_reason = str(requirement["selectionReason"])
                    record = {
                        "path": path,
                        "repositoryRevision": repository_revision,
                        "preimageSha256": sha256(
                            f"evaluator:{repository_revision}:{path}".encode("utf-8")
                        ).hexdigest(),
                        "sourceProvenance": {
                            "sourceId": f"evaluator-requirement:{repository_revision}:{path}",
                            "repositoryRevision": repository_revision,
                        },
                        "inspection": {
                            "region": None, "inspectionStrategy": "EVALUATOR_REQUIREMENT",
                            "inspectedBytes": 0, "blobSize": None,
                        },
                        "predicateResults": [{
                            "kind": "EVALUATOR_REQUIREMENT", "value": requirement_id,
                            "result": "EVALUATOR_OWNED",
                        }],
                        "scopeClass": "WHOLE_FILE_EVALUATOR",
                        "authorizationRole": "EVALUATOR_ONLY",
                        "owningEvaluator": requirement["owner"],
                        "requirementId": requirement_id,
                        "criterionId": criterion_id,
                        "criterion": criterion,
                    }
                    record = finalize_planning_evidence(
                        record,
                        postconditions=[{
                            "kind": "EVALUATOR_REQUIREMENT", "value": requirement_id,
                        }],
                        selection_reasons=[selection_reason],
                        postcondition_results=[{
                            "kind": "EVALUATOR_REQUIREMENT", "value": requirement_id,
                            "result": "EVALUATOR_OWNED",
                        }],
                    )
                    evidence_target.append(("planning-evidence", {
                        "type": "planning-evidence", "content": record,
                        "provenance": {"actor": "context-builder", "repositoryRevision": repository_revision,
                            "knowledgeGraphVersion": knowledge_graph_version,
                            "resourceRefs": [task_ref]},
                    }))
                    matched += 1
                if not scoped_declarations:
                    continue
                inspection = task_spec.get("planningEvidenceInspection")
                if not isinstance(inspection, Mapping) or not all(
                    key in inspection for key in (
                        "maxFileBytes", "maxTotalBytes", "statusFieldScanBytes"
                    )
                ):
                    raise RequiredContextError(
                        "planning-evidence requires explicit Task inspection limits"
                    )
                trusted_ceiling = int(inspection["maxFileBytes"])
                total_ceiling = int(inspection["maxTotalBytes"])
                status_ceiling = int(inspection["statusFieldScanBytes"])
                all_predicates = [item for scope in scoped_declarations.values() for item in scope["predicates"]]
                all_postconditions = [item for scope in scoped_declarations.values() for item in scope["postconditions"]]
                kinds = {str(item.get("kind")) for item in (*all_predicates, *all_postconditions)}
                # Mixed scopes need the complete immutable blob.  Retain the
                # bounded status-field fast path for a sole whole-file status
                # declaration.
                only_scope = next(iter(scoped_declarations.values())) if len(scoped_declarations) == 1 else None
                strategy = (
                    "STRUCTURED_STATUS_FIELD_SCAN"
                    if only_scope is not None and only_scope["region"] is None
                    and kinds <= {"STATUS_EQUALS"} else "COMPLETE_BLOB_SCAN"
                )
                applied_ceiling = trusted_ceiling
                # A blob is read once even when it yields several scope
                # records. Charge the inspection budget once per path/blob.
                inspected_sources: dict[tuple[str, str], int] = {}
                for kind, element in evidence_target:
                    if kind != "planning-evidence":
                        continue
                    evidence = element.get("content", {})
                    provenance = evidence.get("sourceProvenance", {})
                    key = (str(evidence.get("path", "")), str(provenance.get("sourceId", "")))
                    inspected_sources[key] = max(
                        inspected_sources.get(key, 0),
                        int(evidence.get("inspection", {}).get("inspectedBytes", 0)),
                    )
                inspected_so_far = sum(inspected_sources.values())
                applied_ceiling = min(applied_ceiling, total_ceiling - inspected_so_far)
                if applied_ceiling <= 0:
                    failure = RequiredContextError(
                        f"planning-evidence target {path!r} failed closed: AGGREGATE_SIZE_LIMIT_EXCEEDED"
                    )
                    failure.metadata = {
                        "reason": "AGGREGATE_SIZE_LIMIT_EXCEEDED",
                        "path": _diagnostic_path(path),
                        "declaredMaxBytesHint": declared_max_bytes,
                        "blobSize": None, "appliedTrustedCeiling": total_ceiling,
                        "predicateType": "+".join(sorted(kinds)),
                        "inspectionStrategy": strategy,
                        "evaluationComplete": False,
                    }
                    raise failure
                try:
                    if path in absent_exact_paths:
                        confirmed_absent = self._repository_file_reader.verify_absent(
                            path, repository_revision
                        )
                    else:
                        confirmed_absent = False
                    if confirmed_absent:
                        content = ""
                        blob_size, blob_digest, inspected_bytes, status_fields = (
                            0, sha256(b"").hexdigest(), 0, ()
                        )
                    else:
                        inspected = self._repository_file_reader.inspect(
                            path, repository_revision, max_bytes=applied_ceiling,
                            strategy=strategy, status_scan_bytes=status_ceiling,
                        )
                        content = inspected.content
                        blob_size, blob_digest = inspected.blob_size, inspected.blob_sha256
                        inspected_bytes, status_fields = inspected.inspected_bytes, inspected.status_fields
                        if source_id.startswith("absent:"):
                            source_id = (
                                f"git-blob:{repository_revision}:{path}:{blob_digest}"
                            )
                    scope_records = []
                    for scope in scoped_declarations.values():
                        scope_region = scope["region"]
                        scope_kinds = {str(item.get("kind")) for item in (*scope["predicates"], *scope["postconditions"])}
                        scope_strategy = (
                            "STRUCTURED_STATUS_FIELD_SCAN"
                            if scope_region is None and scope_kinds <= {"STATUS_EQUALS"}
                            and len(scoped_declarations) == 1 else "COMPLETE_BLOB_SCAN"
                        )
                        record = evaluate_path_predicates(path=path, content=content,
                            repository_revision=repository_revision, predicates=scope["predicates"],
                            source_id=source_id, max_bytes=applied_ceiling,
                            blob_size=blob_size, blob_sha256=blob_digest,
                            declared_max_bytes=declared_max_bytes,
                            inspection_strategy=scope_strategy,
                            status_fields=(status_fields if scope_strategy == "STRUCTURED_STATUS_FIELD_SCAN" else None),
                            inspected_bytes=inspected_bytes, status_scan_bytes=status_ceiling,
                            region=scope_region)
                        postcondition_record = evaluate_path_predicates(
                            path=path, content=content, repository_revision=repository_revision,
                            predicates=scope["postconditions"], source_id=source_id,
                            max_bytes=applied_ceiling, blob_size=blob_size, blob_sha256=blob_digest,
                            declared_max_bytes=declared_max_bytes, inspection_strategy=scope_strategy,
                            status_fields=(status_fields if scope_strategy == "STRUCTURED_STATUS_FIELD_SCAN" else None),
                            inspected_bytes=inspected_bytes, status_scan_bytes=status_ceiling, region=scope_region)
                        bindings = []
                        for binding, predicate_result, postcondition_result in zip(
                            scope["criterionBindings"],
                            record["predicateResults"],
                            postcondition_record["predicateResults"],
                        ):
                            if binding is None:
                                continue
                            bindings.append({
                                **binding,
                                "predicateResult": predicate_result["result"],
                                "postconditionResult": postcondition_result["result"],
                            })
                        # A direct legacy declaration in this scope has no
                        # criterion identity.  Preserve the entire scope's
                        # conservative legacy result instead of silently
                        # dropping that declaration from criterion accounting.
                        if bindings and len(bindings) == len(scope["criterionBindings"]):
                            record["criterionBindings"] = bindings
                        scope_records.append(finalize_planning_evidence(
                            record, postconditions=scope["postconditions"],
                            selection_reasons=scope["reasons"],
                            postcondition_results=postcondition_record["predicateResults"]))
                        if "evaluatorRequirement" in scope:
                            scope_records[-1]["owningEvaluator"] = scope["evaluatorRequirement"]["owner"]
                            scope_records[-1]["requirementId"] = scope["evaluatorRequirement"]["requirementId"]
                            scope_records[-1]["criterion"] = scope["evaluatorRequirement"]["criterion"]
                except (OSError, UnicodeError, ValueError) as error:
                    reason = getattr(error, "reason", None) or {
                        FileNotFoundError: "TARGET_MISSING", UnicodeDecodeError: "INVALID_UTF8",
                        IsADirectoryError: "NON_REGULAR_FILE",
                    }.get(type(error), type(error).__name__.upper())
                    failure = RequiredContextError(
                        f"planning-evidence target {path!r} failed closed: {reason}"
                    )
                    failure.metadata = {
                        "reason": reason, "path": _diagnostic_path(path),
                        "declaredMaxBytesHint": declared_max_bytes,
                        "blobSize": getattr(error, "metadata", {}).get("blobSize"),
                        "appliedTrustedCeiling": applied_ceiling,
                        "predicateType": "+".join(sorted(kinds)),
                        "inspectionStrategy": strategy,
                        "evaluationComplete": getattr(error, "metadata", {}).get(
                            "evaluationComplete", False
                        ),
                    }
                    raise failure from error
                for record in scope_records:
                    region = record["inspection"]["region"]
                    evaluator_owned = "requirementId" in record or (region is None and any(
                        result.get("result") == "UNSUPPORTED"
                        for result in record.get("predicateResults", ())
                    ))
                    record["scopeClass"] = "WHOLE_FILE_EVALUATOR" if evaluator_owned else "EDITABLE_REGION"
                    record["authorizationRole"] = "EVALUATOR_ONLY" if evaluator_owned else "LOCALIZED_EDIT"
                    record["owningEvaluator"] = (
                        record.get("owningEvaluator", "deterministic-evaluator")
                        if evaluator_owned else None
                    )
                    # The role is part of the trusted selection identity.
                    record = finalize_planning_evidence(
                        record, postconditions=record["postconditions"],
                        selection_reasons=record["selectionReasons"],
                        postcondition_results=record["postconditionResults"],
                    )
                    evidence_target.append(("planning-evidence", {
                        "type": "planning-evidence", "content": record,
                        "provenance": {"actor": "context-builder", "repositoryRevision": repository_revision,
                            "knowledgeGraphVersion": knowledge_graph_version,
                            "resourceRefs": [task_ref]},
                    }))
                seen_paths.add(path)
                matched += 1
            if matched == 0:
                raise RequiredContextError("planning-evidence matched no bounded candidate paths")

        for knowledge_base in sorted(knowledge_data, key=_resource_sort_key):
            ref = _resource_ref(knowledge_base)
            results = self._query_knowledge_base(knowledge_base, terms)
            _require_result_binding(
                results, repository_revision, knowledge_graph_version
            )
            target = optional_candidates if "knowledge" in optional else mandatory
            for result in results:
                target.append(
                    ("knowledge", _knowledge_element("knowledge", result, ref=ref))
                )

        for policy in sorted(policy_data, key=_resource_sort_key):
            ref = _resource_ref(policy)
            target = optional_candidates if "policies" in optional else mandatory
            target.append(("policies", _resource_element("policy", policy, ref)))

        artifact_refs: list[dict[str, str]] = []
        for producer_id in _unique_nonempty(prior_task_execution_ids):
            producer = self._validate_prior_producer(
                producer_id,
                task_execution=task_execution,
                workflow_execution=workflow_execution,
            )
            for metadata in self._artifact_store.list_by_task_execution(producer_id):
                _validate_artifact_binding(
                    metadata,
                    producer=producer,
                    workflow_execution=workflow_execution,
                )
                content = self._artifact_store.get_content(metadata["id"])
                artifact_refs.append(
                    {
                        "generatedArtifactId": metadata["id"],
                        "contentAddress": metadata["contentAddress"],
                    }
                )
                target = (
                    optional_candidates
                    if "prior-artifacts" in optional
                    else mandatory
                )
                target.append(
                    (
                        "prior-artifacts",
                        {
                            "type": "artifact",
                            "content": {
                                "metadata": _json_copy(metadata),
                                "content": _decode_artifact(content, metadata.get("mediaType")),
                            },
                            "provenance": {
                                "actor": "generated-artifact-store",
                                "workflowExecutionId": workflow_execution_id,
                                "taskExecutionId": producer_id,
                                "repositoryRevision": repository_revision,
                                "resourceRefs": [],
                                "inputArtifactRefs": [artifact_refs[-1]],
                            },
                        },
                    )
                )

        resolved_names = {name for name, _ in mandatory + optional_candidates}
        if relationship_report is not None:
            if relationship_elements:
                resolved_names.add("repository-relationships")
            # At least one source is required; the remaining graph neighborhood is optional.
            if "repository-relationships" in required:
                first = None
                for candidate in relationship_elements:
                    trial, _ = _deduplicate_relationship_sources(
                        [*mandatory, ("repository-relationships", candidate)], [])
                    trial, _ = _deduplicate_context_candidates(trial, [])
                    prepared = [(name, _with_token_metadata(e)["tokenCount"]) for name, e in trial]
                    if (sum(tokens for _, tokens in prepared) <= token_budget and
                            sum(tokens for name, tokens in prepared if name == "repository-relationships")
                            <= task_spec["relationshipRetrieval"]["maxTokens"]):
                        first = candidate
                        break
                if first is None:
                    raise ContextBudgetExceededError("required relationship source exceeds context budget")
                mandatory.append(("repository-relationships", first))
                relationship_elements.remove(first)
            optional_candidates.extend(("repository-relationships", e) for e in relationship_elements)
            from aep.relationship_context import summary_element
            optional_candidates.append(("repository-relationships", summary_element(relationship_report)))
            mandatory, optional_candidates = _deduplicate_relationship_sources(mandatory, optional_candidates)
        if "issue" in required and event is not None and "issue" in event:
            resolved_names.add("issue")
        _validate_required_context(
            required,
            resolved_names,
        )

        mandatory, optional_candidates = _deduplicate_context_candidates(
            mandatory, optional_candidates
        )
        prepared_mandatory = [
            (name, _with_token_metadata(element)) for name, element in mandatory
        ]
        mandatory_tokens = sum(element["tokenCount"] for _, element in prepared_mandatory)
        if mandatory_tokens > token_budget:
            raise ContextBudgetExceededError(
                f"mandatory context requires approximately {mandatory_tokens} tokens, "
                f"exceeding budget {token_budget}"
            )

        elements = [element for _, element in prepared_mandatory]
        selected_names = [name for name, _ in mandatory]
        selected_categories = [name for name, _ in prepared_mandatory]
        mandatory_identity_indices = {
            identity: index
            for index, element in enumerate(elements)
            if (identity := _repository_identity(element)) is not None
        }
        discarded: list[dict[str, Any]] = []
        token_count = mandatory_tokens
        relationship_tokens = sum(e["tokenCount"] for name, e in prepared_mandatory if name == "repository-relationships")
        relationship_limit = task_spec.get("relationshipRetrieval", {}).get("maxTokens", MAX_INPUT_CONTEXT_TOKENS)
        if relationship_tokens > relationship_limit:
            raise ContextBudgetExceededError("mandatory relationship evidence exceeds category budget")
        for name, element in optional_candidates:
            identity = _repository_identity(element)
            if relationship_report is not None and "text" in element.get("content", {}):
                from aep.relationship_context import covers
                covering_index = next((i for i, prior in enumerate(elements) if "text" in prior.get("content", {})
                    and covers(prior["content"].get("source", {}), element["content"].get("source", {}))), None)
                if covering_index is not None:
                    prior = elements[covering_index]
                    merged = _with_token_metadata(_merge_duplicate(_without_token_metadata(prior), element))
                    incremental_tokens = max(0, merged["tokenCount"] - prior["tokenCount"])
                    relationship_increment = incremental_tokens if selected_categories[covering_index] == "repository-relationships" else 0
                    if token_count + incremental_tokens <= token_budget and relationship_tokens + relationship_increment <= relationship_limit:
                        elements[covering_index] = merged
                        token_count += incremental_tokens
                        relationship_tokens += relationship_increment
                        selected_names.extend(_selection_reasons(element, name))
                    else:
                        discarded.append({"context": name, "reason": "TOKEN_BUDGET", "estimatedTokens": incremental_tokens,
                                          "selectionReasons": _selection_reasons(element, name)})
                    continue
                # Optional covering units must not enlarge mandatory context until
                # their incremental cost fits. Keep the smaller required source on rejection.
                covered = [i for i, prior in enumerate(elements) if "text" in prior.get("content", {})
                           and covers(element["content"].get("source", {}), prior["content"].get("source", {}))]
                if covered and identity not in mandatory_identity_indices:
                    merged = element
                    for index in covered:
                        merged = _merge_duplicate(merged, _without_token_metadata(elements[index]))
                    prepared = _with_token_metadata(merged)
                    incremental_tokens = prepared["tokenCount"] - sum(elements[i]["tokenCount"] for i in covered)
                    owner = selected_categories[covered[0]]
                    next_relationship_tokens = relationship_tokens - sum(elements[i]["tokenCount"] for i in covered
                        if selected_categories[i] == "repository-relationships") + (
                        prepared["tokenCount"] if owner == "repository-relationships" else 0)
                    if token_count + incremental_tokens <= token_budget and next_relationship_tokens <= relationship_limit:
                        survivor = covered[0]
                        elements[survivor] = prepared
                        for index in reversed(covered[1:]):
                            del elements[index]
                            del selected_categories[index]
                        selected_names.extend(_selection_reasons(element, name))
                        token_count += incremental_tokens
                        relationship_tokens = next_relationship_tokens
                        mandatory_identity_indices = {key: i for i, prior in enumerate(elements)
                            if (key := _repository_identity(prior)) is not None}
                    else:
                        discarded.append({"context": name, "reason": "TOKEN_BUDGET",
                            "estimatedTokens": max(0, incremental_tokens), "selectionReasons": _selection_reasons(element, name)})
                    continue
            if identity is not None and identity in mandatory_identity_indices:
                index = mandatory_identity_indices[identity]
                merged = _with_token_metadata(
                    _merge_duplicate(_without_token_metadata(elements[index]), element)
                )
                incremental_tokens = max(
                    0, merged["tokenCount"] - elements[index]["tokenCount"]
                )
                relationship_increment = incremental_tokens if selected_categories[index] == "repository-relationships" else 0
                if token_count + incremental_tokens <= token_budget and relationship_tokens + relationship_increment <= relationship_limit:
                    elements[index] = merged
                    selected_names.extend(
                        reason
                        for reason in _selection_reasons(element, name)
                        if reason in optional
                    )
                    token_count += incremental_tokens
                    relationship_tokens += relationship_increment
                else:
                    discarded.append(
                        {
                            "context": name,
                            "reason": "TOKEN_BUDGET",
                            "estimatedTokens": incremental_tokens,
                            "selectionReasons": _selection_reasons(element, name),
                        }
                    )
                continue
            prepared = _with_token_metadata(element)
            relationship_increment = prepared["tokenCount"] if name == "repository-relationships" else 0
            if token_count + prepared["tokenCount"] <= token_budget and relationship_tokens + relationship_increment <= relationship_limit:
                elements.append(prepared)
                selected_names.append(name)
                selected_categories.append(name)
                token_count += prepared["tokenCount"]
                relationship_tokens += relationship_increment
            else:
                discarded.append(
                    {
                        "context": name,
                        "reason": "TOKEN_BUDGET",
                        "estimatedTokens": prepared["tokenCount"],
                        "selectionReasons": _selection_reasons(prepared, name),
                    }
                )

        selection = {
            "requiredContext": sorted(required),
            "optionalContext": sorted(optional),
            "selected": selected_names,
            "discarded": discarded,
        }
        if relationship_report is not None:
            from aep.relationship_context import covers
            final_report = _json_copy(relationship_report)
            source_elements = [e for e in elements if isinstance(e.get("content"), Mapping)
                               and "text" in e["content"] and "source" in e["content"]]
            for outcome in final_report["outcomes"]:
                if outcome["reason"] in {"MATERIALIZED", "COVERED"}:
                    covering = next((e for e in source_elements if covers(e["content"]["source"], outcome)), None)
                    if covering is None:
                        outcome["reason"] = "TOKEN_BUDGET"
                    elif covering["content"]["id"] != outcome["nodeId"]:
                        outcome.update(reason="COVERED", coveringNodeId=covering["content"]["id"])
                    else:
                        outcome["reason"] = "MATERIALIZED"
                        outcome.pop("coveringNodeId", None)
            final_report["sourceBytes"] = sum(len(e["content"]["text"].encode())
                for name, e in zip(selected_categories, elements, strict=True)
                if name == "repository-relationships" and "text" in e["content"])
            final_report["categoryTokens"] = relationship_tokens
            selection["relationshipRetrieval"] = final_report
        if definition_report is not None:
            final_report = _json_copy(definition_report)
            selected_ids = {item.get("content", {}).get("id") for item in elements}
            for outcome in final_report["outcomes"]:
                prepared_id = outcome.get("coveringDefinitionId", outcome["definitionId"])
                if outcome["reason"] in {"MATERIALIZED", "COVERED"} and prepared_id not in selected_ids:
                    from aep.relationship_context import covers
                    covering = next((e for e in elements if "text" in e.get("content", {}) and
                        covers(e["content"].get("source", {}), outcome)), None)
                    if covering is None:
                        outcome["reason"] = "TOKEN_BUDGET"
                    elif covering["content"]["id"] == outcome["definitionId"]:
                        outcome["reason"] = "MATERIALIZED"
                        outcome.pop("coveringDefinitionId", None)
                    else:
                        outcome.update(reason="COVERED", coveringDefinitionId=covering["content"]["id"])
            selection["definitionRetrieval"] = final_report
        breakdown = _token_breakdown(selected_categories, elements)
        package_seed = {
            "createdAt": created_at,
            "traceId": trace_id,
            "workflowExecutionId": workflow_execution_id,
            "taskExecutionId": task_execution_id,
            "taskRef": task_ref,
            "repositoryRevision": repository_revision,
            "elements": elements,
            "tokenBudget": token_budget,
            "selection": selection,
        }
        digest = sha256(_canonical_json(package_seed)).hexdigest()
        package = {
            "apiVersion": "aep.dev/v1alpha1",
            "kind": "ContextPackage",
            "id": f"contextpackage-{digest[:20]}",
            "traceId": trace_id,
            "createdAt": created_at,
            "updatedAt": created_at,
            "provenance": {
                **base_provenance,
                "inputArtifactRefs": artifact_refs,
            },
            "taskExecutionId": task_execution_id,
            "taskRef": task_ref,
            "repositoryRevision": repository_revision,
            "elements": elements,
            "tokenBudget": token_budget,
            "tokenCount": token_count,
            "tokenEstimate": {
                "algorithm": "utf8-bytes-ceiling-divided-by-4",
                "count": token_count,
                "breakdown": breakdown,
            },
            "truncation": "PRUNED" if discarded else "NONE",
            "selection": selection,
        }
        _validate_context_package(package)
        expected_identity = self._expected_context_identities.get(task_key)
        if expected_identity is not None and context_identity(package) != expected_identity:
            raise ContextInputValidationError(
                f"rebuilt ContextPackage identity mismatch for Task {task_ref['name']}"
            )
        if self._runtime_store is not None:
            stored = self._runtime_store.create(
                package,
                deterministic_key=f"context-package:{task_execution_id}",
            )
            if dict(stored) != package:
                raise ImmutableContextPackageError(
                    f"TaskExecution {task_execution_id!r} already has a different "
                    "immutable ContextPackage"
                )
            package = dict(stored)
        if self._lifecycle_logger is not None:
            self._lifecycle_logger.emit(
                event_name="ContextPackageCreated",
                service="context-builder",
                runtime_object=package,
                emitted_at=created_at,
                status="CREATED",
            )
        return _freeze(package)

    def _validate_prior_producer(
        self,
        producer_id: str,
        *,
        task_execution: JsonMapping,
        workflow_execution: JsonMapping,
    ) -> JsonMapping:
        dependencies = task_execution.get("dependencyTaskExecutionIds", ())
        if producer_id not in dependencies:
            raise ContextInputValidationError(
                f"prior artifact producer {producer_id!r} is not a dependency of "
                f"TaskExecution {task_execution.get('id')!r}"
            )
        if self._runtime_store is None:
            raise ContextInputValidationError(
                "runtime_store is required to validate prior artifact producers"
            )
        producer = self._runtime_store.get(producer_id)
        if producer is None or producer.get("kind") != "TaskExecution":
            raise ContextInputValidationError(
                f"prior artifact producer TaskExecution {producer_id!r} was not found"
            )
        if producer.get("workflowExecutionId") != workflow_execution.get("id"):
            raise ContextInputValidationError(
                f"prior artifact producer {producer_id!r} belongs to another "
                "WorkflowExecution"
            )
        if producer.get("traceId") != workflow_execution.get("traceId"):
            raise ContextInputValidationError(
                f"prior artifact producer {producer_id!r} belongs to another trace"
            )
        if producer.get("status") != "SUCCEEDED":
            raise ContextInputValidationError(
                f"prior artifact producer {producer_id!r} has not succeeded"
            )
        producer_revision = producer.get("provenance", {}).get(
            "repositoryRevision"
        )
        if producer_revision != workflow_execution.get("repositoryRevision"):
            raise ContextInputValidationError(
                f"prior artifact producer {producer_id!r} belongs to repository "
                f"revision {producer_revision!r}, expected "
                f"{workflow_execution.get('repositoryRevision')!r}"
            )
        return producer

    def _planning_predicate_declarations(
        self, task_spec: JsonMapping, prior_task_execution_ids: Sequence[str]
    ) -> Sequence[JsonMapping]:
        configured = task_spec.get("planningPredicates", ())
        if configured:
            return configured
        if task_spec.get("planningPredicateSource") != "PRIOR_ISSUE_ANALYSIS":
            return ()
        for producer_id in _unique_nonempty(prior_task_execution_ids):
            for metadata in self._artifact_store.list_by_task_execution(producer_id):
                if metadata.get("artifactType") != "ISSUE_ANALYSIS":
                    continue
                content = _decode_artifact(
                    self._artifact_store.get_content(metadata["id"]),
                    metadata.get("mediaType"),
                )
                declarations = (
                    content.get("planningPredicates")
                    if isinstance(content, Mapping) else None
                )
                if isinstance(declarations, Sequence) and not isinstance(
                    declarations, (str, bytes)
                ):
                    normalized = []
                    for item in declarations:
                        if not isinstance(item, Mapping):
                            raise RequiredContextError(
                                "prior ISSUE_ANALYSIS planning predicates must be objects"
                            )
                        record = dict(item)
                        scope_type = record.pop("scopeType", None)
                        if scope_type == "PREFIX":
                            record["pathPrefix"] = record.pop("path", None)
                        elif scope_type != "EXACT":
                            raise RequiredContextError(
                                "prior ISSUE_ANALYSIS planning predicate scopeType is invalid"
                            )
                        normalized.append(record)
                    requirements = content.get("evaluatorRequirements", ())
                    if not isinstance(requirements, Sequence) or isinstance(requirements, (str, bytes)):
                        raise RequiredContextError("prior ISSUE_ANALYSIS evaluatorRequirements must be an array")
                    for requirement in requirements:
                        if not isinstance(requirement, Mapping):
                            raise RequiredContextError("prior ISSUE_ANALYSIS evaluatorRequirements must be objects")
                        criteria = {
                            item.get("id"): item.get("text")
                            for item in content.get("acceptanceCriteria", ())
                            if isinstance(item, Mapping)
                        }
                        criterion_id = requirement.get("criterionId")
                        if not isinstance(criterion_id, str) or not isinstance(criteria.get(criterion_id), str):
                            raise RequiredContextError("prior ISSUE_ANALYSIS evaluator requirement has invalid criterionId")
                        normalized.append({
                            "path": requirement.get("path"),
                            "_evaluatorRequirement": {**dict(requirement), "criterion": criteria[criterion_id]},
                        })
                    return normalized
        raise RequiredContextError(
            "planning-evidence requires predicate declarations from prior ISSUE_ANALYSIS"
        )

    def _definition_context(
        self, task_spec: JsonMapping, event: JsonMapping | None,
        revision: str, snapshot: str | None,
    ) -> list[dict[str, Any]]:
        from dataclasses import asdict
        from aep.python_definitions import DefinitionLimits, DefinitionQuery, issue_identifiers
        config = task_spec.get("definitionRetrieval")
        if not isinstance(config, Mapping):
            raise ContextInputValidationError("python-definitions requires definitionRetrieval")
        fields = {"version", "maxIdentifiers", "maxResults", "maxDefinitionBytes", "maxTotalBytes"}
        if not fields <= config.keys() or set(config) - fields - {"identifiers", "mode", "path"}:
            raise ContextInputValidationError("invalid definitionRetrieval fields")
        try:
            limits = DefinitionLimits(config["version"], config["maxIdentifiers"],
                config["maxResults"], config["maxDefinitionBytes"], config["maxTotalBytes"])
            mode = config.get("mode", "ISSUE")
            identifier_truncation = False
            if mode == "ISSUE":
                if "identifiers" in config:
                    raise ValueError("ISSUE mode derives identifiers from issue fields")
                issue = (event or {}).get("issue", {})
                text = "\n".join(str(issue.get(field) or "") for field in ("title", "body"))
                identifiers, identifier_truncation = issue_identifiers(text, limits.max_identifiers)
            else:
                values = config.get("identifiers")
                if not isinstance(values, (list, tuple)) or not values:
                    raise ValueError("explicit definition lookup requires identifiers")
                identifiers = tuple(values)
            query = DefinitionQuery(identifiers, mode, config.get("path"), limits)
        except (TypeError, ValueError) as error:
            raise ContextInputValidationError(str(error)) from error
        response = self._repository_knowledge.lookup_definitions(query)
        if response.repository_revision != revision or response.snapshot_version != snapshot:
            raise ContextInputValidationError("definition response revision/snapshot mismatch")
        _require_result_binding(response.results, revision, snapshot)
        report = {"version": "1", "extractorVersion": "python-identifiers/1",
            "mode": mode, "identifiers": list(identifiers), "path": query.path,
            "limits": asdict(limits), "identifierTruncation": identifier_truncation,
            "candidateTruncation": response.truncated,
            "ambiguousIdentifiers": list(response.ambiguous_identifiers),
            "diagnostics": [asdict(item) for item in response.diagnostics[:limits.max_results]],
            "diagnosticsTruncation": len(response.diagnostics) > limits.max_results,
            "outcomes": []}
        selected = []
        used = 0
        # Covering spans precede nested spans, with stable path/position ordering.
        ordered = sorted(response.results, key=lambda result: (
            result.provenance.source.path, result.provenance.source.start_line,
            -result.provenance.source.end_line, result.id))
        for result in ordered:
            attributes = result.attributes
            source = result.provenance.source
            reasons = list(attributes["selectionReasons"])
            outcome = {"definitionId": result.id, "path": source.path,
                "startLine": source.start_line, "endLine": source.end_line,
                "selectionReasons": reasons}
            covering = next((item for item in selected if
                item["content"]["source"]["path"] == source.path and
                item["content"]["source"]["startLine"] <= source.start_line and
                item["content"]["source"]["endLine"] >= source.end_line), None)
            if covering is not None:
                outcome.update(reason="COVERED", coveringDefinitionId=covering["content"]["id"])
                covering["content"]["definitionSelectionReasons"] = sorted(set(
                    covering["content"]["definitionSelectionReasons"] + reasons))
            elif attributes["byte_count"] > limits.max_definition_bytes:
                outcome["reason"] = "DEFINITION_BYTE_LIMIT"
            elif used + attributes["byte_count"] > limits.max_total_bytes:
                outcome["reason"] = "TOTAL_BYTE_LIMIT"
            else:
                reader = getattr(self._repository_file_reader, "read_definition", None)
                if not callable(reader):
                    raise RequiredContextError("python-definitions requires a revision-bound definition reader")
                content = reader(source.path, revision, source.start_line, source.end_line,
                    max_bytes=limits.max_definition_bytes, blob_digest=attributes["blob_digest"],
                    source_digest=attributes["source_digest"])
                raw = content.encode("utf-8")
                if (len(raw) != attributes["byte_count"] or
                        "sha256:" + sha256(raw).hexdigest() != attributes["source_digest"]):
                    raise ContextInputValidationError("definition reader returned mismatched evidence")
                used += len(raw)
                element = _knowledge_element("repository", result)
                element["content"].update(text=content, definitionSelectionReasons=reasons)
                selected.append(element)
                outcome["reason"] = "MATERIALIZED"
            report["outcomes"].append(outcome)
        summary = {"type": "repository", "content": {"definitionRetrieval": report},
            "provenance": {"actor": "repository-knowledge-query",
                "repositoryRevision": revision, "knowledgeGraphVersion": snapshot,
                "resourceRefs": []}}
        if not response.results:
            fallback = self._query_repository("candidate-files", _search_terms({"spec": task_spec}, event))
            _require_result_binding(fallback, revision, snapshot)
            report["fallback"] = "BOUNDED_FILE_RETRIEVAL"
            selected.extend(_knowledge_element("repository", item) for item in fallback)
        return [summary, *selected]

    def _query_repository(
        self, requirement: str, terms: tuple[str, ...]
    ) -> tuple[KnowledgeResult, ...]:
        if requirement == "repository-inventory":
            return self._repository_knowledge.search_candidate_files(
                CandidateFileQuery(limit=REPOSITORY_INVENTORY_LIMIT)
            )
        if requirement == "candidate-files":
            return self._repository_knowledge.search_candidate_files(
                CandidateFileQuery(terms=terms, limit=CANDIDATE_FILE_LIMIT)
            )
        if requirement == "planning-evidence":
            raise AssertionError("planning-evidence is materialized from candidate files")
        if requirement == "documentation":
            return self._repository_knowledge.lookup_documentation(
                DocumentationQuery(terms=terms, limit=DOCUMENTATION_LIMIT)
            )
        if requirement == "dependency-manifests":
            return self._repository_knowledge.lookup_dependency_manifests(
                DependencyManifestQuery()
            )
        if requirement == "test-hints":
            return self._repository_knowledge.lookup_test_hints(TestHintQuery())
        raise AssertionError(f"unsupported repository requirement {requirement!r}")

    def _query_knowledge_base(
        self, knowledge_base: dict[str, Any], terms: tuple[str, ...]
    ) -> tuple[KnowledgeResult, ...]:
        results: dict[str, KnowledgeResult] = {}
        for source in knowledge_base["spec"]["sources"]:
            source_type = source.get("type")
            path = str(source.get("path", "")).rstrip("/")
            limit = source.get("limit", KNOWLEDGE_SOURCE_LIMIT)
            if source_type in {"docs", "adr", "runbook"}:
                selected = self._repository_knowledge.lookup_documentation(
                    DocumentationQuery(terms=terms, path_prefix=path, limit=limit)
                )
            elif source_type == "repository":
                selected = self._repository_knowledge.search_candidate_files(
                    CandidateFileQuery(terms=terms, path_prefix=path, limit=limit)
                )
            else:
                raise ContextInputValidationError(
                    f"unsupported KnowledgeBase source type {source_type!r}"
                )
            for result in selected:
                results[result.id] = result
        return tuple(results[key] for key in sorted(results))


def _diagnostic_path(path: str) -> str:
    """Keep persisted path diagnostics within the runtime evidence bound."""
    if len(path) <= 4096:
        return path
    return "sha256:" + sha256(path.encode("utf-8")).hexdigest()


def _planning_path_is_safe(path: str) -> bool:
    converted = path.strip().replace("\\", "/")
    if not converted or converted.startswith("/") or PureWindowsPath(path).drive:
        return False
    relative = PurePosixPath(converted.strip("/"))
    return (
        str(relative) not in ("", ".")
        and not relative.is_absolute()
        and ".." not in relative.parts
        and relative.parts[0].casefold() != ".git"
    )


def _resource_data(resource: Resource | JsonMapping, *, expected_kind: str) -> dict[str, Any]:
    value = resource.data if isinstance(resource, Resource) else resource
    if not isinstance(value, Mapping):
        raise ContextInputValidationError(f"{expected_kind} must be a Resource or mapping")
    copied = _json_copy(value)
    if copied.get("kind") != expected_kind:
        raise ContextInputValidationError(
            f"expected {expected_kind} Resource, found {copied.get('kind')!r}"
        )
    _validate_resource_schema(copied, expected_kind)
    metadata = copied.get("metadata")
    if not isinstance(metadata, dict) or not all(
        isinstance(metadata.get(field), str) and metadata[field]
        for field in ("name", "version")
    ):
        raise ContextInputValidationError(
            f"{expected_kind} metadata must include name and immutable version"
        )
    if metadata["version"] == "latest":
        raise ContextInputValidationError("floating resource versions are not allowed")
    return copied


def _validate_bound_resources(
    task: JsonMapping,
    field: str,
    supplied: Sequence[JsonMapping],
    *,
    expected_kind: str,
) -> None:
    declared_refs = tuple(
        sorted(
            (_ref_key(reference) for reference in task["spec"].get(field, ())),
        )
    )
    supplied_refs = tuple(sorted(_ref_key(_resource_ref(item)) for item in supplied))
    if len(supplied_refs) != len(set(supplied_refs)):
        raise ContextInputValidationError(
            f"supplied {expected_kind} Resources must have unique references"
        )
    if declared_refs == supplied_refs:
        return
    missing = sorted(set(declared_refs) - set(supplied_refs))
    extra = sorted(set(supplied_refs) - set(declared_refs))
    raise ContextInputValidationError(
        f"supplied {expected_kind} Resources do not match Task.spec.{field}; "
        f"missing={[_format_ref_key(ref) for ref in missing]!r}, "
        f"extra={[_format_ref_key(ref) for ref in extra]!r}"
    )


def _ref_key(reference: JsonMapping) -> tuple[str, str, str]:
    return (
        str(reference.get("kind", "")),
        str(reference.get("name", "")),
        str(reference.get("version", "")),
    )


def _format_ref_key(reference: tuple[str, str, str]) -> str:
    return f"{reference[0]}/{reference[1]}:{reference[2]}"


def _validate_inputs(
    *,
    task_data: dict[str, Any],
    task_execution: JsonMapping,
    workflow_execution: JsonMapping,
    event: JsonMapping | None,
    required_context: frozenset[str],
    prior_task_execution_ids: Sequence[str],
    token_budget: int,
    created_at: str,
) -> None:
    if not isinstance(task_execution, Mapping) or task_execution.get("kind") != "TaskExecution":
        raise ContextInputValidationError("task_execution must be a TaskExecution")
    if (
        not isinstance(workflow_execution, Mapping)
        or workflow_execution.get("kind") != "WorkflowExecution"
    ):
        raise ContextInputValidationError("workflow_execution must be a WorkflowExecution")
    if task_execution.get("taskRef") != _resource_ref(task_data):
        raise ContextInputValidationError("TaskExecution taskRef does not match Task")
    if task_execution.get("workflowExecutionId") != workflow_execution.get("id"):
        raise ContextInputValidationError(
            "TaskExecution does not belong to the supplied WorkflowExecution"
        )
    task_revision = task_execution.get("provenance", {}).get("repositoryRevision")
    workflow_revision = workflow_execution.get("repositoryRevision")
    if task_revision != workflow_revision:
        raise ContextInputValidationError(
            "TaskExecution and WorkflowExecution repository revisions do not match"
        )
    if task_execution.get("traceId") != workflow_execution.get("traceId"):
        raise ContextInputValidationError("execution traceIds do not match")
    _validate_event_binding(
        workflow_execution,
        event,
        require_issue="issue" in required_context,
    )
    _unique_nonempty(prior_task_execution_ids)
    if (
        not isinstance(token_budget, int)
        or isinstance(token_budget, bool)
        or not 1 <= token_budget <= MAX_INPUT_CONTEXT_TOKENS
    ):
        raise ContextInputValidationError(
            f"token_budget must be an integer from 1 through {MAX_INPUT_CONTEXT_TOKENS}"
        )
    if not isinstance(created_at, str) or not created_at:
        raise ContextInputValidationError("created_at must be a non-empty timestamp")


def _validate_event_binding(
    workflow_execution: JsonMapping,
    event: JsonMapping | None,
    *,
    require_issue: bool,
) -> None:
    event_id = workflow_execution.get("eventId")
    event_ref = workflow_execution.get("eventRef")
    if event_id is None:
        if event is not None:
            raise ContextInputValidationError(
                "event input is not bound by WorkflowExecution.eventId"
            )
        if event_ref is not None or require_issue:
            raise ContextInputValidationError(
                "WorkflowExecution.eventId is required for Event context"
            )
        return
    if not isinstance(event_id, str) or not event_id:
        raise ContextInputValidationError(
            "WorkflowExecution.eventId must be a non-empty string"
        )
    if event is None:
        raise ContextInputValidationError(
            "event is required for a WorkflowExecution with an eventId"
        )
    if not isinstance(event, Mapping):
        raise ContextInputValidationError("event must be a mapping")
    if event.get("id") != event_id:
        raise ContextInputValidationError(
            f"event id {event.get('id')!r} does not match "
            f"WorkflowExecution.eventId {event_id!r}"
        )
    if not isinstance(event_ref, Mapping):
        raise ContextInputValidationError(
            "WorkflowExecution.eventRef is required for Event context"
        )
    expected_ref = {
        "kind": "Event",
        "name": "github-issue-created",
        "version": "1.0.0",
    }
    if dict(event_ref) != expected_ref:
        raise ContextInputValidationError(
            f"unsupported Event reference {_json_copy(event_ref)!r}"
        )
    _validate_github_issue_event(event, require_issue=require_issue)


def _validate_github_issue_event(event: JsonMapping, *, require_issue: bool) -> None:
    expected_strings = {
        "source": "github",
        "type": "github.issue.created",
    }
    for field, expected in expected_strings.items():
        if event.get(field) != expected:
            raise ContextInputValidationError(
                f"normalized Event.{field} must be {expected!r}"
            )
    for field in ("receivedAt", "deduplicationKey"):
        if not isinstance(event.get(field), str) or not event[field]:
            raise ContextInputValidationError(
                f"normalized Event.{field} must be a non-empty string"
            )
    _validate_event_object(
        event,
        "repository",
        (("id", int), ("full_name", str)),
    )
    _validate_event_object(
        event,
        "sender",
        (("id", int), ("login", str)),
    )
    # The only MVP normalized Event type is issue-created, so its issue payload
    # is part of the Event contract even when the Task requests generic Event
    # context. ``require_issue`` makes the Task-specific intent explicit.
    if require_issue or event.get("type") == "github.issue.created":
        _validate_event_object(
            event,
            "issue",
            (("id", int), ("number", int), ("title", str)),
        )


def _validate_event_object(
    event: JsonMapping,
    field: str,
    required_fields: Sequence[tuple[str, type[Any]]],
) -> None:
    value = event.get(field)
    if not isinstance(value, Mapping):
        raise ContextInputValidationError(
            f"normalized Event.{field} must be an object"
        )
    for child, expected_type in required_fields:
        candidate = value.get(child)
        valid = isinstance(candidate, expected_type)
        if expected_type is int and isinstance(candidate, bool):
            valid = False
        if expected_type is str and not candidate:
            valid = False
        if not valid:
            raise ContextInputValidationError(
                f"normalized Event.{field}.{child} must be a non-empty "
                f"{expected_type.__name__}"
            )


def _validate_required_context(
    required: frozenset[str],
    resolved: set[str],
) -> None:
    missing = sorted(required - resolved)
    if missing:
        raise RequiredContextError(f"required context could not be resolved: {missing!r}")


def _context_names(values: Sequence[str], *, field: str) -> frozenset[str]:
    if isinstance(values, str) or not isinstance(values, Sequence):
        raise ContextInputValidationError(f"{field} must be a sequence of strings")
    normalized = []
    for value in values:
        if not isinstance(value, str) or not value.strip():
            raise ContextInputValidationError(f"{field} must contain non-empty strings")
        name = value.strip().casefold()
        if name not in SUPPORTED_CONTEXT:
            raise ContextInputValidationError(
                f"{field} contains unsupported context requirement {value!r}"
            )
        normalized.append(name)
    if len(normalized) != len(set(normalized)):
        raise ContextInputValidationError(f"{field} must contain unique values")
    return frozenset(normalized)


def _knowledge_element(
    element_type: str, result: KnowledgeResult, *, ref: dict[str, str] | None = None
) -> dict[str, Any]:
    source = result.provenance.source
    resource_refs = [ref] if ref is not None else []
    return {
        "type": element_type,
        "content": {
            "id": result.id,
            "kind": result.kind.value,
            "score": result.score,
            "attributes": _json_copy(result.attributes),
            "source": {
                "path": source.path,
                **({"startLine": source.start_line} if source.start_line is not None else {}),
                **({"endLine": source.end_line} if source.end_line is not None else {}),
                **({"symbol": source.symbol} if source.symbol is not None else {}),
            },
            "retrieval": {
                "snapshotVersion": result.provenance.snapshot_version,
                "snapshotCreatedAt": result.provenance.snapshot_created_at,
                "snapshotProducer": result.provenance.snapshot_producer,
                "traversalPath": list(result.provenance.traversal_path),
            },
        },
        "provenance": {
            "actor": "repository-knowledge-query",
            "repositoryRevision": result.provenance.repository_revision,
            "knowledgeGraphVersion": result.provenance.snapshot_version,
            "resourceRefs": resource_refs,
        },
    }


def _deduplicate_context_candidates(
    mandatory: list[tuple[str, dict[str, Any]]],
    optional: list[tuple[str, dict[str, Any]]],
) -> tuple[list[tuple[str, dict[str, Any]]], list[tuple[str, dict[str, Any]]]]:
    """Merge duplicate source slices within each priority class."""

    selected_mandatory: list[tuple[str, dict[str, Any]]] = []
    selected_optional: list[tuple[str, dict[str, Any]]] = []
    mandatory_index: dict[tuple[Any, ...], int] = {}
    optional_index: dict[tuple[Any, ...], int] = {}

    for name, element in mandatory:
        prepared = _with_selection_reason(element, name)
        identity = _repository_identity(prepared)
        if identity is not None and identity in mandatory_index:
            index = mandatory_index[identity]
            prior_name, prior = selected_mandatory[index]
            selected_mandatory[index] = (prior_name, _merge_duplicate(prior, prepared))
            continue
        if identity is not None:
            mandatory_index[identity] = len(selected_mandatory)
        selected_mandatory.append((name, prepared))

    for name, element in optional:
        prepared = _with_selection_reason(element, name)
        identity = _repository_identity(prepared)
        if name == "repository-relationships" and "text" in prepared.get("content", {}):
            # Alternative source units must reach final budget admission separately.
            identity = None
        if identity is not None and identity in optional_index:
            index = optional_index[identity]
            prior_name, prior = selected_optional[index]
            selected_optional[index] = (prior_name, _merge_duplicate(prior, prepared))
            continue
        if identity is not None:
            optional_index[identity] = len(selected_optional)
        selected_optional.append((name, prepared))
    return selected_mandatory, selected_optional


def _deduplicate_relationship_sources(mandatory, optional):
    """Choose complete covering source units, preserving mandatory evidence priority."""
    from aep.relationship_context import covers
    source, other = [], []
    for is_required, items in ((True, mandatory), (False, optional)):
        for name, element in items:
            content = element.get("content", {})
            target = source if element.get("type") in {"repository", "knowledge"} and "text" in content and "source" in content else other
            target.append((is_required, name, _with_selection_reason(element, name), len(source) + len(other)))
    source.sort(key=lambda item: (item[2]["content"]["source"]["path"],
        item[2]["content"]["source"].get("startLine") or 1,
        -(item[2]["content"]["source"].get("endLine") or 10**12), not item[0]))
    selected = []
    for required, name, element, position in source:
        index = next((i for i, (prior_required, prior_name, prior, _) in enumerate(selected)
            if required == prior_required and
            (required or "repository-relationships" not in {name, prior_name}) and
            covers(prior["content"]["source"], element["content"]["source"])), None)
        if index is None:
            selected.append((required, name, element, position))
        else:
            prior_required, prior_name, prior, prior_position = selected[index]
            selected[index] = (required or prior_required, name if required and not prior_required else prior_name,
                               _merge_duplicate(prior, element), min(position, prior_position))
    combined = sorted([*other, *selected], key=lambda item: item[3])
    return ([(n, e) for required, n, e, _ in combined if required],
            [(n, e) for required, n, e, _ in combined if not required])


def _repository_identity(element: JsonMapping) -> tuple[Any, ...] | None:
    if element.get("type") not in {"repository", "knowledge"}:
        return None
    content = element.get("content")
    provenance = element.get("provenance")
    if not isinstance(content, Mapping) or not isinstance(provenance, Mapping):
        return None
    source = content.get("source")
    retrieval = content.get("retrieval")
    if not isinstance(source, Mapping) or not isinstance(retrieval, Mapping):
        return None
    return (
        provenance.get("repositoryRevision"),
        retrieval.get("snapshotVersion"),
        source.get("path"),
        source.get("startLine"),
        source.get("endLine"),
        source.get("symbol"),
    )


def _with_selection_reason(element: dict[str, Any], name: str) -> dict[str, Any]:
    value = deepcopy(element)
    content = value.get("content")
    if value.get("type") in {"repository", "knowledge"} and isinstance(content, dict):
        content["selectionReasons"] = sorted(set(content.get("selectionReasons", ())) | {name})
        retrieval = content.get("retrieval")
        if isinstance(retrieval, dict) and isinstance(retrieval.get("traversalPath"), list):
            retrieval["selectionTraversalPaths"] = [retrieval["traversalPath"]]
    return value


def _merge_duplicate(
    surviving: dict[str, Any], duplicate: dict[str, Any]
) -> dict[str, Any]:
    merged = deepcopy(surviving)
    merged_content = merged["content"]
    duplicate_content = duplicate["content"]
    merged_content["selectionReasons"] = sorted(
        set(merged_content.get("selectionReasons", ()))
        | set(duplicate_content.get("selectionReasons", ()))
    )
    if "definitionSelectionReasons" in duplicate_content:
        merged_content["definitionSelectionReasons"] = sorted(set(
            merged_content.get("definitionSelectionReasons", ())) |
            set(duplicate_content["definitionSelectionReasons"]))
    if "relationshipEvidence" in duplicate_content and "relationshipEvidence" not in merged_content:
        merged_content["relationshipEvidence"] = deepcopy(duplicate_content["relationshipEvidence"])
    merged_retrieval = merged_content.get("retrieval", {})
    duplicate_retrieval = duplicate_content.get("retrieval", {})
    traversal_paths = {
        tuple(path)
        for path in (
            *merged_retrieval.get("selectionTraversalPaths", ()),
            *duplicate_retrieval.get("selectionTraversalPaths", ()),
        )
    }
    merged_retrieval["selectionTraversalPaths"] = [
        list(path) for path in sorted(traversal_paths)
    ]
    refs = {
        _ref_key(ref): _json_copy(ref)
        for ref in (
            *merged.get("provenance", {}).get("resourceRefs", ()),
            *duplicate.get("provenance", {}).get("resourceRefs", ()),
        )
    }
    merged["provenance"]["resourceRefs"] = [refs[key] for key in sorted(refs)]
    return merged


def _without_token_metadata(element: JsonMapping) -> dict[str, Any]:
    value = _json_copy(element)
    value.pop("tokenCount", None)
    value.pop("truncated", None)
    return value


def _selection_reasons(element: JsonMapping, fallback: str) -> list[str]:
    content = element.get("content")
    if isinstance(content, Mapping):
        reasons = content.get("selectionReasons")
        if isinstance(reasons, Sequence) and not isinstance(reasons, (str, bytes)):
            return sorted(str(reason) for reason in reasons)
    return [fallback]


def _token_breakdown(
    categories: Sequence[str], elements: Sequence[JsonMapping]
) -> dict[str, dict[str, int]]:
    breakdown: dict[str, dict[str, int]] = {}
    for category, element in zip(categories, elements, strict=True):
        entry = breakdown.setdefault(category, {"elementCount": 0, "tokenCount": 0})
        entry["elementCount"] += 1
        entry["tokenCount"] += int(element["tokenCount"])
    return {category: breakdown[category] for category in sorted(breakdown)}


def _require_result_binding(
    results: Sequence[KnowledgeResult],
    expected_revision: str,
    expected_snapshot_version: Any,
) -> None:
    for result in results:
        if result.provenance.repository_revision != expected_revision:
            raise ContextInputValidationError(
                f"repository knowledge result {result.id!r} belongs to revision "
                f"{result.provenance.repository_revision!r}, expected {expected_revision!r}"
            )
        if (
            expected_snapshot_version is not None
            and result.provenance.snapshot_version != expected_snapshot_version
        ):
            raise ContextInputValidationError(
                f"repository knowledge result {result.id!r} belongs to snapshot "
                f"{result.provenance.snapshot_version!r}, expected "
                f"{expected_snapshot_version!r}"
            )


def _validate_artifact_binding(
    metadata: JsonMapping,
    *,
    producer: JsonMapping,
    workflow_execution: JsonMapping,
) -> None:
    artifact_id = metadata.get("id")
    producer_id = producer.get("id")
    provenance = metadata.get("provenance")
    if not isinstance(provenance, Mapping):
        raise ContextInputValidationError(
            f"artifact {artifact_id!r} has no valid provenance"
        )
    expected = {
        "taskExecutionId": producer_id,
        "workflowExecutionId": workflow_execution.get("id"),
        "repositoryRevision": workflow_execution.get("repositoryRevision"),
        "traceId": workflow_execution.get("traceId"),
    }
    actual = {
        "taskExecutionId": metadata.get("taskExecutionId"),
        "workflowExecutionId": provenance.get("workflowExecutionId"),
        "repositoryRevision": metadata.get("repositoryRevision"),
        "traceId": metadata.get("traceId"),
    }
    for field, expected_value in expected.items():
        if actual[field] != expected_value:
            raise ContextInputValidationError(
                f"artifact {artifact_id!r} has {field}={actual[field]!r}, "
                f"expected {expected_value!r}"
            )
    if provenance.get("taskExecutionId") != producer_id:
        raise ContextInputValidationError(
            f"artifact {artifact_id!r} provenance does not identify producer "
            f"{producer_id!r}"
        )
    if provenance.get("repositoryRevision") != expected["repositoryRevision"]:
        raise ContextInputValidationError(
            f"artifact {artifact_id!r} provenance has the wrong repository revision"
        )


def _resource_element(
    element_type: str, resource: dict[str, Any], ref: dict[str, str]
) -> dict[str, Any]:
    return {
        "type": element_type,
        "content": _json_copy(resource),
        "provenance": {"actor": "resource-loader", "resourceRefs": [ref]},
    }


def _with_token_metadata(element: dict[str, Any]) -> dict[str, Any]:
    value = deepcopy(element)
    value["tokenCount"] = max(1, ceil(len(_canonical_json(value)) / 4))
    value["truncated"] = False
    return value


def _search_terms(task: dict[str, Any], event: JsonMapping | None) -> tuple[str, ...]:
    text = str(task.get("spec", {}).get("objective", ""))
    if event is not None:
        issue = event.get("issue")
        if isinstance(issue, Mapping):
            text += " " + str(issue.get("title", ""))
            text += " " + str(issue.get("body", ""))
    ignored = {"and", "for", "from", "into", "that", "the", "this", "with"}
    return tuple(
        sorted(
            {
                word.casefold()
                for word in re.findall(r"[A-Za-z0-9_-]{3,}", text)
                if word.casefold() not in ignored
            }
        )
    )[:20]


def _resource_ref(resource: JsonMapping) -> dict[str, str]:
    return {
        "kind": resource["kind"],
        "name": resource["metadata"]["name"],
        "version": resource["metadata"]["version"],
    }


def _event_refs(workflow_execution: JsonMapping) -> list[dict[str, str]]:
    event_ref = workflow_execution.get("eventRef")
    return [_json_copy(event_ref)] if isinstance(event_ref, Mapping) else []


def _resource_sort_key(resource: JsonMapping) -> tuple[str, str, str]:
    return (
        str(resource["kind"]),
        str(resource["metadata"]["name"]),
        str(resource["metadata"]["version"]),
    )


def _decode_artifact(content: bytes, media_type: Any) -> Any:
    text = content.decode("utf-8")
    if media_type == "application/json":
        try:
            return json.loads(text)
        except json.JSONDecodeError as error:
            raise ContextInputValidationError(
                "artifact declares application/json but contains invalid JSON"
            ) from error
    return text


def _unique_nonempty(values: Sequence[str]) -> tuple[str, ...]:
    if isinstance(values, str) or not isinstance(values, Sequence):
        raise ContextInputValidationError(
            "prior_task_execution_ids must be a sequence of strings"
        )
    result = tuple(values)
    if any(not isinstance(value, str) or not value for value in result):
        raise ContextInputValidationError(
            "prior_task_execution_ids must contain non-empty strings"
        )
    if len(result) != len(set(result)):
        raise ContextInputValidationError(
            "prior_task_execution_ids must contain unique values"
        )
    return result


def _json_copy(value: Any) -> Any:
    try:
        mutable = _mutable_json(value)
        return json.loads(json.dumps(mutable, allow_nan=False, sort_keys=True))
    except (TypeError, ValueError) as error:
        raise ContextInputValidationError("context input must be JSON-compatible") from error


def _mutable_json(value: Any) -> Any:
    if isinstance(value, Mapping):
        if any(not isinstance(key, str) for key in value):
            raise TypeError("JSON object keys must be strings")
        return {key: _mutable_json(child) for key, child in value.items()}
    if isinstance(value, (list, tuple)):
        return [_mutable_json(child) for child in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    raise TypeError(f"unsupported JSON value {type(value).__name__}")


def _canonical_json(value: Any) -> bytes:
    return json.dumps(
        value,
        allow_nan=False,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")


def _freeze(value: Any) -> Any:
    if isinstance(value, Mapping):
        return MappingProxyType({key: _freeze(child) for key, child in value.items()})
    if isinstance(value, list):
        return tuple(_freeze(child) for child in value)
    return value


def _validate_context_package(package: dict[str, Any]) -> None:
    errors = sorted(
        _context_package_validator().iter_errors(package),
        key=lambda error: (list(error.absolute_path), error.message),
    )
    if errors:
        error = errors[0]
        path = "$" + "".join(
            f"[{part}]" if isinstance(part, int) else f".{part}"
            for part in error.absolute_path
        )
        raise ContextPackageValidationError(
            f"invalid ContextPackage at {path}: {error.message}"
        )


def _validate_resource_schema(resource: dict[str, Any], kind: str) -> None:
    errors = sorted(
        _resource_validator(kind).iter_errors(resource),
        key=lambda error: (list(error.absolute_path), error.message),
    )
    if not errors:
        return
    error = errors[0]
    path = "$" + "".join(
        f"[{part}]" if isinstance(part, int) else f".{part}"
        for part in error.absolute_path
    )
    raise ContextInputValidationError(
        f"invalid {kind} Resource at {path}: {error.message}"
    )


@cache
def _resource_validator(kind: str) -> Draft202012Validator:
    schema_root = Path(__file__).parents[2] / "schemas" / "resources" / "v1"
    schemas = [
        json.loads(path.read_text(encoding="utf-8"))
        for path in schema_root.glob("*.schema.json")
    ]
    registry = Registry()
    by_name: dict[str, dict[str, Any]] = {}
    for schema in schemas:
        registry = registry.with_resource(
            schema["$id"],
            SchemaResource.from_contents(schema, default_specification=DRAFT202012),
        )
        by_name[schema["$id"].rsplit("/", 1)[-1]] = schema
    schema_name = f"{kind.lower()}.schema.json"
    try:
        schema = by_name[schema_name]
    except KeyError as error:
        raise ContextInputValidationError(
            f"no Resource schema is available for {kind}"
        ) from error
    return Draft202012Validator(schema, registry=registry)


@cache
def _context_package_validator() -> Draft202012Validator:
    schema_root = Path(__file__).parents[2] / "schemas"
    schema_paths = (
        schema_root / "resources" / "v1" / "resource-definitions.schema.json",
        schema_root / "resources" / "v1" / "relationship-retrieval.schema.json",
        schema_root / "runtime" / "v1" / "relationship-report.schema.json",
        schema_root / "runtime" / "v1" / "runtime-definitions.schema.json",
        schema_root / "runtime" / "v1" / "contextpackage.schema.json",
    )
    schemas = [json.loads(path.read_text(encoding="utf-8")) for path in schema_paths]
    registry = Registry()
    for schema in schemas:
        registry = registry.with_resource(
            schema["$id"],
            SchemaResource.from_contents(schema, default_specification=DRAFT202012),
        )
    return Draft202012Validator(
        schemas[-1], registry=registry, format_checker=FormatChecker()
    )
