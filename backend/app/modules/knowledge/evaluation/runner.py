"""Sequential, read-only evaluation using the production services unchanged."""
import asyncio
import hashlib
from datetime import datetime, timezone
from importlib.metadata import version
from typing import Literal

from fastapi import HTTPException
from app.config import Settings
from app.infrastructure.llm import LLMProviderError
from app.infrastructure.rag_ollama import PROMPT_VERSION
from app.modules.knowledge.rag import RAGService
from app.modules.knowledge.schemas import KnowledgeSearchInput
from .models import Dataset, DocumentBinding
from .scoring import aggregate, answer_score, retrieval_score

LIMITATIONS = [
    "Один релевантный источник = стабильный документ + физическая страница PDF (1-based). Не все релевантные страницы размечены.",
    "Hit@5 и Recall@5 совпадают для одного gold-источника; MRR ограничен top-5. Ошибки retrieval учитываются как промахи.",
    "Средняя первая позиция считается только среди попаданий; количество релевантных чанков не является recall всех чанков.",
    "Непроверенные вопросы и источники без страницы исключены из подтверждённых retrieval-метрик; answer checks для них предварительные.",
    "Совпадение значений, единиц и источников не доказывает фактическую правильность или entailment. Правила параметров эвристические.",
    "Отказ при отсутствии параметра требует ручной проверки всего корпуса. Малый набор не характеризует все 19 документов.",
]

class RecordingKnowledge:
    """Observe the one retrieval already performed by RAG, without another search."""
    def __init__(self, service):
        self.service = service
        self.result = None

    def __getattr__(self, name):
        return getattr(self.service, name)

    async def search(self, *args, **kwargs):
        self.result = await self.service.search(*args, **kwargs)
        return self.result


def file_sha256(path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


async def resolve_documents(service, workspace: str, owner: str, knowledge: str,
                            bindings: dict[str, DocumentBinding], dataset: Dataset) -> tuple[dict[str, str], dict]:
    # Ownership checked before reading either metadata or original files.
    base = await service.require_base(workspace, owner, knowledge)
    if base["state"] != "active":
        raise ValueError("Knowledge base is not active")
    documents = await service.repository.searchable_documents(workspace, knowledge)
    expected = {case.expected_document_id for case in dataset.cases if case.expected_document_id is not None}
    if not expected.issubset(bindings):
        raise ValueError("Document mapping lacks required stable keys")
    identities, provenance = {}, {}
    for key in sorted(expected):
        binding = bindings[key]
        candidates = [doc for doc in documents if doc["filename"] == binding.filename]
        if not candidates:
            raise ValueError("Mapped document is absent or not indexed")
        matches = []
        for doc in candidates:
            if "extension" not in doc:
                doc = await service.repository.get_document(workspace, knowledge, doc["_id"])
                if doc is None or doc.get("status") != "indexed":
                    raise ValueError("Mapped document changed during selection")
            path = service.storage.path(workspace, knowledge, doc["_id"], doc["extension"])
            digest = await asyncio.to_thread(file_sha256, path)
            if binding.sha256 is None or binding.sha256 == digest:
                matches.append((doc, digest))
        if len(matches) != 1:
            raise ValueError("Document mapping is ambiguous or checksum does not match")
        document, digest = matches[0]
        if document["_id"] in identities:
            raise ValueError("One indexed document cannot represent different stable keys")
        identities[document["_id"]] = key
        provenance[key] = {"filename": binding.filename, "sha256": digest,
            "checksum_pinned": binding.sha256 is not None, "index_model": document["index_model"],
            "index_collection": document["index_collection"],
            "index_generation_fingerprint": hashlib.sha256(document["index_job_id"].encode()).hexdigest()}
    return identities, provenance


def safe_error(exc: Exception) -> dict:
    # Do not serialize SDK messages, Pydantic inputs, prompts, URLs or credentials.
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError)):
        return {"code": "timeout"}
    if isinstance(exc, HTTPException):
        return {"code": "timeout" if exc.status_code == 504 else "service_error", "http_status": exc.status_code}
    if isinstance(exc, LLMProviderError):
        return {"code": exc.code if exc.code in {"timeout", "connection", "invalid_response", "context_limit", "configuration"} else "llm_error"}
    return {"code": "evaluation_error"}


def source_summary(source, identities: dict[str, str]) -> dict:
    # No chunk text, paths, runtime document/chunk UUIDs, or secrets in reports.
    result = {"document_key": identities.get(source.document_id), "filename": source.filename,
        "page_number": source.page_number}
    if hasattr(source, "score"):
        result["score"] = source.score
    return result


async def evaluate(service, settings: Settings, dataset: Dataset, workspace: str, owner: str, knowledge: str,
                   identities: dict[str, str], *, mode: Literal["retrieval-only", "rag"] = "retrieval-only",
                   rag_factory=RAGService) -> dict:
    if mode not in {"retrieval-only", "rag"}:
        raise ValueError("Unknown evaluation mode")
    started_at = datetime.now(timezone.utc).isoformat()
    results = []
    for case in dataset.cases:
        recorder = RecordingKnowledge(service)
        data = KnowledgeSearchInput(query=case.question, top_k=5)
        row = {"id": case.id, "question": case.question, "expected_answer": case.expected_answer,
            "reviewed": case.reviewed, "annotation_note": case.annotation_note, "error": None}
        response = None
        try:
            if mode == "rag":
                async with asyncio.timeout(settings.rag_request_timeout_seconds):
                    response = await rag_factory(recorder, settings).ask(workspace, owner, knowledge, data)
            else:
                async with asyncio.timeout(settings.knowledge_search_timeout_seconds):
                    await recorder.search(workspace, owner, knowledge, data)
        except Exception as exc:
            row["error"] = safe_error(exc)
        hits = recorder.result.items if recorder.result is not None else []
        row["retrieval"] = retrieval_score(case, hits, identities)
        row["retrieval"]["completed"] = recorder.result is not None
        row["retrieved_sources"] = [source_summary(hit, identities) for hit in hits[:5]]
        row["answer_evaluation"] = None
        if mode == "rag":
            row["answer_evaluation"] = answer_score(case, response, identities) if response is not None else {
                "passed": False, "reviewed": case.reviewed, "generation_completed": False}
            if response is not None:
                row["answer"] = response.answer
                row["insufficient_context"] = response.insufficient_context
                row["used_sources"] = [source_summary(item, identities) for item in response.sources]
        results.append(row)
    return {"schema_version": 1, "evaluator_version": "eval-v1", "started_at": started_at, "finished_at": datetime.now(timezone.utc).isoformat(), "mode": mode,
        "dataset_version": dataset.version,
        "retrieval_config": {"implementation": "retrieval-v2", "top_k": 5,
            "candidates": settings.knowledge_search_candidates, "timeout_seconds": settings.knowledge_search_timeout_seconds},
        "models": {"llm": settings.rag_model if mode == "rag" else None, "configured_llm": settings.rag_model, "embedding": settings.embedding_model},
        "rag_config": {"context_chars": settings.rag_max_context_chars, "num_ctx": settings.ollama_num_ctx,
            "output_tokens": settings.rag_max_output_tokens, "temperature": 0, "prompt_version": PROMPT_VERSION,
            "timeout_seconds": settings.rag_timeout_seconds, "request_timeout_seconds": settings.rag_request_timeout_seconds},
        "versions": {package: version(package) for package in ("langchain-core", "langchain-ollama", "ollama", "qdrant-client")},
        "results": results, "metrics": aggregate(results), "limitations": LIMITATIONS}
