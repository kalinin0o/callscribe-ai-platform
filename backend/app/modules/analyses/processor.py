"""One dialogue pipeline with a configurable provider; mock remains the default."""
from collections import Counter

from app.config import Settings
from app.infrastructure.llm import LLMProvider, LLMProviderError, ProviderDecision
from app.infrastructure.llm_registry import create_provider
from app.modules.analyses.aggregation import summarize
from app.modules.analyses.repository import AnalysisRepository
from app.modules.analyses.schemas import DialogueResult, LLMDecision
from app.modules.files.dialogue_models import Dialogue, Message


async def require_source(database, job):
    workspace = await database.workspaces.find_one({"_id": job["workspace_id"], "owner_id": job["owner_id"]}, {"_id": 1})
    source = await database.files.find_one({"_id": job["file_id"], "workspace_id": job["workspace_id"], "status": "ready"})
    if workspace is None or source is None:
        raise ValueError("Analysis source unavailable")
    return source


async def llm_handler(database, job, report, provider: LLMProvider | None = None, settings: Settings | None = None):
    source = await require_source(database, job)
    owns_provider = provider is None
    # Historical tasks always default to Mock, irrespective of environment switches.
    selected_provider, selected_model = job.get("provider", "mock"), job.get("model", "mock-v1")
    provider = provider if provider is not None else create_provider(
        settings if settings is not None else Settings(), selected_provider, selected_model)
    try:
        repository = AnalysisRepository(database)
        counts, processed, messages = Counter(), 0, 0
        total = source["dialogue_count"]
        await report(0)
        cursor = database.dialogues.find({"file_id": job["file_id"]}).sort("position", 1)
        async for document in cursor:
            rows = await database.utterances.find({"file_id": job["file_id"], "dialogue_id": document["_id"]}).sort("position", 1).to_list()
            dialogue = Dialogue(external_id=document["external_id"], metadata=document.get("metadata", {}),
                messages=[Message(role=row["role"], text=row["text"], metadata=row.get("metadata", {})) for row in rows])
            await report(min(99, processed * 99 // max(total, 1)))
            existing = await database.analysis_results.find_one({"analysis_id": job["_id"], "dialogue_id": document["_id"]})
            if existing is not None:
                counts[existing["category"]] += 1
                processed += 1
                messages += len(dialogue.messages)
                continue
            await repository.mark_call(job, document["_id"])
            try:
                completion = await provider.analyze_dialogue(job["question"], dialogue)
            except LLMProviderError as exc:
                await repository.record_llm_usage(job, exc.model, exc.usage)
                raise
            decision = LLMDecision.model_validate(completion)
            details = {"provider": selected_provider, "model": selected_model} if "provider" in job else {}
            if isinstance(completion, ProviderDecision):
                await repository.record_llm_usage(job, completion.model, completion.usage)
                if completion.model is not None:
                    details["model"] = completion.model
                if completion.usage is not None:
                    details["usage"] = completion.usage
            result = DialogueResult(dialogue_id=document["_id"], external_id=document["external_id"],
                                    prompt_version=getattr(provider, "prompt_version", "dialogue-v1"), category=decision.category,
                                    explanation=decision.explanation, **details)
            await repository.save_dialogue_result(job, document["position"], result)
            await repository.clear_call(job)
            counts[result.category] += 1
            processed += 1
            messages += len(dialogue.messages)
            await report(min(99, processed * 99 // max(total, 1)))
        if processed != total:
            raise ValueError("Imported dialogue count mismatch")
        return {"handler": getattr(provider, "handler", "mock-llm"), "dialogues": processed, "messages": messages,
                "summary": summarize(counts).model_dump()}
    finally:
        close = getattr(provider, "close", None)
        if owns_provider and close is not None:
            await close()


# Backward-compatible name; both providers run through the same implementation.
mock_llm_handler = llm_handler



async def local_test_handler(database, job, report, settings: Settings | None = None):
    if job.get("question"):
        return await llm_handler(database, job, report, settings=settings)
    await require_source(database, job)
    await report(10)
    dialogues = await database.dialogues.count_documents({"file_id": job["file_id"]})
    await report(50)
    messages = await database.utterances.count_documents({"file_id": job["file_id"]})
    await report(90)
    return {"handler": "local-test", "dialogues": dialogues, "messages": messages}
