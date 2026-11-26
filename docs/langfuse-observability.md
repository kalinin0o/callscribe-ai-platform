# Langfuse Observability: AI Knowledge / RAG

Опциональная интеграция официального Python SDK **langfuse==5.2.0**.
Используется актуальный manual API `start_observation`, дочерние observations,
`update`, `end`; [официальный API SDK](https://python.reference.langfuse.com/langfuse).
Новых сервисов, публичных endpoints, MongoDB/Qdrant-полей и frontend-изменений нет.

## Включение

По умолчанию `LANGFUSE_ENABLED=false`: SDK не создаётся, сеть Langfuse не вызывается.
Добавьте самостоятельно в локальный `.env` (реальные ключи не коммитить):

```dotenv
LANGFUSE_ENABLED=true
LANGFUSE_BASE_URL=https://cloud.langfuse.com
LANGFUSE_PUBLIC_KEY=pk-lf-...
LANGFUSE_SECRET_KEY=sk-lf-...
LANGFUSE_TIMEOUT_SECONDS=2
```

URL должен соответствовать региону/инстансу вашего проекта Langfuse. Допускаются
http(s) origin без credentials, query, fragment или path prefix. Некорректный URL,
отсутствующие ключи или ошибка инициализации отключают отправку, не RAG.
Ключи брать в настройках проекта Langfuse. Не публиковать ключи в командах/логах.

Один раз после обновления Python-зависимостей и кода, из корня проекта:

```powershell
docker compose up -d --build --no-deps backend
```

При дальнейшей смене только `.env` пересоздать backend для перечитывания env:

```powershell
docker compose up -d --no-deps --force-recreate backend
```

Пересборка frontend/worker не нужна. Общий Compose env anchor передаёт настройки
также worker, но observations создаются только внутри RAG-вызова, не при индексации
или Dialogue Analytics. Для будущего локального Langfuse укажите, например,
`LANGFUSE_BASE_URL=http://host.docker.internal:3000` и ключи именно локального
проекта. Локальный Langfuse и его зависимости на этом этапе не разворачиваются.
Адрес и порт — пример, сервер должен уже существовать и быть доступным контейнеру.

## Этапы

Один `/ask` создаёт новый случайный trace ID, независимый от пользователя, cookies
и внешнего traceparent. Корень `knowledge.rag.request`, дочерние этапы:

| Observation | Безопасные данные |
| --- | --- |
| `question` | длина вопроса, top_k |
| `embedding` | имя embedding-модели |
| `qdrant` | число документов в scoped partition, возвращённых кандидатов/документов |
| `reranking` | размер candidate pool, число выдаваемых чанков/документов |
| `context` | число переданных чанков/документов, длина сериализованного JSON-контекста в символах/UTF-8 bytes, признак ограниченного контекста |
| `generation` | модель Ollama, число чанков |
| `answer` | длина ответа, число source IDs, insufficient_context |

Полные имена имеют префикс `knowledge.rag.`. Каждый выполненный этап содержит
`duration_ms`, status и при ошибке обобщённый `error_type`: timeout/cancelled,
http_4xx/http_5xx, provider_error/internal_error. Ошибки не содержат message/stack.
Root содержит общее время и итоговую достаточность/число источников.

Qdrant observation может быть несколько: по существующим collection/partition.
Если документов или результатов нет, генерации и соответствующих observations
не будет. При отказе до поиска последующие этапы также отсутствуют. Duration —
время серверной операции, а не полной сети от браузера. Token usage и стоимость
на этом этапе не измеряются.

## Безопасность

В traces **не передаются**:

- Сам вопрос, system/human prompt, JSON-контекст, ответ модели, текст чанков.
- Файлы целиком, filenames, локальные пути, содержимое embeddings.
- User/workspace/base/document/chunk IDs, email, cookie, CSRF, authorization headers.
- API-ключи, URL инфраструктуры, сырые exception messages/traceback.

Передаются только allowlisted числа, bool, фиксированные названия операций,
разрешённые модели и обобщённые статусы. Отдельный OTel TracerProvider не становится
глобальным. Manual observations не активируют HTTP/LangChain auto-instrumentation;
LangChain callbacks не подключаются, прежний запрет LangSmith tracing сохраняется.
Дополнительный SDK export-mask удаляет неразрешённые attributes, включая IO и
унаследованные пользовательские metadata. Исключения не передаются SDK для
автоматической записи stack/exception events. Environment=`callscribe`,
release=`knowledge-observability-v1`, service=`callscribe-knowledge` — константы.

## Надёжность и первый trace

1. Включить настройки и пересоздать backend.
2. В существующем интерфейсе базы знаний с индексированными документами выполнить
   один «Спросить AI». Это обычный локальный Ollama-запрос, не платный API.
3. Подождать несколько секунд (batch interval 5s), открыть Traces своего Langfuse
   проекта, найти `knowledge.rag.request`, environment `callscribe` по времени.
4. Проверить дочерние этапы и счётчики; input/output должны оставаться пустыми.

SDK отправляет batches в фоне с ограниченным HTTP timeout. На HTTP hot path нет
`auth_check`, `flush`, удалённого prompt management или дополнительного LLM-вызова.
Ошибки start/update/end и инициализации игнорируются с одним безопасным warning.
Нет гарантии доставки: при недоступности Langfuse, переполнении очереди или аварийном
завершении процесса часть traces может потеряться. Неверный API-ключ может дать
отсутствие traces при успешном RAG — проверяйте настройки сервера/проекта.
После исправления ошибки инициализации перезапустите backend (клиент кешируется).
SDK выполняет своё штатное завершение/flush при нормальном выходе процесса;
force-flush в HTTP-обработчик намеренно не добавлен.

Standalone Semantic Search и retrieval-only Evals не создают RAG trace. Evals в
режиме rag используют тот же RAG и могут создавать traces, если флаг включён.
Алгоритмы Retrieval v2, reranking, chunking, число вызовов и Evals не изменены:
в существующем search добавлены только context managers для измерения операций.

Проверки (все Ollama/Qdrant/Langfuse обращения замоканы; integration использует
только отдельные синтетические данные MongoDB):

```powershell
cd backend
$env:CALLSCRIBE_RUN_INTEGRATION='1'
.\.venv\Scripts\python.exe -m pytest tests/test_langfuse_observability.py tests/test_rag.py tests/test_knowledge_search.py tests/test_knowledge_reranker.py -q
```
