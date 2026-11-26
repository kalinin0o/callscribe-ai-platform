# Архитектура CallScribe 2.0

[Вернуться к README](../README.md)

Документ отражает текущий код. Архитектура — модульный монолит: общее FastAPI-приложение,
React frontend и отдельный Python worker. Dialogue Analytics и AI Knowledge имеют
свои сервисы и модели, разделяя авторизацию, workspaces, MongoDB и инфраструктуру.

## Общая архитектура

```mermaid
flowchart LR
    UI["React + TypeScript<br/>Mantine AppShell"] --> Proxy["Nginx<br/>/api reverse proxy"]
    Proxy --> API["FastAPI<br/>Session auth + CSRF + owner scope"]

    subgraph Backend["Backend: модульный монолит"]
        API --> Transcription["Transcription / audio ASR"]
        API --> Analytics["Dialogue Analytics<br/>files + analyses"]
        API --> Knowledge["AI Knowledge<br/>документы + Retrieval v2"]
        API --> RAG["LangChain RAG"]
        API --> Agent["LangGraph Agent"]
        RAG --> Knowledge
        Agent --> RAG
        Agent --> Tools["Knowledge tools<br/>Direct или MCP Client"]
        Tools -->|Direct| Knowledge
        Tools -->|Streamable HTTP| MCP["MCP Server<br/>тот же backend"]
        MCP --> Knowledge
    end

    Transcription --> Mongo
    Transcription --> Files
    Analytics --> Mongo[("MongoDB<br/>сессии, метаданные, задачи, результаты")]
    Knowledge --> Mongo
    Analytics --> Files[("Оригиналы файлов<br/>volume / bind mounts")]
    Knowledge --> Files

    subgraph Background["Отдельный worker-процесс"]
        WT["TranscriptionWorker"] --> ASR["faster-whisper / CPU int8 subprocess"]
        ASR --> Cache[("Локальный кэш ASR-моделей")]
        WA["AnalysisWorker"] --> Providers["LLMProvider registry<br/>Mock / Ollama / OpenAI / Gemini"]
        WI["KnowledgeIndexWorker"] --> Extract["LlamaIndex<br/>извлечение + chunking"]
    end

    Mongo -->|атомарный захват задач| WA
    Mongo -->|задания индексации| WI
    WA -->|результаты + progress| Mongo
    WI -->|статусы + метаданные| Mongo
    Files --> Extract
    Extract --> Embed["EmbeddingProvider<br/>mxbai-embed-large"]
    Knowledge --> Embed
    Embed --> Ollama["Ollama<br/>Windows host / локальный сервер"]
    WI -->|чанки + embeddings| Qdrant[("Qdrant<br/>векторы + scoped payload")]
    Knowledge -->|поиск кандидатов| Qdrant
    RAG -->|ChatOllama| Ollama
    Agent -->|план, оценка, rewrite| Ollama
    Providers --> Ollama
    Providers --> Cloud["OpenAI / Gemini APIs<br/>только при явном выборе"]
    RAG -.-> LF["Langfuse<br/>опциональные безопасные traces"]
    Agent -.-> LF
    MCP -.-> LF
```

Стрелки показывают зависимости и основной поток данных. RAG и LangGraph выполняются
в backend; в background worker вынесены анализ диалогов и индексация документов.
Имена внутренних сервисов соответствуют текущему Compose; Ollama и необязательный
Langfuse не разворачиваются отдельными сервисами этого Compose.

### Границы компонентов

| Компонент | Ответственность | Код |
| --- | --- | --- |
| FastAPI | Lifespan, подключение routers и инфраструктуры | [main.py](../backend/app/main.py) |
| Auth / workspaces | Пользователь, session/CSRF, owner-scoping | [auth](../backend/app/modules/auth/), [workspaces](../backend/app/modules/workspaces/) |
| Dialogue Analytics | Файлы, preflight, идемпотентность, задачи и отчёты | [files](../backend/app/modules/files/), [analyses](../backend/app/modules/analyses/) |
| Worker | Два ограниченных consumer: анализ и индексация | [worker.py](../backend/app/worker.py) |
| AI Knowledge | Документы, extraction, indexing, retrieval и reranking | [knowledge](../backend/app/modules/knowledge/) |
| RAG | Контекст, generation, проверка источников и актуальности | [rag.py](../backend/app/modules/knowledge/rag.py) |
| LangGraph | Управляемый граф и ограниченные инструменты | [agent](../backend/app/modules/knowledge/agent/) |
| MCP | Официальные Server/Client и закрытый Streamable HTTP | [mcp](../backend/app/modules/knowledge/mcp/) |
| AI adapters | Классификация, embeddings и локальный RAG transport | [infrastructure](../backend/app/infrastructure/) |
| UI | AppShell, страницы продуктов и существующие HTTP API | [frontend/src](../frontend/src/) |

