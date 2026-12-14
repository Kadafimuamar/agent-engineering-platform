"""Shared bounded HTTPS Responses execution, quota admission, and safe evidence.

Vendor adapters own translation and classification. This module owns the one
retry loop and never chooses a model or retrieves repository context.
"""
from __future__ import annotations

from abc import abstractmethod
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path
from threading import Event, Lock, Thread
import time
from typing import Any, Protocol
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from aep.model_invocation import ModelAdapter, ModelErrorClass, ModelInvocationError, ModelRequest, ModelResponse
from aep.model_rate_limits import CoordinatorStateError, ProcessLocalModelAdmissionCoordinator

_MAX_RESPONSE_BYTES = 2 * 1024 * 1024
_READ_CHUNK_BYTES = 64 * 1024
_MAX_BACKOFF_MS = 60_000

class ProviderConfig(Protocol):
    api_key: str
    api_url: str

class ModelProviderConfigurationError(ValueError):
    """Safe fail-fast error for unsupported or incomplete live configuration."""


@dataclass(frozen=True)
class ProviderHttpResponse:
    status: int
    headers: Mapping[str, str]
    body: bytes


class ProviderHttpTransport(Protocol):
    def request(
        self,
        *,
        url: str,
        headers: Mapping[str, str],
        body: bytes,
        timeout_ms: int,
    ) -> ProviderHttpResponse: ...


class UrllibProviderTransport:
    """Deadline-bound HTTPS transport that never follows redirects."""

    def __init__(self, *, max_response_bytes: int = _MAX_RESPONSE_BYTES) -> None:
        if type(max_response_bytes) is not int or max_response_bytes < 1:
            raise ValueError("provider response limit must be a positive integer")
        self._max_response_bytes = max_response_bytes
        self._opener = build_opener(_NoRedirectHandler())

    def request(
        self,
        *,
        url: str,
        headers: Mapping[str, str],
        body: bytes,
        timeout_ms: int,
    ) -> ProviderHttpResponse:
        if timeout_ms < 1:
            raise TimeoutError("provider request timed out")
        request = Request(url, data=body, headers=dict(headers), method="POST")
        completed = Event()
        cancelled = Event()
        active_response: list[Any] = []
        outcome: list[tuple[str, ProviderHttpResponse | None]] = []

        def run() -> None:
            try:
                result = self._request_sync(
                    request,
                    timeout_ms=timeout_ms,
                    cancelled=cancelled,
                    active_response=active_response,
                )
            except TimeoutError:
                outcome.append(("timeout", None))
            except Exception:
                outcome.append(("failure", None))
            else:
                outcome.append(("response", result))
            finally:
                completed.set()

        worker = Thread(target=run, name="aep-model-http", daemon=True)
        worker.start()
        if not completed.wait(timeout_ms / 1000):
            cancelled.set()
            if active_response:
                try:
                    active_response[0].close()
                except Exception:
                    pass
            raise TimeoutError("provider request timed out")

        kind, result = outcome[0]
        if kind == "timeout":
            raise TimeoutError("provider request timed out")
        if kind == "failure" or result is None:
            raise ConnectionError("provider transport failed")
        return result

    def _request_sync(
        self,
        request: Request,
        *,
        timeout_ms: int,
        cancelled: Event,
        active_response: list[Any],
    ) -> ProviderHttpResponse:
        try:
            with self._opener.open(
                request, timeout=max(0.001, timeout_ms / 1000)
            ) as response:
                active_response.append(response)
                payload = _read_bounded(response, cancelled, max_bytes=self._max_response_bytes)
                return ProviderHttpResponse(
                    status=int(response.status),
                    headers=dict(response.headers.items()),
                    body=payload,
                )
        except HTTPError as error:
            with error:
                active_response.append(error)
                payload = _read_bounded(error, cancelled, max_bytes=self._max_response_bytes)
                return ProviderHttpResponse(
                    status=int(error.code),
                    headers=dict(error.headers.items()) if error.headers else {},
                    body=payload,
                )
        except (TimeoutError, URLError) as error:
            if isinstance(error, URLError) and not isinstance(error.reason, TimeoutError):
                raise ConnectionError("provider transport failed") from None
            raise TimeoutError("provider request timed out") from None


