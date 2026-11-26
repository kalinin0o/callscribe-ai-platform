"""Bounded metadata/input preflight. Byte bounds are conservative, never exact tokens."""
import json
from fastapi import HTTPException
from app.infrastructure.openai_provider import INSTRUCTIONS
from app.modules.analyses.schemas import LLMDecision

async def check_file(database, source, question, provider, model, settings):
    if not 0 < source["dialogue_count"] <= settings.analysis_max_dialogues:
        raise HTTPException(422, "Превышен лимит диалогов анализа")
    total, count, largest = 0, 0, 0
    # Known advertised context windows; Ollama uses the configured local context.
    context = settings.ollama_num_ctx if provider == "ollama" else {
        "gpt-4.1": 1047576, "gpt-4.1-mini": 1047576,
        "gemini-2.5-flash": 1048576, "gemini-2.5-flash-lite": 1048576}.get(model)
    async for item in database.dialogues.find({"file_id": source["_id"]}).sort("position", 1):
        messages, size = [], 0
        async for row in database.utterances.find({"file_id": source["_id"], "dialogue_id": item["_id"]}).sort("position", 1):
            size += len(row["text"].encode("utf-8")) + len((row.get("role") or "").encode("utf-8"))
            if size > settings.analysis_max_dialogue_bytes:
                raise HTTPException(422, "Превышен размер отдельного диалога; обрезка запрещена")
            messages.append({"role": row["role"], "text": row["text"]})
        payload = json.dumps({"question": question or "", "messages": messages}, ensure_ascii=False)
        bound = len((INSTRUCTIONS + payload + json.dumps(LLMDecision.model_json_schema())).encode("utf-8")) + 1024
        if context and bound > context:
            raise HTTPException(422, "Консервативная оценка контекста превышает окно модели; обрезка запрещена")
        input_bytes = len(payload.encode("utf-8"))
        if input_bytes > settings.analysis_max_dialogue_bytes:
            raise HTTPException(422, "Превышен размер отдельного диалога с вопросом; обрезка запрещена")
        total += input_bytes
        count += 1
        largest = max(largest, input_bytes)
        if total > settings.analysis_max_input_bytes or count > settings.analysis_max_dialogues:
            raise HTTPException(422, "Превышен лимит входных данных анализа")
    if count != source["dialogue_count"]:
        raise HTTPException(409, "Число диалогов файла не согласовано")
    return {"dialogues": count, "input_bytes": total, "largest_dialogue_bytes": largest,
            "context_window": context, "estimate": "conservative_utf8_bound_not_exact_tokens"}
