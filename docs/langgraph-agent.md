# AI Knowledge: LangGraph agent v1

Независимый request-scoped модуль `backend/app/modules/knowledge/agent/`:
`schemas.py`, `tools.py`, `model.py`, `service.py`. Используется официальный
`langgraph==1.2.24` и настоящий `StateGraph(AgentState).compile(debug=False)`.
[StateGraph API](https://reference.langchain.com/python/langgraph/graph/state/StateGraph).
Это не фоновая Mongo job: состояние живёт в одном HTTP-запросе. Новых коллекций,
очередей, сервисов, persistent checkpoints, памяти диалога или streaming нет.
Существующие RAG `/ask`, Retrieval v2, Evals и Dialogue Analytics не изменены.

## Граф

```mermaid
flowchart TD
    START --> route_query
    route_query -->|разрешённые tools| retrieve_documents
    route_query -->|нет tools / ошибка| finalize
    retrieve_documents -->|успех| evaluate_context
    retrieve_documents -->|ошибка| finalize
    evaluate_context -->|достаточно| generate_answer
    evaluate_context -->|недостаточно и поисков меньше 2| rewrite_query
    evaluate_context -->|2 поиска / метаданные / ошибка| finalize
    rewrite_query -->|успех| retrieve_documents
    rewrite_query -->|ошибка| finalize
    generate_answer --> finalize
    finalize --> END
```

Conditional edges управляют исполнением. Максимум 2 retrieval, включая первый,
1 rewrite, 1 генерация ответа, 3 tool call в начальном плане (по одному каждого
типа), 6 tool call на уровне server guard и 12 graph supersteps. Нормальный путь
занимает до 8 nodes. Лимиты зашиты в сервере, не принимаются от LLM/браузера.
Повторный поиск — намеренный шаг графа, не автоматический retry ошибочного API.
Ошибки Ollama/Qdrant останавливают выполнение; не запускают скрытый fallback/retry.

`AgentState`: исходный вопрос, текущий query, safe actions, текущие найденные
источники, retrieval_attempts, результаты tools, план вызовов, route, достаточность,
финальный ответ/источники, status, execution_mode и безопасная ошибка. Параметры
авторизации, соединения и модель находятся в request-scoped сервисах, а не в
LLM-доступных аргументах. State и tool results не отправляются в LangSmith.
Архитектуру можно расширить checkpointing позже; сейчас compile без checkpointer.

## Nodes

- `route_query`: `/api/show` проверяет completion/tools у настроенной локальной
  модели. Если tools поддерживаются, реальный `ChatOllama.bind_tools` получает
  три LangChain StructuredTool и выбирает допустимые вызовы. Содержание ответа
  планировщика/рассуждения не показывается пользователю.
- `retrieve_documents`: исполняет валидированные StructuredTool, последовательно,
  с серверным auth scope, timeout и счётчиком. Первый поисковый query фиксируется
  исходным вопросом; top_k — пользовательским валидированным значением.
- `evaluate_context`: нет hits — контекст недостаточен без LLM. Иначе используется
  прежний bounded `build_context`, проверка актуальности источников и Pydantic
  `sufficient: bool` от локальной модели. Cosine score не считается доказательством.
  Для metadata-only маршрута формируется детерминированная сводка tools без LLM.
- `rewrite_query`: максимум один раз, JSON schema/Pydantic, исходный смысл и
  обозначения моделей должны сохраняться. Новый query не меняет исходный вопрос.
- `generate_answer`: переиспользует `RAGService._ask` и `OllamaRAGChain` через
  scoped/fenced retrieval snapshot. Embedding/Qdrant повторно не вызываются.
  RAG сохраняет свои source ID validation, context budget и проверки после I/O.
  Один общий Ollama transport принадлежит агенту и закрывается в finally.
- `finalize`: повторная проверка базы/источников и сборка результата. Недостаточно
  данных — стандартный отказ; техническая ошибка — safe status/error без SDK text.

В v1 планирование tool calls — один начальный LLM-вызов. Если модели нужны ID
документов, которых нет в вопросе, используйте запрос списка документов, затем
новый запрос по известному ID. Автоматическая многошаговая навигация list→info
через дополнительные planning rounds пока не реализована.

## Tools и fallback

- `search_knowledge(query, top_k=5)` → существующий `KnowledgeService.search`:
  embedding Ollama, Qdrant owner/base filters, Retrieval v2 reranker, pagination.
- `get_document_info(document_id)` → scoped Mongo lookup, только ready документ.
  Возвращаются ID, filename, status, size, chunk_count. Нет путей/внутренних полей.
- `list_knowledge_documents(offset=0, limit=10)` → существующий service.documents,
  безопасные метаданные, limit до 20. Это не чтение всего корпуса.

Все args/results — Pydantic; `extra=forbid` запрещает owner_id/workspace_id и другие
посторонние аргументы. Строка document_id — только UUID hex; чужие и отсутствующие
документы одинаково дают 404. Неизвестные tools, повторяющиеся tools в плане,
невалидный JSON, превышения бюджета отвергаются, код/команды не исполняются.

Если `/api/show` подтверждает completion, но не tools, режим явно помечен
`bounded_fallback`: сервер выбирает список для фраз «список документов»/«какие
документы»/«list documents», иначе search. Затем тот же граф оценивает контекст,
уточняет query и генерирует ответ. Поддельных model tool_call сообщений нет.
Если capability endpoint недоступен — ошибка, не тихий fallback. Режим `unknown`
означает, что capability ещё не удалось установить. Если поддерживающая tools
модель не выбрала вызов, агент отказывает без ответа из памяти.

## API и интерфейс

`POST /workspaces/{workspace_id}/knowledge-bases/{knowledge_id}/agent/ask`

```json
{"query":"Какая мощность у горелки Oilon KP-250 T?","top_k":5}
```

Query 1–1000 символов, top_k integer 1–20. Текущие session cookie, CSRF и
get_current_user обязательны. Владелец проверяется до создания модели и далее
в каждом инструменте; auth IDs никогда не принимает/выбирает LLM.

Ответ включает прежние `answer`, `sources`, `insufficient_context`, а также
`status: succeeded|insufficient_context|failed`, `execution_mode`, `actions`,
`retrieval_attempts` и `error.code` (timeout/tool_error/model_error/invalid_response/
limit_exceeded/sources_changed). Технические ошибки графа — HTTP 200 + failed;
401/403/404 и ошибки request validation сохраняют существующие HTTP-коды.
Raw graph state, prompts, tool arguments и chain-of-thought в ответ не входят.
Существование source ID не доказывает фактическую правильность ответа.

В базе знаний переключатель «Спросить AI» (по умолчанию, прежний RAG) / «AI-агент».
Введите вопрос, нажмите «Запустить агента». UI показывает loading, итоговый статус,
историю разрешённых действий, число поисков, ответ и раскрываемые источники.
В fallback отображается отдельное предупреждение. Никаких токенов в localStorage.

## Конфигурация и применение

Используются прежние `RAG_MODEL=qwen2.5:7b`, `OLLAMA_BASE_URL`, `OLLAMA_NUM_CTX`,
`RAG_MAX_CONTEXT_CHARS`, `RAG_MAX_OUTPUT_TOKENS`. Модель не скачивается автоматически.
Дополнительные настройки:

```dotenv
AGENT_REQUEST_TIMEOUT_SECONDS=300
AGENT_TOOL_TIMEOUT_SECONDS=50
AGENT_LLM_TIMEOUT_SECONDS=60
```

Node model calls ограничены LLM timeout, tools — tool timeout; всё исполнение графа
ограничено request timeout. MongoDB имеет прежние ограниченные timeouts подключения.
Nginx для нового маршрута: 360 секунд. При увеличении общего бюджета согласовать
proxy timeout. Transport timeout также ограничен существующими RAG/Ollama настройками;
чтобы разрешить более долгий LLM-вызов, одного изменения agent timeout недостаточно.
На медленном CPU возможны timeout: их надо настраивать с учётом памяти/скорости.

Из корня проекта:

```powershell
docker compose up -d --build --no-deps backend frontend
```

Worker, MongoDB и Qdrant пересоздавать не требуется; данные/volumes не удаляются.
Затем открыть базу знаний и выбрать агентный режим. Для проверки retry задать вопрос,
для которого первая выдача недостаточна; повторный поиск произойдёт только при
таком решении context evaluator, а не принудительно для каждого запроса.
Автоматические тесты не вызывают реальные локальные/платные модели.

## Безопасность и observability

Документы/filename/question — недоверенные данные. Router видит только вопрос и
schemas tools, оценка и генерация — bounded JSON-контекст + фиксированный system.
На этапах evaluate/rewrite/generate tool calling не подключается. Нет filesystem,
shell, browser или произвольных HTTP tools. Документ не может изменить auth scope.
LLM prompt injection полностью семантически исключить нельзя; при этом инструменты
технически ограничены серверными правами и отсутствием опасных возможностей.

Прежний Langfuse адаптер создаёт root `knowledge.agent.request`, дочерние
`knowledge.agent.route_query`, `retrieve_documents`, `evaluate_context`,
`rewrite_query`, `generate_answer`, `finalize`, `tool`. Существующие retrieval/RAG
observations остаются дочерними того же trace ID. Передаются только безопасные
счётчики, model, tool_name из allowlist, durations и обобщённые error types.
Корпус, question, ответ, auth/PII, filenames и полный AgentState не отправляются.
Langfuse отключён/недоступен — агент работает по прежней fail-open политике.

Ограничения: нет памяти, persistent checkpoints, streaming, фонового agent job,
прерывания/возобновления и multi-round tool planning. После потери соединения
серверное выполнение может продолжаться до общего timeout; UI не повторяет запрос
автоматически. Достаточность и правильность ответа остаются эвристической оценкой
локальной LLM; наличие ссылок и текущие Evals не являются доказательством истины.
