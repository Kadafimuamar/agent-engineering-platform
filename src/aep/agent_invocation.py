"""AgentInvocation coordination over immutable, pre-built runtime inputs.

The coordinator deliberately has no repository-knowledge dependency. All repository
and curated knowledge available to a model must already be present in the supplied
ContextPackage.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from functools import cache
from hashlib import sha256
import json
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, SchemaError
from referencing import Registry, Resource as SchemaResource
from referencing.jsonschema import DRAFT202012

from aep.context_identity import context_identity
from aep.execution_budgets import (
    ExecutionBudgetExceeded,
    ExecutionBudgetError,
    TaskBudget,
)
from aep.model_invocation import (
    ModelAdapter,
    ModelConfiguration,
    ModelErrorClass,
    ModelInvocationError,
    ModelRequest,
    ModelResponse,
)
from aep.observability import (
    CorrelationContext,
    ObservabilityContractError,
    StructuredLifecycleLogger,
)
from aep.runtime_store import (
    RuntimeObject,
    RuntimeObjectAlreadyExistsError,
    RuntimeObjectStore,
)


class AgentInvocationContractError(ValueError):
    """Raised before invocation when immutable runtime inputs conflict."""


def invoke_agent(
    *,
    store: RuntimeObjectStore,
    invocation_id: str,
    model_invocation_id: str,
    resolved_agent: Mapping[str, Any],
    context_package: Mapping[str, Any],
    prompt: Mapping[str, Any],
    model_configuration: ModelConfiguration,
    adapter: ModelAdapter,
    started_at: str,
    completed_at: str,
    lifecycle_logger: StructuredLifecycleLogger | None = None,
    output_validator: Callable[[Any], Sequence[str]] | None = None,
    budget: TaskBudget | None = None,
    clock: Callable[[], str] | None = None,
) -> RuntimeObject:
    """Run one bounded model-backed reasoning unit and persist all evidence.

    Inputs are copied and validated before persistence. The model sees only the
    resolved Prompt, output contract, and supplied ContextPackage; it cannot call
    the repository-knowledge query API through this boundary.
    """

    agent = _plain_mapping(resolved_agent, "resolved_agent")
    package = _plain_mapping(context_package, "context_package")
    prompt_resource = _plain_mapping(prompt, "prompt")
    _validate_inputs(
        agent,
        package,
        prompt_resource,
        model_configuration,
        allow_reused_replay_context=_lineage_verified_replay_context(
            store, agent, package
        ),
    )
    assembled_input = _assemble_input(prompt_resource, package, agent["outputSchema"])

    correlation = CorrelationContext.from_runtime_object(agent)
    task_execution_id = agent["taskExecutionId"]
    repository_revision = package["repositoryRevision"]
    resource_refs = _resource_refs(agent, package)
    agent_provenance = {
        "actor": "agent-invocation-coordinator",
        "workflowExecutionId": correlation.workflow_execution_id,
        "taskExecutionId": task_execution_id,
        "repositoryRevision": repository_revision,
        "resourceRefs": resource_refs,
    }
    agent_record = {
        "apiVersion": "aep.dev/v1alpha1",
        "kind": "AgentInvocation",
        "id": invocation_id,
        "traceId": correlation.trace_id,
        "createdAt": started_at,
        "updatedAt": started_at,
        "provenance": agent_provenance,
        "taskExecutionId": task_execution_id,
        "resolvedAgentId": agent["id"],
        "contextPackageId": package["id"],
        "status": "RUNNING",
        "modelInvocationIds": [model_invocation_id],
        "toolInvocationIds": [],
        "outputSchemaValidation": "NOT_RUN",
        "startedAt": started_at,
    }
    if "modelSelectionDecisionId" in agent:
        agent_record["modelSelectionDecisionId"] = agent["modelSelectionDecisionId"]
    _validate_runtime(agent_record, "AgentInvocation")
    input_address = _content_address(assembled_input)
    model_provenance = {
        "actor": f"model-adapter:{model_configuration.provider}",
        "parentId": invocation_id,
        "workflowExecutionId": correlation.workflow_execution_id,
        "taskExecutionId": task_execution_id,
        "repositoryRevision": repository_revision,
        "resourceRefs": [deepcopy(dict(model_configuration.model_ref))],
    }
    model_record = {
        "apiVersion": "aep.dev/v1alpha1",
        "kind": "ModelInvocation",
        "id": model_invocation_id,
        "traceId": correlation.trace_id,
        "createdAt": started_at,
        "updatedAt": started_at,
        "provenance": model_provenance,
        "agentInvocationId": invocation_id,
        "modelRef": deepcopy(dict(model_configuration.model_ref)),
        "modelConfiguration": model_configuration.as_record(),
        "status": "RUNNING",
        "inputAddress": input_address,
        "schemaValidation": "NOT_RUN",
        "startedAt": started_at,
    }
    if "modelSelectionDecisionId" in agent:
        model_record["modelSelectionDecisionId"] = agent["modelSelectionDecisionId"]
    _validate_runtime(model_record, "ModelInvocation")

    existing_agent = store.get(invocation_id)
    if existing_agent is not None:
        _validate_existing_agent(existing_agent, agent_record)
        if existing_agent.get("status") in {"SUCCEEDED", "FAILED", "CANCELLED"}:
            return existing_agent
    existing_model = store.get(model_invocation_id)
    if existing_model is not None:
        if existing_agent is None or existing_model.get("agentInvocationId") != invocation_id:
            raise AgentInvocationContractError(
                f"ModelInvocation {model_invocation_id!r} already belongs to another invocation"
            )
        if existing_model.get("status") != "RUNNING":
            raise AgentInvocationContractError(
                f"ModelInvocation {model_invocation_id!r} is already terminal while its "
                "AgentInvocation is running"
            )

    effective_configuration = model_configuration
    budget_reservation = None
    if budget is not None:
        try:
            budget_reservation = budget.preflight(
                estimated_input_tokens=_context_input_tokens(package),
                configured_output_token_limit=model_configuration.token_limit,
                configured_provider_attempts=model_configuration.max_attempts,
                timestamp=started_at,
                invocation_pair_key=f"agent-invocation-pair:{invocation_id}",
            )
        except ExecutionBudgetExceeded:
            raise
        except ExecutionBudgetError as error:
            raise AgentInvocationContractError(str(error)) from error
        effective_configuration = model_configuration.with_budget_bounds(
            token_limit=budget_reservation.effective_output_token_limit,
            max_provider_attempts=budget_reservation.max_provider_attempts,
        )
    request = ModelRequest(
        configuration=effective_configuration,
        input=assembled_input,
        correlation=correlation,
    )

    pair = {
        "agentInvocationId": invocation_id,
        "modelInvocationId": model_invocation_id,
    }
    claimed, prior_pair = store.claim(
        f"agent-invocation-pair:{invocation_id}", pair
    )
    if not claimed:
        if dict(prior_pair) != pair:
            if budget is not None and not hasattr(budget, "_selection_reservation"):
                budget.release()
            raise AgentInvocationContractError(
                f"AgentInvocation {invocation_id!r} is claimed for a different "
                "ModelInvocation"
            )
        if budget is not None and not hasattr(budget, "_selection_reservation"):
            budget.release()
        current = store.get(invocation_id)
        return current if current is not None else agent_record
    if existing_model is not None:
        # A RUNNING child without an earlier pair claim has uncertain provider
        # state. Do not risk repeating that external side effect.
        if budget is not None:
            budget.release()
        return existing_agent

    try:
        saved_agent = store.create(
            agent_record, deterministic_key=f"agent-invocation:{invocation_id}"
        )
    except Exception:
        if budget is not None:
            budget.release()
        raise
    _validate_existing_agent(saved_agent, agent_record)
    if saved_agent.get("status") in {"SUCCEEDED", "FAILED", "CANCELLED"}:
        if budget is not None:
            budget.release()
        return saved_agent
    if saved_agent.get("status") != "RUNNING" or dict(saved_agent) != agent_record:
        if budget is not None:
            budget.release()
        raise AgentInvocationContractError(
            f"AgentInvocation {invocation_id!r} already exists with conflicting state"
        )
    _emit(lifecycle_logger, "AgentInvocationStarted", saved_agent, started_at)

    try:
        saved_model = store.create(
            model_record, deterministic_key=f"model-invocation:{model_invocation_id}"
        )
    except RuntimeObjectAlreadyExistsError as error:
        if budget is not None:
            budget.release()
        failure = {
            "class": "CONFIGURATION",
            "message": f"ModelInvocation identity conflict: {model_invocation_id}",
            "retryable": False,
        }
        failed_agent = store.update_status(
            invocation_id,
            "FAILED",
            expected_status="RUNNING",
            updated_at=completed_at,
            changes={"failure": failure},
        )
        _validate_runtime(failed_agent, "AgentInvocation")
        _emit(lifecycle_logger, "AgentInvocationFailed", failed_agent, completed_at)
        raise AgentInvocationContractError(failure["message"]) from error
    if dict(saved_model) != model_record:
        if budget is not None:
            budget.release()
        failure = {
            "class": "CONFIGURATION",
            "message": f"ModelInvocation identity conflict: {model_invocation_id}",
            "retryable": False,
        }
        failed_agent = store.update_status(
            invocation_id,
            "FAILED",
            expected_status="RUNNING",
            updated_at=completed_at,
            changes={"failure": failure},
        )
        _validate_runtime(failed_agent, "AgentInvocation")
        _emit(lifecycle_logger, "AgentInvocationFailed", failed_agent, completed_at)
        raise AgentInvocationContractError(
            failure["message"]
        )
    _emit(lifecycle_logger, "ModelInvocationStarted", saved_model, started_at)

    try:
        response = adapter.invoke(request)
    except ModelInvocationError as error:
        if clock is not None:
            completed_at = clock()
        failure = {
            "class": error.classification.value,
            "message": str(error) or error.code,
            "retryable": error.recoverable,
        }
        retry_eligible_at = error.provider_metadata.get("retryEligibleAt")
        if error.recoverable and isinstance(retry_eligible_at, str):
            failure["retryNotBefore"] = retry_eligible_at
        _emit_provider_decisions(
            lifecycle_logger, saved_model, error.provider_metadata, completed_at
        )
        budget_charge = _record_failed_budget_charge(
            budget, error, completed_at
        )
        failed_model_changes: dict[str, Any] = {
            "costSource": "UNAVAILABLE",
            "providerMetadata": {
                **deepcopy(dict(error.provider_metadata)),
                "errorCode": error.code,
            },
            "failure": failure,
            **_budget_changes(budget_reservation, budget_charge),
        }
        if error.completed_response is not None:
            failed_model_changes.update(_completed_accounting(error.completed_response))
            failed_model_changes["latencyMs"] = error.completed_response.latency_ms
            failed_model_changes["schemaValidation"] = "FAILED"
        failed_model = store.update_status(
            model_invocation_id,
            "FAILED",
            expected_status="RUNNING",
            updated_at=completed_at,
            changes=failed_model_changes,
        )
        _validate_runtime(failed_model, "ModelInvocation")
        _emit(lifecycle_logger, "ModelInvocationFailed", failed_model, completed_at)
        failed_agent_changes: dict[str, Any] = {
            "costSource": "UNAVAILABLE",
            "modelInvocationIds": [model_invocation_id],
            "failure": failure,
            **_budget_changes(budget_reservation, budget_charge),
        }
        if error.completed_response is not None:
            failed_agent_changes.update(_completed_accounting(error.completed_response))
        failed_agent = store.update_status(
            invocation_id,
            "FAILED",
            expected_status="RUNNING",
            updated_at=completed_at,
            changes=failed_agent_changes,
        )
        _validate_runtime(failed_agent, "AgentInvocation")
        _emit(lifecycle_logger, "AgentInvocationFailed", failed_agent, completed_at)
        return failed_agent

    if clock is not None:
        completed_at = clock()
    _emit_provider_decisions(
        lifecycle_logger, saved_model, response.provider_metadata, completed_at
    )
    budget_charge = _record_success_budget_charge(budget, response, completed_at)
    output, serialization_error = _json_output(response.output)
    validation_errors = (
        [serialization_error]
        if serialization_error is not None
        else _output_errors(output, agent["outputSchema"])
    )
    if not validation_errors and output_validator is not None:
        try:
            validation_errors.extend(output_validator(output))
        except Exception as error:
            failure = {
                "class": "EVALUATION",
                "message": "output validator failed",
                "retryable": False,
            }
            failed_model_changes: dict[str, Any] = {
                "costSource": response.cost_source or ("EXACT" if response.cost is not None else "UNAVAILABLE"),
                "tokenUsage": response.usage.as_record(),
                "latencyMs": response.latency_ms,
                "providerMetadata": deepcopy(dict(response.provider_metadata)),
                "schemaValidation": "FAILED",
                "failure": failure,
                **_budget_changes(budget_reservation, budget_charge),
            }
            if serialization_error is None:
                failed_model_changes["outputAddress"] = _content_address(output)
            if response.cost is not None:
                failed_model_changes["cost"] = response.cost
            failed_model = store.update_status(
                model_invocation_id,
                "FAILED",
                expected_status="RUNNING",
                updated_at=completed_at,
                changes=failed_model_changes,
            )
            _validate_runtime(failed_model, "ModelInvocation")
            _emit(lifecycle_logger, "ModelInvocationFailed", failed_model, completed_at)
            failed_agent_changes: dict[str, Any] = {
                "costSource": response.cost_source or ("EXACT" if response.cost is not None else "UNAVAILABLE"),
                "modelInvocationIds": [model_invocation_id],
                "outputSchemaValidation": "FAILED",
                "tokenUsage": response.usage.as_record(),
                "failure": failure,
                **_budget_changes(budget_reservation, budget_charge),
            }
            if serialization_error is None:
                failed_agent_changes["output"] = output
            if response.cost is not None:
                failed_agent_changes["cost"] = response.cost
            failed_agent = store.update_status(
                invocation_id,
                "FAILED",
                expected_status="RUNNING",
                updated_at=completed_at,
                changes=failed_agent_changes,
            )
            _validate_runtime(failed_agent, "AgentInvocation")
            _emit(lifecycle_logger, "AgentInvocationFailed", failed_agent, completed_at)
            raise AgentInvocationContractError(failure["message"]) from error
    validation = "FAILED" if validation_errors else "PASSED"
    model_changes: dict[str, Any] = {
        "costSource": response.cost_source or ("EXACT" if response.cost is not None else "UNAVAILABLE"),
        "tokenUsage": response.usage.as_record(),
        "latencyMs": response.latency_ms,
        "providerMetadata": deepcopy(dict(response.provider_metadata)),
        "schemaValidation": validation,
        **_budget_changes(budget_reservation, budget_charge),
    }
    if serialization_error is None:
        model_changes["outputAddress"] = _content_address(output)
    if response.cost is not None:
        model_changes["cost"] = response.cost
    completed_model = store.update_status(
        model_invocation_id,
        "SUCCEEDED",
        expected_status="RUNNING",
        updated_at=completed_at,
        changes=model_changes,
    )
    _validate_runtime(completed_model, "ModelInvocation")
    _emit(lifecycle_logger, "ModelInvocationCompleted", completed_model, completed_at)

    agent_changes: dict[str, Any] = {
        "costSource": response.cost_source or ("EXACT" if response.cost is not None else "UNAVAILABLE"),
        "modelInvocationIds": [model_invocation_id],
        "outputSchemaValidation": validation,
        "tokenUsage": response.usage.as_record(),
        **_budget_changes(budget_reservation, budget_charge),
    }
    if serialization_error is None:
        agent_changes["output"] = output
    if response.cost is not None:
        agent_changes["cost"] = response.cost
    if validation_errors:
        agent_changes["failure"] = {
            "class": "EVALUATION",
            "message": "structured output does not match outputSchema: "
            + "; ".join(validation_errors),
            "retryable": False,
        }
    status = "FAILED" if validation_errors else "SUCCEEDED"
    completed_agent = store.update_status(
        invocation_id,
        status,
        expected_status="RUNNING",
        updated_at=completed_at,
        changes=agent_changes,
    )
    _validate_runtime(completed_agent, "AgentInvocation")
    _emit(
        lifecycle_logger,
        "AgentInvocationFailed" if validation_errors else "AgentInvocationCompleted",
        completed_agent,
        completed_at,
    )
    return completed_agent


def _context_input_tokens(package: Mapping[str, Any]) -> int:
    """Use the immutable ContextPackage count as the known minimum input."""

    value = package.get("tokenCount")
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    return 1


def _attempt_count(metadata: Mapping[str, Any]) -> int:
    """Preserve an explicit zero so a deferred request is not charged."""

    value = metadata.get("attemptCount", 1)
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return 1


def _budget_changes(
    reservation: Any, charge: Mapping[str, Any] | None
) -> dict[str, Any]:
    changes: dict[str, Any] = {}
    if reservation is not None and reservation.effective_output_token_limit is not None:
        changes["effectiveOutputTokenLimit"] = reservation.effective_output_token_limit
    if reservation is not None and reservation.max_provider_attempts is not None:
        changes["effectiveProviderAttemptLimit"] = reservation.max_provider_attempts
    if charge is not None:
        changes["budgetCharge"] = deepcopy(dict(charge))
    return changes


def _completed_accounting(response: ModelResponse) -> dict[str, Any]:
    changes = {
        "tokenUsage": response.usage.as_record(),
        "costSource": response.cost_source or ("EXACT" if response.cost is not None else "UNAVAILABLE"),
    }
    if response.cost is not None:
        changes["cost"] = response.cost
    return changes


def _record_failed_budget_charge(
    budget: TaskBudget | None,
    error: ModelInvocationError,
    completed_at: str,
) -> dict[str, Any] | None:
    if budget is None:
        return None
    attempt_count = _attempt_count(error.provider_metadata)
    if error.completed_response is not None:
        response = error.completed_response
        return budget.record(
            input_tokens=response.usage.input_tokens,
            output_tokens=response.usage.output_tokens,
            latency_ms=response.latency_ms,
            cost=response.cost,
            cost_status=response.cost_source,
            invocation_count=attempt_count,
            unreconciled_dispatched_attempts=max(0, attempt_count - 1),
            timestamp=completed_at,
        )
    return budget.record(
        input_tokens=0,
        output_tokens=0,
        latency_ms=0,
        cost=None,
        cost_status="UNAVAILABLE",
        invocation_count=attempt_count,
        unreconciled_dispatched_attempts=attempt_count,
        timestamp=completed_at,
    )


def _record_success_budget_charge(
    budget: TaskBudget | None,
    response: ModelResponse,
    completed_at: str,
) -> dict[str, Any] | None:
    if budget is None:
        return None
    attempt_count = _attempt_count(response.provider_metadata)
    return budget.record(
        input_tokens=response.usage.input_tokens,
        output_tokens=response.usage.output_tokens,
        latency_ms=response.latency_ms,
        cost=response.cost,
        cost_status=response.cost_source,
        invocation_count=attempt_count,
        unreconciled_dispatched_attempts=max(0, attempt_count - 1),
        timestamp=completed_at,
    )


def _validate_inputs(
    agent: dict[str, Any],
    package: dict[str, Any],
    prompt: dict[str, Any],
    configuration: ModelConfiguration,
    *,
    allow_reused_replay_context: bool = False,
) -> None:
    _validate_runtime(agent, "ResolvedAgent")
    _validate_runtime(package, "ContextPackage")
    try:
        agent_context = CorrelationContext.from_runtime_object(agent)
        package_context = CorrelationContext.from_runtime_object(package)
    except ObservabilityContractError as error:
        raise AgentInvocationContractError(
            f"invalid invocation correlation: {error}"
        ) from error
    if agent_context != package_context and not allow_reused_replay_context:
        raise AgentInvocationContractError(
            "ResolvedAgent and ContextPackage must share trace, WorkflowExecution, "
            "and TaskExecution identities"
        )
    if _resource_ref(prompt) != agent["promptRef"]:
        raise AgentInvocationContractError(
            "prompt must match the immutable ResolvedAgent.promptRef"
        )
    if dict(configuration.model_ref) != agent["modelRef"]:
        raise AgentInvocationContractError(
            "model_configuration must match the immutable ResolvedAgent.modelRef"
        )
    if dict(configuration.parameters) != agent.get("modelParameters", {}):
        raise AgentInvocationContractError(
            "model_configuration parameters must match ResolvedAgent.modelParameters"
        )
    if "modelConfiguration" in agent and configuration.as_record() != agent["modelConfiguration"]:
        raise AgentInvocationContractError(
            "model_configuration must match ResolvedAgent.modelConfiguration"
        )
    try:
        Draft202012Validator.check_schema(agent["outputSchema"])
    except (SchemaError, TypeError) as error:
        raise AgentInvocationContractError(
            f"ResolvedAgent.outputSchema is invalid: {error}"
        ) from error


def _lineage_verified_replay_context(
    store: RuntimeObjectStore,
    agent: Mapping[str, Any],
    package: Mapping[str, Any],
) -> bool:
    """Allow source-owned context only for a replay's exact inherited package."""
    try:
        current = CorrelationContext.from_runtime_object(agent)
        historical = CorrelationContext.from_runtime_object(package)
    except ObservabilityContractError:
        return False
    if (
        current.workflow_execution_id == historical.workflow_execution_id
        or current.task_execution_id is None
        or historical.task_execution_id is None
    ):
        return False

    replay = store.get(current.workflow_execution_id)
    if not isinstance(replay, Mapping) or replay.get("kind") != "WorkflowExecution":
        return False
    source_id = replay.get("sourceExecutionId")
    replay_provenance = replay.get("replayProvenance")
    if (
        not isinstance(source_id, str)
        or historical.workflow_execution_id != source_id
        or not isinstance(replay_provenance, Mapping)
        or replay_provenance.get("sourceExecutionId") != source_id
    ):
        return False

    context_id = package.get("id")
    task_ref = package.get("taskRef")
    identities = replay_provenance.get("contextIdentities")
    if (
        not isinstance(context_id, str)
        or not isinstance(task_ref, Mapping)
        or not isinstance(identities, (list, tuple))
    ):
        return False
    expected = next((
        entry for entry in identities
        if isinstance(entry, Mapping)
        and entry.get("sourceContextPackageId") == context_id
        and entry.get("mode") == "reuse"
    ), None)
    if not isinstance(expected, Mapping):
        return False
    try:
        if expected.get("identity") != context_identity(package):
            return False
    except (TypeError, ValueError):
        return False

    source = store.get(source_id)
    source_task = store.get(historical.task_execution_id)
    current_task = store.get(current.task_execution_id)
    if (
        not isinstance(source, Mapping)
        or not isinstance(source_task, Mapping)
        or not isinstance(current_task, Mapping)
    ):
        return False
    source_task_ids = source.get("taskExecutionIds")
    if (
        not isinstance(source_task_ids, (list, tuple))
        or historical.task_execution_id not in source_task_ids
        or source_task.get("kind") != "TaskExecution"
        or source_task.get("workflowExecutionId") != source_id
        or source.get("traceId") != historical.trace_id
        or source_task.get("traceId") != historical.trace_id
        or source_task.get("contextPackageId") != context_id
        or source_task.get("taskRef") != dict(task_ref)
        or current_task.get("kind") != "TaskExecution"
        or current_task.get("workflowExecutionId") != current.workflow_execution_id
        or replay.get("traceId") != current.trace_id
        or current_task.get("traceId") != current.trace_id
        or current_task.get("taskRef") != dict(task_ref)
        or current_task.get("contextPackageId") != context_id
    ):
        return False
    return True