class _NoRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _read_bounded(response: Any, cancelled: Event, *, max_bytes: int = _MAX_RESPONSE_BYTES) -> bytes:
    chunks: list[bytes] = []
    size = 0
    read = getattr(response, "read1", None) or response.read
    while True:
        if cancelled.is_set():
            raise TimeoutError("provider request timed out")
        chunk = read(min(_READ_CHUNK_BYTES, max_bytes + 1 - size))
        if cancelled.is_set():
            raise TimeoutError("provider request timed out")
        if not chunk:
            return b"".join(chunks)
        chunks.append(chunk)
        size += len(chunk)
        if size > max_bytes:
            raise ValueError("provider response exceeded size limit")


def _request_id(headers: Mapping[str, str]) -> str | None:
    for key, value in headers.items():
        if key.casefold() in {"x-request-id", "request-id"} and isinstance(value, str):
            return _safe_provider_id(value)
    return None


def _safe_provider_id(value: Any) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    digest = sha256(value.encode("utf-8", errors="replace")).hexdigest()
    return f"redacted:sha256:{digest}"


def _retry_after_ms(headers: Mapping[str, str]) -> int:
    for key, value in headers.items():
        if key.casefold() == "retry-after":
            parsed = _parsed_retry_after_ms(value)
            return parsed if parsed is not None else 0
    return 0


def _parsed_retry_after_ms(value: Any, now: datetime | None = None) -> int | None:
    try:
        seconds = float(value)
        if not isfinite(seconds):
            return None
        return max(0, round(seconds * 1000))
    except (OverflowError, TypeError, ValueError):
        try:
            parsed = parsedate_to_datetime(value)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return max(0, round((parsed - (now or datetime.now(timezone.utc))).total_seconds() * 1000))
        except (OverflowError, TypeError, ValueError, AttributeError):
            return None


def _backoff_ms(base_ms: int, attempt: int, jitter: float) -> int:
    safe_jitter = min(1.0, max(0.0, jitter if isfinite(jitter) else 0.0))
    exponential = min(_MAX_BACKOFF_MS, base_ms * (2 ** max(0, attempt - 1)))
    return min(_MAX_BACKOFF_MS, round(exponential * (1 + safe_jitter / 2)))


def _future_timestamp(now: datetime, delay_ms: int) -> str:
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    try:
        value = now.astimezone(timezone.utc) + timedelta(milliseconds=delay_ms)
    except OverflowError:
        value = datetime.max.replace(tzinfo=timezone.utc)
    return value.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _safe_rate_limit_evidence(
    response: ProviderHttpResponse | None,
    classify: Callable[[ProviderHttpResponse], ModelInvocationError | None] | None = None,
    *, now: datetime | None = None,
) -> dict[str, Any]:
    if response is None:
        return {}
    evidence: dict[str, Any] = {"httpStatus": response.status}
    retry_after_header = next(
        (
            value
            for key, value in response.headers.items()
            if key.casefold() == "retry-after"
        ),
        None,
    )
    retry_after = _parsed_retry_after_ms(retry_after_header, now)
    evidence["retryAfterReceived"] = retry_after_header is not None
    if retry_after is not None:
        evidence["retryAfterMs"] = retry_after
    header_fields = {
        "x-ratelimit-limit-requests": "limitRequests",
        "x-ratelimit-remaining-requests": "remainingRequests",
        "x-ratelimit-limit-tokens": "limitTokens",
        "x-ratelimit-remaining-tokens": "remainingTokens",
        "x-ratelimit-reset-requests": "resetRequestsMs",
        "x-ratelimit-reset-tokens": "resetTokensMs",
    }
    for key, raw in response.headers.items():
        field = header_fields.get(key.casefold())
        if field is None or not isinstance(raw, str):
            continue
        parsed = _numeric_hint_ms(raw) if field.startswith("reset") else _integer_hint(raw)
        if parsed is not None:
            evidence[field] = parsed
    failure = classify(response) if classify is not None else None
    if failure is not None:
        for key in ("providerErrorReason", "rateLimitScope", "limitSource"):
            if key in failure.provider_metadata:
                evidence[key] = failure.provider_metadata[key]
    return evidence


