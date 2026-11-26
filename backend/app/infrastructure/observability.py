"""Fail-open, metadata-only Langfuse observations. No active global OTel spans."""
import asyncio
from contextlib import contextmanager
from contextvars import ContextVar
from functools import lru_cache
import logging
import math
from time import perf_counter
from urllib.parse import urlsplit
from uuid import uuid4

from fastapi import HTTPException

logger = logging.getLogger(__name__)
ROOT = ContextVar("knowledge_rag_observation", default=None)
OPERATIONS = {"request", "question", "embedding", "qdrant", "reranking", "context", "generation", "answer"}
AGENT_OPERATIONS = {"agent_route_query", "agent_retrieve_documents", "agent_evaluate_context", "agent_rewrite_query", "agent_generate_answer", "agent_finalize", "agent_tool"}
MCP_OPERATIONS = {"mcp_client", "mcp_server"}
NAMES = {"knowledge.rag." + name for name in OPERATIONS}
EXPORT_NAMES = NAMES | {"knowledge.agent." + name.removeprefix("agent_") for name in AGENT_OPERATIONS} | {"knowledge.agent.request", "knowledge.mcp.request"} | {"knowledge.mcp." + name.removeprefix("mcp_") for name in MCP_OPERATIONS}
COUNTERS = {"query_chars", "top_k", "documents", "chunks", "candidates", "context_chars", "context_bytes",
    "answer_chars", "source_count", "results", "retrieval_attempts", "tool_calls", "duration_ms", "insufficient_context", "limited"}
MODELS = {"qwen2.5:7b", "mxbai-embed-large", "mxbai-embed-large:latest"}
ERRORS = {"timeout", "cancelled", "http_4xx", "http_5xx", "provider_error", "internal_error"}
_warned = False


def warning() -> None:
    global _warned
    if not _warned:
        logger.warning("RAG observability unavailable; monitoring failure ignored (no payload logged)")
        _warned = True


def metadata(values: dict) -> dict:
    safe = {}
    for key, value in values.items():
        if key in COUNTERS and type(value) in {int, float, bool} and 0 <= value <= 10**15 and math.isfinite(value):
            safe[key] = value
        elif key == "tool_name" and type(value) is str and value in {"search_knowledge", "get_document_info", "list_knowledge_documents"}:
            safe[key] = value
        elif key == "model" and type(value) is str and value in MODELS:
            safe[key] = value
        elif key == "error_type" and type(value) is str and value in ERRORS:
            safe[key] = value
        elif key == "status" and type(value) is str and value in {"ok", "error", "cancelled"}:
            safe[key] = value
    return safe


def mask_spans(*, params):
    """Defense in depth against inherited baggage/IO; only allowlisted attributes leave process."""
    import json
    from langfuse.types import MaskOtelSpansResult, OtelSpanPatch
    patches = {}
    for identifier, span in params.spans.items():
        remove = []
        for key, value in span.attributes.items():
            allowed = (key == "langfuse.observation.type" and value in {"span", "embedding", "generation"}
                or key == "langfuse.observation.level" and value in {"DEFAULT", "ERROR"}
                or key == "langfuse.observation.model.name" and value in MODELS
                or key == "langfuse.environment" and value == "callscribe"
                or key == "langfuse.release" and value == "knowledge-observability-v1"
                or key in {"langfuse.internal.as_root", "langfuse.internal.is_app_root"} and type(value) is bool)
            prefix = "langfuse.observation.metadata."
            if key.startswith(prefix):
                try:
                    decoded = json.loads(value) if isinstance(value, str) else value
                    allowed = bool(metadata({key[len(prefix):]: decoded}))
                except (ValueError, TypeError):
                    allowed = False
            if not allowed:
                remove.append(key)
        patches[identifier] = OtelSpanPatch(delete_attributes=tuple(remove))
    return MaskOtelSpansResult(span_patches=patches)