def _validate_existing_agent(
    existing: Mapping[str, Any], expected: Mapping[str, Any]
) -> None:
    fields = (
        "id",
        "traceId",
        "taskExecutionId",
        "resolvedAgentId",
        "contextPackageId",
        "modelInvocationIds",
    )
    if any(existing.get(field) != expected[field] for field in fields):
        raise AgentInvocationContractError(
            f"AgentInvocation {expected['id']!r} already exists for different inputs"
        )


def _assemble_input(
    prompt: Mapping[str, Any], package: Mapping[str, Any], output_schema: Any
) -> dict[str, Any]:
    spec = prompt.get("spec")
    if not isinstance(spec, Mapping):
        raise AgentInvocationContractError("Prompt.spec must be an object")
    return {
        "prompt": _plain(spec),
        "contextPackage": {
            "id": package["id"],
            "repositoryRevision": package["repositoryRevision"],
            "elements": _plain(package["elements"]),
        },
        "outputSchema": _plain(output_schema),
    }


def _output_errors(output: Any, schema: Mapping[str, Any]) -> list[str]:
    errors = sorted(
        Draft202012Validator(schema).iter_errors(output),
        key=lambda error: (list(error.absolute_path), error.message),
    )
    messages = []
    for error in errors:
        parts = list(error.absolute_path)
        if error.validator == "required":
            missing = error.message.split("'", 2)
            if len(missing) >= 2:
                parts.append(missing[1])
        messages.append(f"{_json_path(parts)}: {error.message}")
    return messages


