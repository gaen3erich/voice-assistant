# Справочник: пайплайн «голос → документ»

## Порты

`app/core/pipeline.py` зависит только от контрактов `app/core/ports.py`:

| Порт | Кто реализует |
|---|---|
| `STTProvider` | `app/adapters/stt/nexara.py` |
| `CatalogProvider` | `app/adapters/catalog/registry.py` → `csv_loader.py` |
| `LLMExtractor` | `app/adapters/llm/openai_compat.py` |
| `DocumentRenderer` | `app/adapters/renderer/pdf_weasy.py` |
| `JobStore` | `app/storage/sqlite_repo.py` |

## Шаги

`Pipeline.run()` выполняет шаги по порядку и сообщает о них через `on_stage`:

1. текст пришёл сразу (`text_input`) — STT пропускается;
2. иначе `NORMALIZING_AUDIO`: `AudioNormalizer.prepare()` конвертирует вход в
   16 кГц mono PCM WAV и считает длительность и пиковую амплитуду;
3. пик ниже `AUDIO_SILENCE_PEAK` — `EmptyTranscriptError` без платного запроса;
4. `TRANSCRIBING`: `STTProvider.transcribe()`. Перед вызовом собирается
   `prompt_hint` из названий и алиасов прайса (SPEC §6.2); Nexara этот параметр
   игнорирует (ADR-0008). Сырой текст передаётся дальше без переписывания:
   pipeline не исправляет формулировки, артикулы и числа;
5. `EXTRACTING`: прайс тенанта → `select_candidates()` → `LLMExtractor`;
   пустой список позиций — `ExtractionError`;
6. `PRICING`: `price_proposal()` с полным прайсом тенанта (не только
   кандидатами) — цены подставляются строго по `matched_sku`;
7. `RENDERING`: рендерер тенанта собирает PDF.

Возвращается `PipelineResult`: `transcript`, `proposal`, `artifact`.

## Номера и даты

Номер КП — `КП-ГГГГММДД-XXXXXX`, где суффикс — первые 6 символов `job_id`.
Дата — московская дата сервера на момент расчёта. Отдельной сквозной
нумерации в БД нет.

## Ошибки

Доменные ошибки наследуются от `AppError` и имеют `user_message` — он попадает
в статус задачи, наружу не уходят внутренние тексты провайдеров. Фоновый
`JobRunner` ловит `AppError`, пишет `error_code` и переводит задачу в `failed`;
любая другая ошибка логируется и превращается в `internal_error`.

## Исполнение

* `JobRunner.submit()` создаёт `asyncio.Task`; одновременных выполнений —
  не больше `MAX_CONCURRENT_JOBS`, очередь — `MAX_QUEUE_SIZE`, сверх неё `429`.
* Временный файл загрузки удаляется в `finally` после задачи; каталог
  `var/tmp/` очищается при старте сервиса.
* При старте незавершённые задачи (`queued`, `running`) помечаются `failed`
  с кодом `interrupted`.
* Записывание PDF — через `*.tmp` и `os.replace()`; статус `completed`
  выставляется после файла.

## Хрупкие места

* Задача не переживает падение процесса — повторной доставки из очереди нет.
* Прогресс этапов — приблизительный: `on_stage` вызывается до начала шага,
  поэтому индикатор может висеть на шаге дольше, чем длится сам шаг.
* `select_candidates` режет прайс до 30 позиций только при размере больше 150;
  при неудачном отборе LLM не увидит нужный товар.
