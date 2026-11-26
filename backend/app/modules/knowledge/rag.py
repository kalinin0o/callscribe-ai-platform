"""Stateless RAG over the existing, owner-scoped Retrieval v2."""
import asyncio
import hashlib
import re
from fastapi import HTTPException

from app.infrastructure.llm import LLMProviderError
from app.infrastructure.observability import request_trace, stage
from app.infrastructure.rag_ollama import OllamaRAGChain, prompt_fits, context_payload
from app.modules.knowledge.schemas import RAGSource, RAGResponse

INSUFFICIENT_ANSWER = "Информация не найдена в предоставленных источниках."
CITATION = re.compile(r"\[(S[A-Za-z0-9_-]*)\]")


def source_id(document_id: str, chunk_id: str) -> str:
    return "S_" + hashlib.sha256((document_id + ":" + chunk_id).encode()).hexdigest()[:16]


def build_context(settings, query, hits):
    sources, seen = [], set()
    for hit in hits:
        identifier = source_id(hit.document_id, hit.chunk_id)
        if identifier in seen:
            continue
        source = RAGSource(source_id=identifier, document_id=hit.document_id, filename=hit.filename,
            page_number=hit.page_number, chunk_id=hit.chunk_id, text=hit.text)
        if not prompt_fits(settings, query, sources + [source]):
            if not sources:
                raise HTTPException(413, "Первый фрагмент не помещается в контекст RAG; увеличьте OLLAMA_NUM_CTX или RAG_MAX_CONTEXT_CHARS")
            break
        sources.append(source); seen.add(identifier)
    return sources


def insufficient_response():
    return RAGResponse(answer=INSUFFICIENT_ANSWER, sources=[], insufficient_context=True)


def signature(document):
    return (document["index_job_id"], document["index_collection"], document["index_model"], document["filename"])


class RAGService:
    def __init__(self, knowledge, settings, chain_factory=None):
        self.knowledge, self.settings = knowledge, settings
        self.chain_factory = chain_factory if chain_factory is not None else OllamaRAGChain

    async def _check_sources(self, workspace, owner, knowledge, sources, original):
        base = await self.knowledge.require_base(workspace, owner, knowledge)
        if base["state"] != "active":
            raise HTTPException(409, "База знаний удаляется")
        current = await self.knowledge.repository.searchable_documents(workspace, knowledge,
            list({item.document_id for item in sources}))
        current = {item["_id"]: signature(item) for item in current}
        if any(item.document_id not in original or current.get(item.document_id) != original[item.document_id] for item in sources):
            raise HTTPException(409, "Источники изменились во время запроса; повторите вопрос вручную")

    async def ask(self, workspace, owner, knowledge, data):
        with request_trace(self.settings) as trace:
            with stage("question", query_chars=len(data.query), top_k=data.top_k):
                pass
            result = await self._ask(workspace, owner, knowledge, data)
            trace.update(source_count=len(result.sources), insufficient_context=result.insufficient_context)
            return result

    async def _ask(self, workspace, owner, knowledge, data):
        base = await self.knowledge.require_base(workspace, owner, knowledge)
        if base["state"] != "active":
            raise HTTPException(409, "База знаний удаляется")
        initial = await self.knowledge.repository.searchable_documents(workspace, knowledge)
        initial = {item["_id"]: signature(item) for item in initial}
        try:
            async with asyncio.timeout(self.settings.knowledge_search_timeout_seconds):
                retrieved = await self.knowledge.search(workspace, owner, knowledge, data)
        except TimeoutError:
            raise HTTPException(504, "Превышено время поиска источников для RAG") from None
        if not retrieved.items:
            with stage("answer", insufficient_context=True, source_count=0, answer_chars=len(INSUFFICIENT_ANSWER)):
                return insufficient_response()
        with stage("context", chunks=len(retrieved.items)) as observation:
            sources = build_context(self.settings, data.query, retrieved.items)
            payload = context_payload(data.query, sources, limited=len(sources) < len(retrieved.items))
            observation.update(chunks=len(sources), documents=len({item.document_id for item in sources}),
                context_chars=len(payload), context_bytes=len(payload.encode("utf-8")),
                limited=len(sources) < len(retrieved.items))
        await self._check_sources(workspace, owner, knowledge, sources, initial)
        chain = None
        try:
            chain = self.chain_factory(self.settings)
            with stage("generation", model=self.settings.rag_model, chunks=len(sources)):
                decision = await chain.answer(data.query, sources, limited=len(sources) < len(retrieved.items))
        except LLMProviderError as exc:
            code = 504 if exc.code == "timeout" else 413 if exc.code == "context_limit" else 502 if exc.code == "invalid_response" else 503
            raise HTTPException(code, str(exc)) from None
        finally:
            if chain is not None:
                await chain.close()
        with stage("answer") as observation:
            # A citation is only an allowed reference, never a factual correctness guarantee.
            allowed = {item.source_id: item for item in sources}
            mentioned = set(CITATION.findall(decision.answer))
            if set(decision.source_ids) - allowed.keys() or mentioned - set(decision.source_ids):
                raise HTTPException(502, "Модель вернула ссылки, которых нет в переданном контексте; ответ отклонён")
            await self._check_sources(workspace, owner, knowledge, sources, initial)
            if decision.insufficient_context or not decision.source_ids:
                observation.update(answer_chars=len(INSUFFICIENT_ANSWER), source_count=0, insufficient_context=True)
                return insufficient_response()
            used = [allowed[identifier] for identifier in dict.fromkeys(decision.source_ids)]
            observation.update(answer_chars=len(decision.answer), source_count=len(used), insufficient_context=False)
            return RAGResponse(answer=decision.answer, sources=used, insufficient_context=False)