def _integer_hint(value: str) -> int | None:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed >= 0 else None


def _numeric_hint_ms(value: str) -> int | None:
    normalized = value.strip().casefold()
    multiplier = 1000
    if normalized.endswith("ms"):
        normalized, multiplier = normalized[:-2], 1
    elif normalized.endswith("s"):
        normalized = normalized[:-1]
    try:
        parsed = float(normalized)
    except (OverflowError, TypeError, ValueError):
        return None
    if not isfinite(parsed) or parsed < 0:
        return None
    scaled = parsed * multiplier
    return round(scaled) if isfinite(scaled) else None


def _remaining_ms(deadline: float, now: float) -> int:
    remaining = round((deadline - now) * 1000)
    if remaining < 1:
        raise ModelInvocationError(
            "model provider request timed out",
            classification=ModelErrorClass.RECOVERABLE,
            code="timeout",
        )
    return remaining


def _non_negative_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _coordinator_unavailable(
    requested_model: str, attempts: list[dict[str, Any]], *, provider: str
) -> ModelInvocationError:
    return ModelInvocationError(
        "model rate-limit coordinator state is unavailable",
        classification=ModelErrorClass.RECOVERABLE,
        code="coordinator_unavailable",
        provider_metadata={
            "provider": provider,
            "requestedModel": requested_model,
            "attemptCount": len(attempts),
            "attempts": attempts,
            "retryDecision": "suppressed",
        },
    )


def _failure(
    code: str, *, recoverable: bool, metadata: Mapping[str, Any] | None = None
) -> ModelInvocationError:
    messages = {
        "timeout": "model provider request timed out",
        "rate_limit": "model provider rate limit exceeded",
        "provider_unavailable": "model provider is unavailable",
        "authentication": "model provider authentication failed",
        "authorization": "model provider authorization failed",
        "quota": "model provider quota is exhausted",
        "billing": "model provider billing action is required",
        "invalid_request": "model provider rejected an invalid request",
        "unsupported_model": "model provider model is unsupported",
        "provider_error": "model provider rejected the request",
    }
    return ModelInvocationError(
        messages[code],
        classification=ModelErrorClass.RECOVERABLE if recoverable else ModelErrorClass.PERMANENT,
        code=code,
        provider_metadata=metadata,
    )