def _resource_ref(resource: Mapping[str, Any]) -> dict[str, str]:
    if resource.get("kind") != "Prompt" or not isinstance(resource.get("metadata"), Mapping):
        raise AgentInvocationContractError("prompt must be a versioned Prompt Resource")
    metadata = resource["metadata"]
    ref = {"kind": "Prompt", "name": metadata.get("name"), "version": metadata.get("version")}
    if not all(isinstance(value, str) and value for value in ref.values()):
        raise AgentInvocationContractError("prompt must be a versioned Prompt Resource")
    return ref


def _resource_refs(agent: Mapping[str, Any], package: Mapping[str, Any]) -> list[dict[str, str]]:
    refs: dict[tuple[str, str, str], dict[str, str]] = {}
    for runtime_object in (agent, package):
        provenance = runtime_object.get("provenance")
        candidates = provenance.get("resourceRefs", ()) if isinstance(provenance, Mapping) else ()
        for candidate in candidates:
            if not isinstance(candidate, Mapping):
                continue
            key = tuple(candidate.get(field) for field in ("kind", "name", "version"))
            if all(isinstance(part, str) and part for part in key):
                refs[key] = {"kind": key[0], "name": key[1], "version": key[2]}
    return [refs[key] for key in sorted(refs)]


def _content_address(value: Any) -> str:
    canonical = json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    )
    return "sha256:" + sha256(canonical.encode("utf-8")).hexdigest()


