# CallScribe 2.0

**AI-платформа для анализа клиентских диалогов и работы с документами команды.**

Из Excel — в структурированную аналитику. Из технической документации — в поиск,
ответы с источниками и управляемый AI-агент.

![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB?style=flat-square&logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?style=flat-square&logo=fastapi&logoColor=white)
![React](https://img.shields.io/badge/React-20232A?style=flat-square&logo=react&logoColor=61DAFB)
![TypeScript](https://img.shields.io/badge/TypeScript-3178C6?style=flat-square&logo=typescript&logoColor=white)
![MongoDB](https://img.shields.io/badge/MongoDB-47A248?style=flat-square&logo=mongodb&logoColor=white)
![LangGraph](https://img.shields.io/badge/LangGraph-1C3C3C?style=flat-square)
![MCP](https://img.shields.io/badge/MCP-Streamable_HTTP-333333?style=flat-square)
![Docker Compose](https://img.shields.io/badge/Docker-Compose-2496ED?style=flat-square&logo=docker&logoColor=white)

![Обзор CallScribe 2.0: рабочие пространства, файлы, анализы и базы знаний](docs/screenshots/dashboard.png)

[Возможности](#возможности-и-сценарии) · [Архитектура](#архитектура) · [Запуск](#запуск-через-docker-compose) · [Тестирование](#тестирование-и-оценка-качества-rag) · [Roadmap](#roadmap)

## Возможности и сценарии

CallScribe объединяет два независимых продукта на общей платформе с авторизацией,
рабочими пространствами и разграничением доступа.

| Задача пользователя | Сценарий |
| --- | --- |
| Проверить разговоры по одному критерию | Загрузить Excel → задать вопрос → выбрать модель → получить классификацию каждого диалога и сводку |
| Найти факт в документации | Создать базу знаний → загрузить документы → проиндексировать → выполнить семантический поиск |
| Получить объяснение по источникам | Задать вопрос RAG → получить ответ и раскрываемые фрагменты документов |
| Выполнить поиск с уточнением | Запустить агента → просмотреть выполненные действия, ответ и источники |

Инженерная часть проекта: асинхронный Python backend, MongoDB-backed очередь,
атомарные переходы задач, адаптеры LLM, retrieval с reranking, LangGraph orchestration
и настоящий MCP transport. Frontend использует существующие API и показывает реальные
данные выбранного workspace. Скриншоты ниже сделаны в пользовательском тестовом окружении;
их значения не являются бенчмарком платформы.

## Аналитика диалогов

![Загрузка Excel и настройка LLM-анализа](docs/screenshots/dialogue-analytics.png)

1. Загрузить `.xlsx` и проверить импортированные диалоги.
2. Указать один аналитический вопрос и выбрать provider/model.
3. Запустить фоновую задачу и наблюдать статус и прогресс.
4. Открыть отчёт: категории **«Да / Нет / Не определено»**, объяснения, количество
   и проценты, диаграмма распределения и таблица.
5. При необходимости раскрыть исходный диалог в Drawer или продолжить остановленный анализ.

Импортёр автоматически определяет структуру по заголовкам:

| Формат | Обязательные колонки |
| --- | --- |
| Готовый текст диалога | `УТ`, `Диалог` |
| Отдельные реплики | `УТ клиента`, `Реплика`, `Роль` |
| Infinity | `id_infinity_connection`, `role_name`, `text`, `begin_time` |

Infinity группируется по connection ID; сообщения сортируются по времени с сохранением
исходного порядка при равных/отсутствующих метках. Форматы приводятся к общей модели
Dialogue/Message. Нет общего промежуточного CSV. LLM обрабатывает диалоги отдельно,
а результат проходит Pydantic-валидацию и сохраняется в MongoDB.

История, серверная пагинация и частичные результаты доступны повторно. Поиск и фильтр
категорий в таблице применяются к **текущей странице**, сводка — ко всему отчёту.

[Надёжность и продолжение анализа](docs/dialogue-analytics-stabilization.md)

## Базы знаний

![Документы базы знаний и состояния индексации](docs/screenshots/knowledge-base.png)

- Базы знаний внутри workspace, загрузка и удаление **PDF, DOCX, TXT, MD**.
- Оригиналы в файловом хранилище; метаданные и статусы — в MongoDB.
- Индексация в существующем worker: извлечение текста и chunking через LlamaIndex.
- Локальный EmbeddingProvider: Ollama `mxbai-embed-large`, векторы размерности 1024.
- Qdrant: cosine similarity и фильтры workspace/base/document, актуальность поколения индекса.
- Семантический поиск возвращает текст фрагмента, документ, страницу PDF и исходный score.

Переиндексация не должна размножать активные фрагменты. Удаление документа или базы
инициирует удаление соответствующих векторов. Сканированные PDF без текстового слоя
требуют OCR — автоматический OCR пока не реализован.

## RAG: ответы с источниками

```text
Вопрос → локальный embedding → Qdrant candidates → Retrieval v2 reranking
       → ограниченный контекст → LangChain + Ollama → ответ и источники
```

Retrieval v2 расширяет пул кандидатов и применяет rule-based reranker: обозначение
модели оборудования, параметр, единицы измерения и явные несовпадения. Исходный
Qdrant score сохраняется; порядок выдачи может отличаться от порядка cosine scores.

RAG переиспользует этот поиск, передаёт целые фрагменты в контексте ограниченного
размера и получает структурированный ответ через локальную `qwen2.5:7b`.
Проверяются source IDs и актуальность документов; при отсутствии фрагментов LLM
не вызывается. Пользователь может раскрыть использованный источник.

**Наличие ссылки не доказывает правильность ответа.** Технические значения нужно
сверять с исходным документом. Загруженные тексты считаются недоверенными данными;
инструкции в них не дают модели права менять scope или выполнять команды.

Чат хранит последние ответы только в состоянии страницы. Постоянной памяти диалога
нет; каждый запрос независим. Langfuse подключается опционально для наблюдения за
этапами поиска, reranking, контекстом и генерацией — без передачи полных документов.

## AI-агент на LangGraph

![AI-агент: действия, ответ и источники](docs/screenshots/ai-agent.png)

Граф управляет маршрутизацией запроса, выполнением инструментов, оценкой контекста
и генерацией через существующий RAG. При недостатке информации агент может уточнить
поисковый запрос и выполнить повторный поиск: **не более двух поисков и шести
вызовов инструментов** на запрос, с таймаутами и ограничением графа.

Если локальная модель поддерживает tool calling, используется её структурированный
план; иначе действует явно обозначенный ограниченный серверный fallback.
В интерфейсе показываются статус, действия и количество поисков, а не скрытые
рассуждения или внутренние промпты. Скриншот иллюстрирует UI, а не оценку точности LLM.

[Устройство агента](docs/langgraph-agent.md) · [Фактический граф](docs/architecture.md#граф-ai-агента)

## MCP: инструменты как протокол

Официальный Python MCP SDK предоставляет **Streamable HTTP** сервер внутри того же
FastAPI-приложения. LangGraph может использовать настоящий MCP Client: `initialize`
→ `tools/list` → `tools/call`.

| Инструмент | Назначение |
| --- | --- |
| `search_knowledge` | Поиск фрагментов в текущей базе знаний |
| `list_knowledge_documents` | Пагинированный список документов |
| `get_document_info` | Безопасные метаданные одного документа |

По умолчанию агент вызывает инструменты напрямую. Для MCP задаются
`MCP_ENABLED=true` и `AGENT_TOOL_TRANSPORT=mcp`. Оба режима переиспользуют те же сервисы.

MCP пока **закрытый внутренний transport**, а не публичный endpoint для произвольных
клиентов. Backend выдаёт краткоживущий scoped capability на основе текущей сессии;
каждое сообщение проверяет авторизацию. OAuth для внешних клиентов не реализован.
После отказа авторизации автоматического перехода на Direct нет.

[Протокол, авторизация и проверка MCP](docs/mcp-integration.md)

## Архитектура

Модульный монолит: один backend и один frontend, отдельный worker-процесс с двумя
обработчиками — Dialogue Analytics и индексация Knowledge. MongoDB хранит задания;
Redis/Celery/RabbitMQ для очереди не используются. RAG и агент выполняются в backend.

```mermaid
flowchart LR
    UI["React + TypeScript<br/>Mantine AppShell"] --> Proxy["Nginx<br/>/api reverse proxy"]
    Proxy --> API["FastAPI<br/>Session auth + CSRF + owner scope"]

    subgraph Backend["Backend: модульный монолит"]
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

    Analytics --> Mongo[("MongoDB<br/>сессии, метаданные, задачи, результаты")]
    Knowledge --> Mongo
    Analytics --> Files[("Оригиналы файлов<br/>volume / bind mounts")]
    Knowledge --> Files

    subgraph Background["Отдельный worker-процесс"]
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

[Подробная архитектура и граф агента](docs/architecture.md)

## Надёжность

| Механизм | Реализация |
| --- | --- |
| Атомарный захват | MongoDB claim переводит `queued → running` и назначает claim token |
| Lease и heartbeat | Ограниченный срок владения задачей и проверка активности worker |
| Deadline и fencing | Просроченная/чужая попытка не может зафиксировать успешное завершение |
| Idempotency-Key | Уникальный индекс; одинаковый ключ/параметры возвращают существующую задачу, другие параметры — конфликт |
| Preflight | Проверка файла, числа диалогов, размера входа, модели и консервативного бюджета контекста |
| Частичные результаты | Результат каждого диалога сохраняется отдельно; failed-отчёты остаются доступны |
| Resume | Явное продолжение того же analysis ID с пропуском подтверждённых результатов и защитой конкурентных запросов |
| Recovery | Восстановление importing-файлов, reservations, прерванных задач и сохранений с потерянным подтверждением MongoDB |

Для внешнего LLM-вызова не обещается exactly-once. Если вызов мог выполниться, но
ответ не подтверждён, продолжение требует согласия пользователя на возможный повтор.
Автоматические повторы платных вызовов отключены. Оценка контекста не выдаётся за
точное число токенов и не предполагает молчаливого обрезания диалога.

## Безопасность

![Вход в CallScribe 2.0](docs/screenshots/login.png)

- Argon2id для паролей, серверные сессии в MongoDB и HttpOnly-cookie.
- CSRF: разрешённый Origin, защитные заголовки и связанный с сессией токен.
- Проверка владельца workspace на уровне API и фильтрация MongoDB/Qdrant по scope.
- Owner/workspace контекст инструментов определяется сервером, а не LLM.
- Pydantic-схемы, allowlist моделей/инструментов, проверка форматов и лимитов загрузки.
- Серверные имена и безопасные пути файлов; секреты не хранятся во frontend localStorage.
- Опциональный fail-open Langfuse: сбой мониторинга не должен ломать RAG.

Compose ориентирован на локальную разработку: опубликованные порты привязаны к
loopback. Для внешнего развёртывания нужны HTTPS, Secure cookies, свои разрешённые
origins, ограниченный MongoDB account и закрытый доступ к инфраструктуре.
Перед публикацией и внешним развёртыванием используйте [checklist безопасности](SECURITY.md).

## LLM-провайдеры

| Провайдер | Использование | Настройка |
| --- | --- | --- |
| **Mock** | Тестовая классификация диалогов без смысловой оценки и внешних API | Выбран по умолчанию; ключи не нужны |
| **Ollama** | Локальный анализ; отдельная локальная генерация для RAG/агента | `OLLAMA_BASE_URL`, установленные модели |
| **OpenAI** | Анализ диалогов через официальный SDK | `OPENAI_API_KEY`, модель из allowlist |
| **Gemini** | Анализ диалогов через Google GenAI SDK | `GEMINI_API_KEY`, модель из allowlist |

Provider/model выбираются в UI перед запуском и сохраняются в задаче.
`GET /llm/models` сообщает настроенность ключа, но не обещает доступность облачной
модели без API-вызова. Локальные completion-модели обнаруживаются через Ollama;
embedding-only модели в список анализа не попадают. `LLM_PROVIDER_MOCK` сохранён
для legacy-совместимости и не подменяет выбор новой задачи.

## Технологический стек

| Область | Технологии |
| --- | --- |
| Backend | Python 3.12, FastAPI, Pydantic v2, pydantic-settings, PyMongo Async |
| Frontend | React, TypeScript, Vite, Mantine, Nginx |
| Данные | MongoDB, Qdrant, файловые volumes/bind mounts |
| Импорт | openpyxl, LlamaIndex readers и SentenceSplitter |
| AI | Ollama, OpenAI SDK, Google GenAI SDK, LangChain, LangGraph, MCP Python SDK |
| Наблюдаемость | Опциональный Langfuse |
| Проверки | pytest, frontend unit/API tests, Playwright, отдельный RAG Evals CLI |
| Запуск | Docker Compose; закреплённые Python requirements и pnpm lock-файлы |

## Запуск через Docker Compose

### 1. Установить окружение

Нужны [Docker Desktop](https://docs.docker.com/desktop/) с Linux containers и
[Docker Compose v2](https://docs.docker.com/compose/install/). В Docker Desktop
Compose входит в комплект. Для локальной разработки вне контейнеров используются
Python 3.12, Node.js 24 и pnpm 11.25.0.

Команды ниже — **PowerShell, из корня клонированного проекта**. Для Linux необходимо
также обеспечить UID 10001 права записи в bind-каталоги `knowledge_storage/` и
`evaluation_reports/`.

### 2. Клонировать репозиторий

```powershell
git clone https://github.com/kalinin0o/callscribe-ai-platform.git
cd callscribe-ai-platform
```

Команда предполагает, что репозиторий уже опубликован и доступен вашему аккаунту.

### 3. Создать `.env` и настроить MongoDB

```powershell
if (!(Test-Path .env)) { Copy-Item .env.example .env }
notepad .env
```

Задайте в `.env` **собственный длинный случайный URL-safe `MONGO_PASSWORD`**.
В шаблоне пароль и облачные API-ключи пусты. Существующий `.env` не перезаписывайте.
Compose формирует внутренний MongoDB URI, а URI для локального Python подставляет
значения из `.env`. Не добавляйте файл с секретами в Git.

MongoDB account создаётся при первом запуске с новым volume. Смена `.env` не меняет
пароль пользователя в существующей MongoDB — его нужно обновлять отдельно в БД.
Не удаляйте volume ради смены пароля.

### 4. Запустить сервисы

```powershell
docker compose config --quiet
docker compose up --build --detach --wait
docker compose ps
```

Запускаются **frontend, backend, worker, MongoDB и Qdrant**. Для первого Mock-анализа
Ollama и платные API не нужны. Пользовательские файлы и отчёты не входят в образ.

| Сервис | Адрес по умолчанию |
| --- | --- |
| Приложение | [http://127.0.0.1:5174](http://127.0.0.1:5174) |
| Backend | [http://127.0.0.1:8001](http://127.0.0.1:8001) |
| OpenAPI | [http://127.0.0.1:8001/docs](http://127.0.0.1:8001/docs) |
| MongoDB | `127.0.0.1:27018`, с аутентификацией |

Qdrant доступен backend по адресу `http://qdrant:6333`. Если в локальном Compose
включён host binding Qdrant, сохраняйте его только на `127.0.0.1`.

### 5. Проверить приложение и пройти Mock-сценарий

```powershell
Invoke-RestMethod http://127.0.0.1:8001/health
Invoke-RestMethod http://127.0.0.1:5174/api/health
```

Зарегистрируйтесь → войдите → создайте workspace → загрузите Excel → задайте вопрос
→ оставьте **Mock / mock-v1** → запустите анализ → откройте результаты.
Mock предназначен для проверки pipeline, а не для оценки смысла диалогов.

### 6. Подключить локальную Ollama

Установите [Ollama](https://ollama.com/download) на хосте и проверьте модели:

```powershell
ollama list
```

Если необходимых моделей нет, их можно **вручную скачать**:

```powershell
ollama pull qwen2.5:7b
ollama pull mxbai-embed-large
```

Для Docker Desktop на Windows в `.env` используется:

```dotenv
OLLAMA_BASE_URL=http://host.docker.internal:11434
```

`localhost` внутри контейнера относится к контейнеру. Ollama должна быть доступна
из Docker; не открывайте её порт в публичную сеть. Для другого Docker-хоста настройте
достижимый адрес и сетевые ограничения самостоятельно. Параметры контекста и timeout
находятся в `.env.example`; больший контекст требует больше памяти.

После изменения окружения пересоздайте сервисы; перед остановкой worker дождитесь
завершения активных задач:

```powershell
docker compose up -d --force-recreate --no-deps --wait backend worker frontend
```

Пересоздание frontend обновляет адрес backend у Nginx. Команда не удаляет volumes.
Для завершения работы используйте `docker compose down` без `--volumes`, если данные нужны.

## Тестирование и оценка качества RAG

Проверки разделены по слоям; их команды не являются заявлением о покрытии или
производственной нагрузке. В unit/integration тестах внешние модели подменяются.

**Backend: подготовка локального окружения и целевые проверки**

```powershell
py -3.12 -m venv backend/.venv
Push-Location backend
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.lock
.\.venv\Scripts\python.exe -m pip install --no-deps -e .
$env:CALLSCRIBE_RUN_INTEGRATION="1"
.\.venv\Scripts\python.exe -m pytest tests/test_analysis_stabilization.py tests/test_analyses_integration.py tests/test_mock_llm.py tests/test_worker.py -q
Pop-Location
```

Integration-тестам нужна доступная MongoDB с локальной конфигурацией `.env`;
используются изолированные тестовые данные. Дополнительные целевые проверки
RAG, агента и MCP находятся в `backend/tests/` и описаны в документации модулей.

**Frontend и реальный Docker Mock E2E**

```powershell
Push-Location frontend
pnpm install --frozen-lockfile
pnpm typecheck
pnpm build
node --test tests/*.test.mjs
pnpm test:e2e:mock
Pop-Location
```

Mock E2E проверяет браузер → API → MongoDB → отдельный Docker worker → сохранённый
отчёт. Нужны запущенные контейнеры, локальная backend `.venv` и браузер Playwright;
на Windows по умолчанию используется установленный Microsoft Edge.

**RAG Evals** — отдельный CLI поверх существующего Retrieval v2:

```powershell
docker compose exec backend python -m app.modules.knowledge.evaluation --auto --knowledge-name "горелки"
```

По умолчанию `retrieval-only`: без генерации, но с локальными embeddings.
Для явного запуска оценки ответов локальной Ollama добавьте `--mode rag`.
При неоднозначности сопоставления PDF CLI требует уточнить документ; отчёты
сохраняются локально в `evaluation_reports/` и не коммитятся.

Метрики: Hit/Recall@5 для одного размеченного источника, MRR и позиции релевантных
фрагментов. Полнота разметки ограничивает выводы; совпадение ожидаемых терминов не
доказывает фактическую правильность. Новые бенчмарки или оценки здесь не заявляются.

[Полное описание Evals](docs/rag-evaluation.md) · [Mock smoke](docs/dialogue-analytics-smoke.md)

## Структура проекта

```text
callscribe-ai-platform/
├── backend/
│   ├── app/
│   │   ├── main.py / config.py / worker.py
│   │   ├── modules/
│   │   │   ├── auth/                 # Сессии и CSRF
│   │   │   ├── workspaces/           # Владение и изоляция
│   │   │   ├── files/                # Excel → Dialogue / Message
│   │   │   ├── analyses/             # Задачи, результаты, resume, recovery
│   │   │   └── knowledge/
│   │   │       ├── agent/            # LangGraph
│   │   │       ├── mcp/              # Streamable HTTP server/client
│   │   │       └── evaluation/       # CLI и контрольный датасет
│   │   └── infrastructure/           # LLM, embeddings, Qdrant, Langfuse
│   ├── tests/
│   ├── pyproject.toml
│   └── Dockerfile
├── frontend/
│   ├── src/
│   │   ├── components/              # AppShell и общий UI
│   │   ├── features/                # Overview, Analytics, Knowledge
│   │   └── api/                     # HTTP-клиенты
│   ├── tests/ / e2e/
│   └── Dockerfile
├── docs/
│   ├── screenshots/
│   └── architecture.md
├── compose.yaml
└── .env.example
```

## Roadmap

- **Audio Transcription & Speaker Diarization (Planned)**

  ```text
  Audio Upload → ASR → Speaker Diarization → Structured Transcript → Dialogue Analytics
  ```

  Будущий модуль позволит анализировать аудиозаписи напрямую, без предварительной
  подготовки Excel: распознавание речи и разделение по говорящим будут формировать
  структурированный транскрипт для существующей аналитики. Транскрибация и diarization
  **пока не реализованы**; их API и результаты в этом репозитории не заявляются.

- OCR для документов без текстового слоя и улучшение извлечения технических таблиц.
- Расширение вручную проверенного RAG-датасета и автоматизация regression evaluation.
- OAuth и авторизация внешних MCP-клиентов.
- CI с проверкой секретов, тестами и сборкой; отдельная подготовка внешнего deployment.

## Автор

**[kalinin0o](https://github.com/kalinin0o)** — Python Backend / AI Engineer.

Проект демонстрирует полный путь AI-функциональности: API и данные, фоновые задачи,
интеграции моделей, retrieval/RAG, управление агентом, протокол инструментов и интерфейс.
