# MCP integration: AI Knowledge

Официальный Python SDK `mcp==2.3.0`, реальный Streamable HTTP JSON-RPC. Используется
актуальный low-level `Server(on_list_tools=..., on_call_tool=...)`, Pydantic schemas,
`streamable_http_app(stateless_http=True,json_response=True)` и официальный
`ClientSession` + `streamable_http_client`. Python SDK 2.x использует snake_case
поля (`structured_content`, `is_error`); wire format остаётся стандартным MCP.
[Официальный SDK](https://github.com/modelcontextprotocol/python-sdk),
[ASGI hosting](https://github.com/modelcontextprotocol/python-sdk/blob/main/docs/run/asgi.md).

## Архитектура

Новый модуль `backend/app/modules/knowledge/mcp/`: `server.py`, `client.py`.
MCP монтируется в тот же FastAPI backend: `/internal/mcp`. Lifespan MCP transport
manager запускается/закрывается вместе с backend после подключения MongoDB.
Новых сервисов, портов, коллекций и изменений Qdrant/Retrieval/Evals нет.

```text
Browser session + CSRF → existing agent API
 → internal scoped capability (TTL, session revocation checked)
 → MCP SDK ClientSession: initialize → tools/list → tools/call
 → ASGI HTTP transport → closed MCP middleware
 → MCP Server → existing KnowledgeTools → existing services / Retrieval v2
```

Это не прямой вызов Python-функции вместо протокола: SDK сериализует requests,
выполняет initialize/list/call через HTTP ASGI transport, сервер SDK обрабатывает
сообщения и structured results. Встроенный клиент использует фиксированный
in-process URL `http://localhost/mcp`; он не идёт через внешний reverse proxy и
не пересылает cookies наружу. Произвольных MCP URLs от LLM/frontend нет.
Это также избегает маршрутизации временной capability в другой worker-процесс.
Отдельный тест проверяет тот же server через настоящий TCP + uvicorn на loopback.

## Инструменты

| Tool | Args | Result |
| --- | --- | --- |
| `search_knowledge` | query 1–1000 chars, top_k int 1–20 | существующий KnowledgeSearchResponse с авторизованными chunks |
| `list_knowledge_documents` | offset 0–10000, limit 1–20 | DocumentList: id, filename, status, size, chunk_count |
| `get_document_info` | document_id UUID hex | SafeDocument того же ограниченного состава |

Input/output JSON schemas выдаются через tools/list. Pydantic `extra=forbid`
отвергает owner_id/workspace_id/knowledge_id и произвольные дополнительные args.
Server вызывает существующий `KnowledgeTools.invoke`; retrieval/embedding не
дублируются. Серверные budgets: до 6 tools и 2 searches на capability; клиент
агента сохраняет собственные прежние budgets. Возвращается structured content;
text content — только безопасное «Tool completed», без дублирования всего текста.

MCP request body ограничен 16 KiB. Structured result ограничен
`MCP_MAX_RESULT_BYTES`; при превышении — `result_too_large` без обрезки/частичного
успеха. Неизвестный tool, invalid input, timeout и backend error дают безопасный
MCP `isError` + allowlisted code, без SDK exception text и echo входных данных.

## Закрытая авторизация

Внешний OAuth/MCP resource authorization **пока не реализован**. Сервер не
предназначен для прямого подключения Claude Desktop/другого внешнего клиента.
Нет публичного token endpoint, общего статического ключа, service-account токена,
передачи owner_id моделью или режима анонимного чтения. MCP не принимает cookies
как credentials: даже обычная авторизованная browser cookie сама по себе даёт 401.

1. Browser-facing agent endpoint использует прежние get_current_user, Origin и
   CSRF. Пользователь не может передать owner_id в JSON.
2. Только доверенный backend выдаёт случайную 256-bit Bearer capability. В памяти
   она привязана к текущей сессии, owner, workspace и knowledge base после обычной
   проверки прав. Credentials никогда не входят в AgentState/tool args/LLM prompts.
3. Каждое HTTP сообщение MCP (включая initialize, tools/list, GET, DELETE) проверяет
   capability, срок, существующую MongoDB-сессию и owner/base. Logout/истечение
   сессии немедленно запрещают последующие сообщения, независимо от TTL capability.
4. Capability живёт не дольше agent request budget + 30s, удаляется в finally;
   максимум 128 активных capability на процесс. Секреты в SecretStr/repr скрыты,
   не сохраняются в MongoDB, reports, Langfuse или Git.
5. Каждый tool снова проверяет base/owner. document_id ищется только внутри scope;
   чужие и отсутствующие документы одинаково дают 404. Нет filesystem, shell,
   sampling, browser или произвольных HTTP tools.

Для точного MCP endpoint обычный cookie-CSRF middleware заменяется mandatory
Bearer capability middleware: ambient cookie-аутентификация там отсутствует.
Это **не** отключает CSRF на `/agent/ask`, RAG, upload или других API. Origin при
наличии проверяется; SDK DNS rebinding protection оставлена включённой с allowlist
локальных host/backend. OPTIONS/неизвестные сообщения не дают анонимный доступ.
MCP 401 возвращает `WWW-Authenticate: Bearer`, без объявления несуществующего OAuth.

Для внешних клиентов будущий этап должен реализовать полноценный per-user OAuth,
PKCE/resource metadata/scopes и HTTPS, сохранив owner-scoping. Не заменять это
копированием browser cookies, статическим admin token или открытой выдачей capability.

## LangGraph и direct fallback

По умолчанию `AGENT_TOOL_TRANSPORT=direct`, как раньше. При выборе `mcp` backend
создаёт официальный SDK client, выполняет initialize/tools/list и проверяет точное
множество tools и schemas. Только затем передаёт request-scoped MCPKnowledgeTools
существующему AgentService через server-only factory. Model tool calling остаётся
прежним: выбирает разрешённые tools, фактическое выполнение идёт через MCP.
Результаты валидируются существующими Pydantic-схемами, источник и финальный ответ
проверяет прежний RAG. MCP не создаёт дополнительного retrieval/LLM-вызова.

Direct — **явный конфигурационный fallback**, а не автоматическое восстановление.
При 401/403/404 сервер/клиент сохраняют отказ, local tool не вызывается. При
недоступности MCP, несовместимых schemas, превышении лимита или иных ошибках
возвращается контролируемая ошибка, без тихого переключения на direct. Ошибки
инициализации транспорта возникают до графа; ошибки tool внутри графа сохраняют
прежний safe status/error. HTTP-коды авторизации не заменяются успешным ответом.

## Конфигурация и применение

В локальном `.env`:

```dotenv
MCP_ENABLED=true
AGENT_TOOL_TRANSPORT=mcp
MCP_TIMEOUT_SECONDS=55
MCP_MAX_RESULT_BYTES=262144
```

MCP timeout применяется к handshake, auth и RPC, поверх него действуют прежние
agent/tool/request timeouts. Если общий tool budget короче MCP timeout, действует
меньший. Default: `MCP_ENABLED=false`, `AGENT_TOOL_TRANSPORT=direct`.
MCP transport при disabled server возвращает 503 и не включает direct автоматически.
Настройки передаются общим Compose env anchor; worker не использует этот transport.

Из корня проекта после изменения кода/зависимостей:

```powershell
docker compose up -d --build --no-deps backend
```

Frontend менять/пересобирать не нужно. Для дальнейшей смены только `.env`:

```powershell
docker compose up -d --no-deps --force-recreate backend
```

Для возврата на direct достаточно выставить `AGENT_TOOL_TRANSPORT=direct` и
пересоздать backend; MCP_ENABLED можно выключить. Данные/volumes не удаляются.

## Проверки без моделей

Из корня проекта, используя существующую backend .venv:

```powershell
Push-Location backend
# Реальный TCP обмен SDK client → uvicorn → SDK server, синтетические документы:
.\.venv\Scripts\python.exe -m pytest tests/test_knowledge_mcp.py -k real_tcp_protocol_exchange -q
# Полный целевой MCP набор, HTTP-agent тест использует только тестовую MongoDB:
$env:CALLSCRIBE_RUN_INTEGRATION='1'
.\.venv\Scripts\python.exe -m pytest tests/test_knowledge_mcp.py -q
Pop-Location
```

Это не фиктивные tools/list/call responses: настоящий SDK server выполняет их,
бизнес-сервисы и модели заменены fake. TCP тест слушает только 127.0.0.1 на
случайном свободном порту и не использует API-ключи/Ollama/платные API.
В рабочем UI после включения MCP выберите «AI-агент» в базе знаний. Это уже
обычный реальный локальный Ollama-анализ вопроса, не автоматический dev-тест.
Простой unauthenticated POST `/internal/mcp` должен дать 401, не tools/list.
Не вставляйте реальные session/capability credentials в терминал, F12 или логи.

## Langfuse и ограничения

Наблюдаемость использует прежний fail-open адаптер: `knowledge.mcp.client` и
`knowledge.mcp.server`, имя инструмента из allowlist, duration, статус/error_type,
число результатов. В агенте они имеют тот же trace ID; scoped server context
передаётся внутри процесса, не через недоверенный MCP `_meta`. Самостоятельный
закрытый server tools/call может создать `knowledge.mcp.request`.
Не передаются query, тексты chunks, filenames, IDs пользователя, session/Bearer,
целые документы и raw exceptions. SDK debug logs отключены. При выключенном или
недоступном Langfuse MCP продолжает работать.

Ограничения: закрытый внутренний transport, нет OAuth/external registration,
внешних MCP servers или persistent MCP sessions. Stateless JSON mode не открывает
долгоживущий SSE channel. Capability in-memory, scoped к процессу и запросу;
перезапуск прекращает старые соединения. Нет автоматических retries/fallback;
после сбоя нужен явный новый запрос. В production закрытый путь следует оставлять
недоступным с публичного ingress; он всё равно требует недоступную извне capability.