class BoundedResponsesAdapter(ModelAdapter):
    """One deadline and retry loop shared by explicit provider adapters."""

    provider: str

    def __init__(
        self,
        config: ProviderConfig,
        *,
        transport: ProviderHttpTransport | None = None,
        monotonic_clock: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], None] = time.sleep,
        wall_clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
        jitter: Callable[[], float] = lambda: 0.5,
        coordinator: ProcessLocalModelAdmissionCoordinator | None = None,
        coordinator_state_root: Path | None = None,
        wall_time: Callable[[], float] = time.time,
    ) -> None:
        self._config = config
        self._transport = transport or UrllibProviderTransport()
        self._monotonic = monotonic_clock
        self._sleep = sleeper
        self._wall_clock = wall_clock
        self._jitter = jitter
        self._coordinator = coordinator
        self._coordinator_state_root = coordinator_state_root
        self._wall_time = wall_time
        self._coordinators: dict[
            tuple[Any, ...], ProcessLocalModelAdmissionCoordinator
        ] = {}
        self._coordinators_lock = Lock()

    def readiness(self) -> dict[str, Any]:
        """Return a credential-free local configuration diagnostic."""

        return {"status": "READY", "provider": self.provider, "apiUrl": self._config.api_url}

    def matches_runtime_scope(self, other: "BoundedResponsesAdapter") -> bool:
        """Allow replay to retain live quota state for the same trusted scope."""
        return (
            type(self) is type(other)
            and self._config == other._config
            and self._coordinator_state_root == other._coordinator_state_root
        )

    def share_admission_state(self, other: "BoundedResponsesAdapter") -> None:
        """Keep one coordinator pool even when replay replaces the transport."""
        if not self.matches_runtime_scope(other):
            raise ValueError("provider admission scopes do not match")
        self._coordinators = other._coordinators
        self._coordinators_lock = other._coordinators_lock
        self._coordinator = other._coordinator

    def _coordinator_state_key(self, key: tuple[Any, ...]) -> str:
        return json.dumps(key, separators=(",", ":"))

    @abstractmethod
    def _encode_request(self, request: ModelRequest) -> bytes: ...

    @abstractmethod
    def _decode_response(self, response: ProviderHttpResponse, request: ModelRequest, latency_ms: int) -> ModelResponse: ...

    @abstractmethod
    def _http_failure(self, response: ProviderHttpResponse) -> ModelInvocationError | None: ...

    def invoke(self, request: ModelRequest) -> ModelResponse:
        configuration = request.configuration
        preparation_started = self._monotonic()
        encoded = self._encode_request(request)
        timeout_ms = configuration.timeout_ms
        if timeout_ms is None:
            raise ValueError("adapter preflight must require timeoutMs")
        deadline = preparation_started + timeout_ms / 1000
        attempts: list[dict[str, Any]] = []
        started = self._monotonic()
        estimated_input_tokens = max(1, (len(encoded) + 3) // 4)
        requests_per_minute = int(
            configuration.rate_limit_policy["requestsPerMinute"]
        )
        tokens_per_minute = int(configuration.rate_limit_policy["tokensPerMinute"])
        coordinator = self._coordinator
        if coordinator is None:
            key = (self.provider, self._config.api_url.rstrip('/'), configuration.model,
                   configuration.provider_routing.get('endpoint'), requests_per_minute, tokens_per_minute)
            with self._coordinators_lock:
                coordinator = self._coordinators.setdefault(
                    key,
                    ProcessLocalModelAdmissionCoordinator(
                        requests_per_minute=requests_per_minute,
                        tokens_per_minute=tokens_per_minute,
                        state_path=(
                            self._coordinator_state_root
                            / (
                                sha256(
                                    (
                                        self._coordinator_state_key(key)
                                    ).encode("utf-8")
                                ).hexdigest()
                                + ".json"
                            )
                            if self._coordinator_state_root is not None
                            else None
                        ),
                        wall_clock=self._wall_time,
                    ),
                )

        for attempt in range(1, configuration.max_attempts + 1):
            admitted_at = self._monotonic()
            try:
                admission = coordinator.admit(
                    now=admitted_at,
                    deadline=deadline,
                    estimated_input_tokens=estimated_input_tokens,
                    output_token_allowance=configuration.token_limit or 0,
                )
            except CoordinatorStateError:
                raise _coordinator_unavailable(configuration.model, attempts, provider=self.provider) from None
            admission_evidence = {
                "estimatedInputTokens": admission.estimated_input_tokens,
                "outputTokenAllowance": configuration.token_limit or 0,
                "reservedTokens": admission.reserved_tokens,
                "coordinatorDelayMs": admission.delay_ms,
            }
            if not admission.admitted:
                eligible = _future_timestamp(self._wall_clock(), admission.delay_ms)
                raise ModelInvocationError(
                    "model provider retry is deferred beyond the invocation deadline",
                    classification=ModelErrorClass.RECOVERABLE,
                    code="rate_limit_deferred",
                    provider_metadata={
                        "provider": self.provider,
                        "requestedModel": configuration.model,
                        "attemptCount": len(attempts),
                        "attempts": attempts,
                        **admission_evidence,
                        "delaySource": "coordinator",
                        "retryEligibleAt": eligible,
                        "retryDecision": "deferred",
                    },
                ) from None
            if admission.delay_ms:
                self._sleep(admission.delay_ms / 1000)
            while True:
                rechecked_at = self._monotonic()
                try:
                    recheck = coordinator.revalidate(
                        now=rechecked_at, deadline=deadline
                    )
                except CoordinatorStateError:
                    raise _coordinator_unavailable(
                        configuration.model, attempts, provider=self.provider
                    ) from None
                if not recheck.admitted:
                    additional_delay = recheck.delay_ms
                    eligible = _future_timestamp(
                        self._wall_clock(), additional_delay
                    )
                    admission_evidence["coordinatorDelayMs"] += additional_delay
                    raise ModelInvocationError(
                        "model provider retry is deferred beyond the invocation deadline",
                        classification=ModelErrorClass.RECOVERABLE,
                        code="rate_limit_deferred",
                        provider_metadata={
                            "provider": self.provider,
                            "requestedModel": configuration.model,
                            "attemptCount": len(attempts),
                            "attempts": attempts,
                            **admission_evidence,
                            "delaySource": "coordinator-recheck",
                            "retryEligibleAt": eligible,
                            "retryDecision": "deferred",
                        },
                    ) from None
                if not recheck.delay_ms:
                    break
                admission_evidence["coordinatorDelayMs"] += recheck.delay_ms
                self._sleep(recheck.delay_ms / 1000)
            try:
                remaining_ms = _remaining_ms(deadline, self._monotonic())
            except ModelInvocationError:
                raise ModelInvocationError(
                    "model provider request timed out", classification=ModelErrorClass.RECOVERABLE,
                    code="timeout", provider_metadata={"provider": self.provider,
                        "requestedModel": configuration.model, "attemptCount": len(attempts), "attempts": attempts},
                ) from None
            try:
                response = self._transport.request(
                    url=self._config.api_url.rstrip("/") + "/responses",
                    headers={
                        "Authorization": f"Bearer {self._config.api_key}",
                        "Content-Type": "application/json",
                    },
                    body=encoded,
                    timeout_ms=remaining_ms,
                )
            except TimeoutError:
                failure = _failure("timeout", recoverable=True)
                response = None
            except Exception:
                failure = _failure("provider_unavailable", recoverable=True)
                response = None
            else:
                failure = self._http_failure(response)
                if failure is None:
                    try:
                        parsed = self._decode_response(response, request, round((self._monotonic() - started) * 1000))
                        request_id = parsed.provider_metadata.get("requestId")
                        result = replace(parsed, provider_metadata={
                            **dict(parsed.provider_metadata),
                            "provider": self.provider,
                            "requestedModel": configuration.model,
                            "attemptCount": attempt,
                            "attempts": [*attempts, {
                                "attempt": attempt, "code": "succeeded", "requestId": request_id,
                                **admission_evidence, "retryDecision": "terminal",
                            }],
                            **admission_evidence, "retryDecision": "terminal",
                        })
                        try:
                            coordinator.observe_success(
                                now=self._monotonic(), reserved_tokens=admission.reserved_tokens,
                                actual_input_tokens=parsed.usage.input_tokens,
                                actual_output_tokens=parsed.usage.output_tokens,
                                reservation_id=admission.reservation_id,
                            )
                        except CoordinatorStateError:
                            raise _coordinator_unavailable(configuration.model, [*attempts, {"attempt": attempt}], provider=self.provider) from None
                        return result
                    except ModelInvocationError as error:
                        failure = error

            request_id = _request_id(response.headers) if response is not None else None
            if request_id is None:
                candidate = failure.provider_metadata.get("requestId")
                request_id = candidate if isinstance(candidate, str) else None
            http_evidence = _safe_rate_limit_evidence(response, self._http_failure, now=self._wall_clock())
            attempt_evidence = {
                "attempt": attempt,
                "code": failure.code,
                "requestId": request_id,
                **admission_evidence,
                **http_evidence,
            }
            attempts.append(attempt_evidence)
            if not failure.recoverable:
                attempt_evidence["retryDecision"] = "suppressed"
                raise ModelInvocationError(
                    str(failure),
                    classification=failure.classification,
                    code=failure.code,
                    completed_response=failure.completed_response,
                    provider_metadata={
                        **dict(failure.provider_metadata),
                        "provider": self.provider,
                        "requestedModel": configuration.model,
                        "requestId": request_id,
                        "attemptCount": attempt,
                        "attempts": attempts,
                        **http_evidence,
                        **admission_evidence,
                        "retryDecision": "suppressed",
                    },
                ) from None
            retry_after_ms = http_evidence.get("retryAfterMs", 0)
            reset_ms = max(
                int(http_evidence.get("resetRequestsMs", 0)),
                int(http_evidence.get("resetTokensMs", 0)),
            )
            backoff_ms = _backoff_ms(
                configuration.backoff_ms, attempt, self._jitter()
            )
            delay_ms = max(backoff_ms, retry_after_ms, reset_ms)
            delay_source = (
                "retry-after"
                if retry_after_ms >= max(backoff_ms, reset_ms) and retry_after_ms
                else "provider-reset"
                if reset_ms >= backoff_ms and reset_ms
                else "exponential-backoff"
            )
            retry_eligible_at = _future_timestamp(self._wall_clock(), delay_ms)
            decision = (
                "deferred"
                if attempt == configuration.max_attempts
                else "scheduled"
            )
            attempt_evidence.update(
                {
                    "appliedDelayMs": delay_ms,
                    "delaySource": delay_source,
                    "retryEligibleAt": retry_eligible_at,
                    "retryDecision": decision,
                }
            )
            throttle_observed_at = self._monotonic()
            try:
                coordinator.observe_throttle(
                    now=throttle_observed_at,
                    eligible_at=throttle_observed_at + delay_ms / 1000,
                )
            except CoordinatorStateError:
                raise _coordinator_unavailable(
                    configuration.model, attempts, provider=self.provider
                ) from None
            if attempt == configuration.max_attempts:
                raise ModelInvocationError(
                    str(failure),
                    classification=failure.classification,
                    code=failure.code,
                    completed_response=failure.completed_response,
                    provider_metadata={
                        **dict(failure.provider_metadata),
                        "provider": self.provider,
                        "requestedModel": configuration.model,
                        "requestId": request_id,
                        "attemptCount": attempt,
                        "attempts": attempts,
                        **http_evidence,
                        **admission_evidence,
                        "appliedDelayMs": delay_ms,
                        "delaySource": delay_source,
                        "retryEligibleAt": retry_eligible_at,
                        "retryDecision": "deferred",
                    },
                ) from None
            if throttle_observed_at + delay_ms / 1000 >= deadline:
                raise ModelInvocationError(
                    "model provider retry is deferred beyond the invocation deadline",
                    classification=ModelErrorClass.RECOVERABLE,
                    code="rate_limit_deferred" if failure.code == "rate_limit" else "timeout",
                    provider_metadata={
                        "provider": self.provider,
                        "requestedModel": configuration.model,
                        "requestId": request_id,
                        "attemptCount": attempt,
                        "attempts": attempts,
                        **http_evidence,
                        **admission_evidence,
                        "appliedDelayMs": delay_ms,
                        "delaySource": delay_source,
                        "retryEligibleAt": retry_eligible_at,
                        "retryDecision": "deferred",
                    },
                ) from None
            if delay_ms:
                self._sleep(delay_ms / 1000)

        raise AssertionError("unreachable provider retry state")


def _provider_input(assembled_input: Mapping[str, Any]) -> tuple[str, dict[str, Any]]:
    prompt = assembled_input.get("prompt")
    context_package = assembled_input.get("contextPackage")
    if not isinstance(prompt, Mapping) or not isinstance(context_package, Mapping):
        raise ValueError("assembled input is missing prompt or context")
    system = prompt.get("system")
    formatting = prompt.get("formatting")
    examples = prompt.get("examples")
    if not isinstance(system, str) or not system:
        raise ValueError("assembled prompt is missing system instructions")
    if formatting is not None and (not isinstance(formatting, str) or not formatting):
        raise ValueError("assembled prompt formatting is invalid")
    instruction_parts = [system]
    if formatting is not None:
        instruction_parts.append(formatting)
    if examples is not None:
        instruction_parts.append(
            "Examples:\n"
            + json.dumps(
                examples,
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=True,
                allow_nan=False,
            )
        )
    return "\n\n".join(instruction_parts), {
        "contextPackage": dict(context_package),
    }
