# Транскрибация аудио

Модуль использует существующие авторизацию, workspaces, MongoDB и worker. Аудио хранится отдельно от MongoDB в volume `audio_storage`, модели — в `asr_models`. API и worker должны видеть один каталог аудио.

## Запуск Docker

```powershell
docker compose up -d --build --no-deps --force-recreate --wait backend worker frontend
```

До первого распознавания **вручную** подготовьте модель (команда скачивает её из Hugging Face; выполняется только по решению разработчика):

```powershell
docker compose exec worker python -c "from faster_whisper import WhisperModel; from app.config import Settings; s=Settings(); WhisperModel(s.asr_model, device='cpu', compute_type='int8', download_root=str(s.asr_model_cache))"
```

Приложение никогда не скачивает модели автоматически: `local_files_only=True`. Без модели задание завершится понятной ошибкой; после подготовки нажмите «Повторить распознавание». GPU и CUDA не нужны. FFmpeg и CPU-зависимости установлены в образе. Кэш сохраняется при пересоздании контейнера. Не удаляйте volumes.

## Конфигурация

Переменные перечислены в `.env.example`. Значения по умолчанию:

- `ASR_MODEL=base` (поддерживаются `base`, `small`), `ASR_LANGUAGE=ru` (`auto` — автоопределение).
- CPU, int8, `ASR_CPU_THREADS=4`, `ASR_TIMEOUT_SECONDS=1800`.
- `MAX_AUDIO_UPLOAD_BYTES=52428800` (50 MiB), `MAX_AUDIO_DURATION_SECONDS=7200`.
- `ASR_MAX_ACTIVE_PER_USER=2`, `ASR_MAX_ATTEMPTS=2`.
- `ASR_MAX_SEGMENTS=10000`, `ASR_MAX_TEXT_CHARS=500000`.
- `TRANSCRIPTION_STORAGE_ROOT=/app/audio_storage`, `ASR_MODEL_CACHE=/app/model_cache/whisper` в Docker.

После изменения `.env` пересоздайте backend и worker. CPU-распознавание может идти долго; память и скорость зависят от модели и оборудования.

## API

Префикс: `/workspaces/{workspace_id}/transcriptions`. Все методы требуют существующую пользовательскую сессию и owner-scoping; изменяющие запросы — CSRF-защиту.

| Метод | Суффикс | Назначение |
|---|---|---|
| POST | `/` | Multipart `file`, необязательный `language`; HTTP 202 |
| GET | `/` | Список, `offset`, `limit` |
| GET | `/{id}` | Статус и метаданные |
| GET | `/{id}/transcript` | Полный текст и страница сегментов, `offset`, `limit` |
| POST | `/{id}/retry` | Явный повтор failed ASR, HTTP 202 |
| POST | `/{id}/analyses` | `question`, `provider`, `model`; существующий analysis_id, HTTP 202 |
| DELETE | `/{id}` | Удаление аудио и транскрипта |

Загрузка и создание анализа требуют `Idempotency-Key`. Повтор с тем же ключом/параметрами возвращает существующий ресурс, конфликт — 409. Во время незавершённой загрузки повтор может вернуть 409; повторите позже с тем же ключом.

## Pipeline и восстановление

1. Потоковая запись порциями 64 KiB, серверный ID, SHA-256, проверка расширения, сигнатуры и ffprobe: контейнер, длительность, аудиодорожка, каналы, частота.
2. MongoDB: `queued → processing → completed / failed`. Атомарный захват, lease, heartbeat, deadline и claim token защищают от записи устаревшим worker.
3. faster-whisper запускается отдельным CPU-процессом; asyncio не блокируется. При timeout процесс завершается. В Linux дочерний процесс также завершается при смерти родителя.
4. Результат валидируется Pydantic и сохраняется атомарно: полный текст, start/end/text, модель, язык, даты. Потерянный worker восстанавливается ограниченно, без дублирования записи. Незавершённые загрузки и временные результаты очищаются.
5. Только явная кнопка «Анализировать диалог» материализует один нормализованный диалог в существующих files/dialogues/utterances. Таймкоды сохраняются в метаданных. Используется существующий AnalysisService и LLM pipeline, без автоматического платного анализа.

Повторные нажатия защищены idempotency key и блокировкой экспорта. Транскрипция связана с анализом через `transcription_id`, исходный внутренний файл скрыт из списка Excel. Стандартный отчёт открывается в разделе транскрибации; сохранённый анализ остаётся в общей истории.

Удаление запрещено во время распознавания, экспорта или активного анализа. После завершения удаляются аудио, транскрипт и его внутренний источник; сохранённые отчёты остаются доступны. Чужие ресурсы возвращают 404.

## Ограничения и проверки

Диаризации нет: весь файл — один диалог, роли говорящих не определяются. Пустая речь и превышение лимитов завершаются ошибкой, без молчаливой обрезки. UI показывает сегменты с серверной пагинацией и позволяет копировать текст.

Unit/integration-тесты используют синтетическое аудио и mock ASR; качество реального распознавания ими не подтверждается. Автоматические проверки не скачивают модели и не вызывают платные LLM.

```powershell
$env:CALLSCRIBE_RUN_INTEGRATION='1'
backend/.venv/Scripts/python.exe -m pytest backend/tests/test_transcription.py -q
pnpm --dir frontend typecheck
# Из каталога frontend:
node --test tests/transcription.test.mjs
```

Официальный ASR-адаптер: [faster-whisper](https://github.com/SYSTRAN/faster-whisper).
