"""Platform-owned embedding boundary; never Agent or ModelInvocation work."""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import math
from typing import Protocol

from aep.model_provider_runtime import ProviderHttpTransport, UrllibProviderTransport


PROVIDER_OUTCOMES = frozenset({"INVALID_CONFIGURATION", "INVALID_RESPONSE", "TIMEOUT",
    "THROTTLED", "ACCESS_DENIED", "PROVIDER_FAILURE"})


class EmbeddingError(Exception):
    """Only a stable classification is safe to persist, never exception text."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class EmbeddingResponse:
    # Providers must identify each input by its zero-based batch position.
    vectors: tuple[tuple[int, tuple[float, ...]], ...]
    input_tokens: int | None = None


class EmbeddingProvider(Protocol):
    def embed(self, *, model: dict, inputs: tuple[str, ...], dimensions: int,
              timeout_ms: int) -> EmbeddingResponse: ...


def validate_vectors(response: EmbeddingResponse, count: int, dimensions: int,
                     normalization: str) -> tuple[tuple[float, ...], ...]:
    if (not isinstance(response, EmbeddingResponse) or not isinstance(response.vectors, (tuple, list))
            or len(response.vectors) != count):
        raise EmbeddingError("INVALID_RESPONSE")
    if response.input_tokens is not None and (type(response.input_tokens) is not int
                                               or response.input_tokens < 0):
        raise EmbeddingError("INVALID_RESPONSE")
    result = []
    for expected, item in enumerate(response.vectors):
        if not isinstance(item, (tuple, list)) or len(item) != 2:
            raise EmbeddingError("INVALID_RESPONSE")
        position, vector = item
        if (type(position) is not int or position != expected or
                not isinstance(vector, (tuple, list)) or len(vector) != dimensions):
            raise EmbeddingError("INVALID_RESPONSE")
        if any(type(v) not in (int, float) or not math.isfinite(v) for v in vector):
            raise EmbeddingError("INVALID_RESPONSE")
        norm = math.hypot(*vector)
        if not norm or not math.isfinite(norm):
            raise EmbeddingError("INVALID_RESPONSE")
        result.append(tuple(v / norm for v in vector) if normalization == "l2" else tuple(vector))
    return tuple(result)


@dataclass
class OpenAIEmbeddingProvider:
    """One bounded HTTP attempt. Admission and retry ownership stay with the build."""

    api_key: str = field(repr=False)
    transport: ProviderHttpTransport | None = field(default=None, repr=False)

    def embed(self, *, model: dict, inputs: tuple[str, ...], dimensions: int,
              timeout_ms: int) -> EmbeddingResponse:
        spec = model["spec"]
        if spec["provider"] != "openai" or not self.api_key.strip() or spec.get("parameters"):
            raise EmbeddingError("INVALID_CONFIGURATION")
        if type(dimensions) is not int or not 1 <= dimensions <= 65536 or not 1 <= len(inputs) <= 256:
            raise EmbeddingError("INVALID_CONFIGURATION")
        try:
            # Bound JSON float components, row metadata, and envelope separately.
            # The Responses adapter keeps its existing default 2 MiB ceiling.
            allowance = len(inputs) * (dimensions * 32 + 1024) + 65536
            transport = self.transport if self.transport is not None else UrllibProviderTransport(
                max_response_bytes=allowance)
            response = transport.request(
                url="https://api.openai.com/v1/embeddings",
                headers={"Authorization": "Bearer " + self.api_key, "Content-Type": "application/json"},
                body=json.dumps({"model": spec["model"], "input": inputs,
                                 "dimensions": dimensions, "encoding_format": "float"}).encode(),
                timeout_ms=timeout_ms)
        except TimeoutError:
            raise EmbeddingError("TIMEOUT") from None
        except Exception:
            raise EmbeddingError("PROVIDER_FAILURE") from None
        if response.status != 200:
            code = "THROTTLED" if response.status == 429 else (
                "ACCESS_DENIED" if response.status in (401, 403) else "PROVIDER_FAILURE")
            raise EmbeddingError(code)
        try:
            payload = json.loads(response.body)
            return EmbeddingResponse(tuple((row["index"], tuple(row["embedding"]))
                                           for row in payload["data"]),
                                     payload.get("usage", {}).get("prompt_tokens"))
        except (KeyError, TypeError, ValueError):
            raise EmbeddingError("INVALID_RESPONSE") from None