@lru_cache(maxsize=4)
def _client(base_url, public_key, secret_key, timeout):
    try:
        parsed = urlsplit(base_url)
        if (parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password
                or parsed.query or parsed.fragment or parsed.path not in {"", "/"}):
            raise ValueError("Unsafe monitoring origin")
        if not public_key or not secret_key or not public_key.get_secret_value().strip() or not secret_key.get_secret_value().strip():
            raise ValueError("Missing monitoring keys")
        from langfuse import Langfuse
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.resources import Resource
        logging.getLogger("langfuse").setLevel(logging.CRITICAL)
        return Langfuse(public_key=public_key.get_secret_value(), secret_key=secret_key.get_secret_value(),
            base_url=base_url, timeout=timeout, tracing_enabled=True, debug=False,
            environment="callscribe", release="knowledge-observability-v1", flush_at=20, flush_interval=5,
            tracer_provider=TracerProvider(resource=Resource({"service.name": "callscribe-knowledge"})),
            should_export_span=lambda span: span.name in EXPORT_NAMES, mask_otel_spans=mask_spans)
    except Exception:
        warning()
        return None


def get_client(settings):
    if not settings.langfuse_enabled:
        return None
    return _client(settings.langfuse_base_url, settings.langfuse_public_key,
        settings.langfuse_secret_key, settings.langfuse_timeout_seconds)


class Observation:
    def __init__(self, observation=None, values=None):
        self.observation = observation
        self.values = metadata(values or {})
        self.started = perf_counter()

    def update(self, **values):
        self.values.update(metadata(values))

    def finish(self, error=None):
        try:
            self._finish(error)
        except Exception:
            warning()

    def _finish(self, error=None):
        if self.observation is None:
            return
        self.update(duration_ms=round((perf_counter() - self.started) * 1000, 3), status="ok" if error is None and not self.values.get("error_type") else "error")
        if error is not None:
            kind = ("cancelled" if isinstance(error, asyncio.CancelledError) else
                "timeout" if isinstance(error, TimeoutError) or getattr(error, "code", None) == "timeout" or isinstance(error, HTTPException) and error.status_code == 504 else
                "http_4xx" if isinstance(error, HTTPException) and error.status_code < 500 else
                "http_5xx" if isinstance(error, HTTPException) else "provider_error" if hasattr(error, "code") else "internal_error")
            self.update(error_type=kind)
        try:
            self.observation.update(metadata=self.values, level="ERROR" if error is not None or self.values.get("error_type") else "DEFAULT")
        except Exception:
            warning()
        try:
            self.observation.end()
        except Exception:
            warning()


@contextmanager
def request_trace(settings, kind="rag"):
    observation = None
    try:
        client = get_client(settings)
        if client is not None:
            observation = client.start_observation(name={"agent":"knowledge.agent.request","mcp":"knowledge.mcp.request"}.get(kind,"knowledge.rag.request"), as_type="span",
                trace_context={"trace_id": uuid4().hex})
    except Exception:
        warning()
    token = ROOT.set(observation)
    wrapper = Observation(observation)
    try:
        yield wrapper
    except BaseException as exc:
        wrapper.finish(exc)
        raise
    else:
        wrapper.finish()
    finally:
        ROOT.reset(token)


@contextmanager
def stage(name: str, **values):
    observation = None
    parent = ROOT.get()
    try:
        if parent is not None and name in OPERATIONS | AGENT_OPERATIONS | MCP_OPERATIONS:
            as_type = "generation" if name == "generation" else "embedding" if name == "embedding" else "span"
            options = {"model": values["model"]} if as_type in {"generation", "embedding"} and values.get("model") in MODELS else {}
            operation_name = ("knowledge.mcp." + name.removeprefix("mcp_") if name in MCP_OPERATIONS else
                "knowledge.agent." + name.removeprefix("agent_") if name in AGENT_OPERATIONS else "knowledge.rag." + name)
            observation = parent.start_observation(name=operation_name, as_type=as_type,
                metadata=metadata(values), **options)
    except Exception:
        warning()
    wrapper = Observation(observation, values)
    try:
        yield wrapper
    except BaseException as exc:
        wrapper.finish(exc)  # Never forward the exception object or message to the SDK.
        raise
    else:
        wrapper.finish()