def _json_output(value: Any) -> tuple[Any, str | None]:
    normalized = _plain(value)
    try:
        json.dumps(normalized, allow_nan=False)
    except (TypeError, ValueError) as error:
        return None, f"$: provider output is not JSON-compatible: {error}"
    return normalized, None


def _plain_mapping(value: Mapping[str, Any], field: str) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise AgentInvocationContractError(f"{field} must be a mapping")
    normalized = _plain(value)
    if not isinstance(normalized, dict):
        raise AgentInvocationContractError(f"{field} must be a mapping")
    return normalized


def _plain(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    return deepcopy(value)


def _json_path(parts: Any) -> str:
    path = "$"
    for part in parts:
        path += f"[{part}]" if isinstance(part, int) else f".{part}"
    return path


def _emit(
    logger: StructuredLifecycleLogger | None,
    event_name: str,
    runtime_object: Mapping[str, Any],
    timestamp: str,
) -> None:
    if logger is not None:
        logger.emit(
            event_name=event_name,
            service="workflow-runtime",
            runtime_object=runtime_object,
            emitted_at=timestamp,
        )


def _emit_provider_decisions(
    logger: StructuredLifecycleLogger | None,
    runtime_object: Mapping[str, Any],
    metadata: Mapping[str, Any],
    timestamp: str,
) -> None:
    if logger is None:
        return
    attempts = metadata.get("attempts")
    if not isinstance(attempts, (list, tuple)):
        attempts = ()
    for attempt in attempts:
        if not isinstance(attempt, Mapping):
            continue
        logger.emit(
            event_name="ModelRequestAdmitted",
            service="model-runtime",
            runtime_object=runtime_object,
            emitted_at=timestamp,
            attributes=attempt,
        )
        if attempt.get("coordinatorDelayMs", 0) or attempt.get("code") == "rate_limit":
            logger.emit(
                event_name="ModelRequestThrottled",
                service="model-runtime",
                runtime_object=runtime_object,
                emitted_at=timestamp,
                attributes=attempt,
            )
        decision = attempt.get("retryDecision")
        event_name = (
            "ModelRetryScheduled"
            if decision == "scheduled"
            else "ModelRetrySuppressed"
            if decision in {"suppressed", "deferred"}
            else None
        )
        if event_name is not None:
            logger.emit(
                event_name=event_name,
                service="model-runtime",
                runtime_object=runtime_object,
                emitted_at=timestamp,
                attributes=attempt,
            )
    if metadata.get("retryDecision") == "deferred" and not attempts:
        logger.emit(
            event_name="ModelRetrySuppressed",
            service="model-runtime",
            runtime_object=runtime_object,
            emitted_at=timestamp,
            attributes=metadata,
        )


def _validate_runtime(value: Mapping[str, Any], kind: str) -> None:
    errors = sorted(
        _runtime_validator(kind).iter_errors(dict(value)),
        key=lambda error: (list(error.absolute_path), error.message),
    )
    if errors:
        error = errors[0]
        raise AgentInvocationContractError(
            f"invalid {kind} at {_json_path(error.absolute_path)}: {error.message}"
        )


@cache
def _runtime_validator(kind: str) -> Draft202012Validator:
    schema_root = Path(__file__).parents[2] / "schemas"
    paths = (
        schema_root / "resources" / "v1" / "resource-definitions.schema.json",
        schema_root / "resources" / "v1" / "relationship-retrieval.schema.json",
        schema_root / "runtime" / "v1" / "relationship-report.schema.json",
        schema_root / "runtime" / "v1" / "runtime-definitions.schema.json",
        schema_root / "runtime" / "v1" / f"{kind.lower()}.schema.json",
    )
    schemas = [json.loads(path.read_text(encoding="utf-8")) for path in paths]
    registry = Registry().with_resources(
        (
            schema["$id"],
            SchemaResource.from_contents(schema, default_specification=DRAFT202012),
        )
        for schema in schemas
    )
    return Draft202012Validator(schemas[-1], registry=registry)