## Потоки данных

### Dialogue Analytics

1. API проверяет сессию, workspace, формат/размер XLSX и импортирует Dialogue/Message.
2. Оригинал сохраняется по серверным идентификаторам; диалоги и реплики — в MongoDB.
3. Создание анализа проходит preflight и атомарную защиту Idempotency-Key/active slots.
4. Worker атомарно захватывает queued-задачу и использует сохранённые provider/model.
5. Каждый диалог проходит существующий LLMProvider; ответ валидируется Pydantic.
6. Результаты фиксируются с fencing и durable pending-result projection; Python
   рассчитывает агрегаты, frontend получает статус и отчёт через polling/API.
7. После сбоя подтверждённые строки доступны, продолжение запускается явно на том
   же analysis ID. Неопределённые вызовы требуют отдельного согласия пользователя.

Для классификации используется registry Mock/Ollama/OpenAI/Gemini. RAG/агент имеют
другую операцию — свободный ответ по документам через существующий OllamaRAGChain;
они не используют классификационный yes/no/unknown интерфейс как второй registry.

### AI Knowledge: индексация и поиск

1. Оригиналы PDF/DOCX/TXT/MD хранятся отдельно от MongoDB; сохраняются метаданные.
2. KnowledgeIndexWorker извлекает текст через LlamaIndex readers и разбивает на чанки.
   Текущий splitter использует символьный бюджет и overlap; для PDF сохраняется страница.
3. Отдельный EmbeddingProvider вызывает локальную `mxbai-embed-large`, проверяя
   конечные векторы размерности 1024. В Qdrant используется cosine distance.
4. Векторный payload связан с workspace, knowledge base, document и поколением индекса.
5. Поиск в backend использует тот же EmbeddingProvider, расширенный пул Qdrant и
   Python reranker. Исходный cosine score не заменяется rerank score.
6. MongoDB дополнительно проверяет актуальность документов; удалённые или старые
   поколения не должны попадать в ответ.

### RAG

RAGService вызывает существующий Retrieval v2. Контекст содержит целые найденные
фрагменты, название, страницу и стабильный source ID; размер ограничен настройками.
LangChain формирует prompt и выполняет async ChatOllama-вызов со structured output
и Pydantic-валидацией.
Без фрагментов генерации нет. После I/O повторно проверяются scope и версии документов.
Невалидные source IDs не выдаются пользователю. Ссылка на источник не доказывает
фактическую правильность текста; нет отдельной автоматической верификации каждого числа.

## Граф AI-агента

Ниже реальные узлы и переходы из
[AgentService.build_graph](../backend/app/modules/knowledge/agent/service.py).

```mermaid
flowchart TD
    Begin(["START"]) --> Route["route_query<br/>маршрут и план инструментов"]
    Route -->|"documents / metadata"| Retrieve["retrieve_documents<br/>вызов allowlisted tools"]
    Route -->|"abstain / ошибка"| Final["finalize<br/>проверка scope и источников"]
    Retrieve -->|"успех"| Evaluate["evaluate_context<br/>оценка достаточности"]
    Retrieve -->|"ошибка"| Final
    Evaluate -->|"контекст достаточен"| Generate["generate_answer<br/>существующий RAGService"]
    Evaluate -->|"недостаточно, поисков меньше 2"| Rewrite["rewrite_query<br/>уточнение поискового запроса"]
    Evaluate -->|"metadata / завершено / ошибка"| Final
    Evaluate -->|"недостаточно, лимит исчерпан"| Final
    Rewrite -->|"успех"| Retrieve
    Rewrite -->|"ошибка"| Final
    Generate --> Final
    Final --> Finish(["END"])
```

- `route_query`: проверка поддержки tool calling, план из allowlisted инструментов;
  при отсутствии поддержки используется явно обозначенный bounded fallback.
- `retrieve_documents`: выполнение плана через Direct либо MCP client; поиск
  переиспользует KnowledgeService/Retrieval v2, не создавая другой retrieval pipeline.
- `evaluate_context`: metadata-запрос получает ответ из безопасных метаданных;
  для document-запроса локальная модель оценивает достаточность источников.
- `rewrite_query`: при недостатке контекста уточняет запрос; суммарно до двух поисков.
- `generate_answer`: существующий RAGService получает уже найденный snapshot,
  без дублирования embedding/search на этапе генерации.
- `finalize`: проверка доступности базы/источников, безопасный итог или отказ.

Всего допускается до шести вызовов инструментов, recursion limit графа — 12.
Есть бюджеты времени запроса, инструмента и LLM. Checkpointer, persistent memory,
streaming, shell tools и произвольные HTTP tools не включены. Пользователю возвращаются
безопасные названия действий, статус и количество поисков; chain-of-thought не раскрывается.

## MCP и авторизация

MCP server смонтирован в backend на `/internal/mcp`; отдельного контейнера нет.
Официальный ClientSession выполняет initialization, tools/list и tools/call через
Streamable HTTP. Встроенный клиент использует ASGI HTTP transport внутри процесса;
отдельный тест также проверяет TCP-обмен с uvicorn на loopback.

Контекст owner/workspace/base берётся из проверенной HTTP-сессии. Внутренняя случайная
capability краткоживущая, request/process-scoped; проверяются срок, отзыв сессии и
доступ к базе. LLM не передаёт идентификатор владельца и не получает credentials.

Инструменты: `search_knowledge`, `list_knowledge_documents`, `get_document_info`.
`AGENT_TOOL_TRANSPORT=direct|mcp` задаёт режим явно. Ошибки MCP, особенно 401/403,
не включают автоматический Direct fallback. Внешний OAuth ещё не реализован.

## Хранение и эксплуатация

| Хранилище | Содержимое / подключение |
| --- | --- |
| MongoDB | Пользователи, сессии, workspaces, файлы, диалоги, analyses/results, документы и статусы индексации; named volume `mongo_data` |
| Qdrant | Чанки, embeddings и фильтруемые метаданные; named volume `qdrant_data` |
| Audio originals | Named volume `audio_storage`, общий для API и worker |
| ASR models | Named volume `asr_models`, локальный кэш worker |
| Excel originals | Named volume `file_storage`, общий для API и worker |
| Knowledge originals | Bind `./knowledge_storage`; worker читает его read-only |
| Evaluation reports | Bind `./evaluation_reports`; отчёты и SHA-256 bindings исключены из Git |
| Ollama | Отдельный локальный сервер, для Windows Docker Desktop — `host.docker.internal:11434` |

Claim token, lease/heartbeat и абсолютный deadline защищают состояние анализа.
Unique indexes обеспечивают идемпотентность и active slots. Reconciliation исправляет
оборванные импорты/reservations и восстанавливает подтверждённые pending responses,
не повторяя автоматически внешние LLM-вызовы. Exactly-once для таких вызовов не обещается.

Langfuse выключен по умолчанию; подключение SDK опционально и fail-open. Traces
используют безопасные метаданные вместо cookies, credentials и полных документов.

## Границы текущей версии

- Анализ принимает Excel и готовые ASR-транскрипты; диаризация пока не реализована.
- PDF без текстового слоя требует OCR вне текущего pipeline.
- Внешняя OAuth-авторизация MCP и постоянная память чата отсутствуют.
- Результаты Evals требуют проверенной разметки; они не гарантируют корректность RAG.
- Публикация исходников не означает готовность сетевого production-развёртывания.

## Транскрибация

TranscriptionWorker использует тот же worker-процесс и MongoDB, отдельный consumer и управляемый ASR subprocess. Аудио хранится в audio_storage, модели — в asr_models. После явного действия пользователя завершённый транскрипт материализуется в существующих files/dialogues/utterances и передаётся AnalysisService. Диаризации нет. [Запуск и API](transcription.md).
