# Справочник: HTTP API канала PWA

## Доступ

Сессия выдаётся двумя способами (ADR-0011):

| Способ | Запрос | Ответ |
|---|---|---|
| ссылка с токеном | `GET /pwa/{tenant_id}?token=...` | `303` на `/pwa/{tenant_id}`, cookie `pwa_session_{tenant_id}` |
| форма в UI | `POST /api/v1/pwa/{tenant_id}/session` JSON `{"token": "..."}` | `200` + cookie |

Проверка токена — `hmac.compare_digest` против переменной окружения тенанта.
Каждый эндпоинт входа ограничен 10 попытками в минуту на IP.

Параметры cookie: `HttpOnly`, `SameSite=Lax`, `Path=/`, срок 30 дней,
`Secure` — из `COOKIE_SECURE`. Ключ подписи выводится из `SESSION_SECRET` и
токена тенанта, поэтому смена токена отзывает сессии тенанта.

`GET /api/v1/pwa/{tenant_id}/session` — публичная проверка: возвращает
`authenticated`, `tenant_id`, `company_name`; используется фронтендом, чтобы
показать форму входа.

## Эндпоинты задач

| Метод | Путь | Назначение |
|---|---|---|
| `POST` | `/api/v1/pwa/{tenant_id}/jobs` | создать задачу |
| `GET` | `/api/v1/pwa/{tenant_id}/jobs/{job_id}` | статус, этап, предупреждения |
| `GET` | `/api/v1/pwa/{tenant_id}/jobs/{job_id}/artifact` | скачать PDF |

Все три требуют валидной cookie тенанта; задача проверяется на
`job.tenant_id == tenant_id`.

### Создание задачи

`multipart/form-data`:

* `audio` — файл записи (до `MAX_AUDIO_MB`), либо
* `text_input` — текст до 4000 символов,
* `doc_type` — сейчас принимается только `proposal`.

Заголовки:

* `X-Requested-With: fetch` — обязательный маркер CSRF для `POST`;
* `Idempotency-Key` — необязательный, `[A-Za-z0-9._-]{1,100}`; повторный запрос
  с тем же ключом в рамках тенанта возвращает существующую задачу (`200` вместо
  `202`).

Ответ `202`: `job_id`, `status`, `stage`, `warnings`, `error`, `created_at`.
Если очередь заполнена (`MAX_QUEUE_SIZE`), ответ `429` с `queue_full`.
Если `Origin` передан и не совпадает с хостом запроса — `401`.

### Статус задачи

```json
{
  "job_id": "…",
  "status": "running | completed | failed | expired",
  "stage": "queued | normalizing_audio | transcribing | extracting | pricing | rendering | done",
  "transcript": "…",
  "summary": "…",
  "warnings": ["…"],
  "error": null,
  "error_code": null,
  "artifact_url": "/api/v1/pwa/demo/jobs/…/artifact",
  "filename": "KP_2026-12-03_ooo-romashka.pdf",
  "created_at": "…",
  "expires_at": "…"
}
```

`transcript` появляется после распознавания, `summary`, `artifact_url` и
`filename` — после сборки PDF.

### Артефакт

`200 application/pdf` с `Content-Disposition: attachment` и
`Cache-Control: private, no-store`. Ответы: `409` — документ ещё не готов,
`410` — срок хранения истёк, `404` — задача не найдена или принадлежит другому
тенанту. Путь к файлу проверяется на принадлежность `ARTIFACTS_DIR`.

## Ошибки

Единый формат:

```json
{"error": {"code": "audio_too_long", "message": "Аудио длиннее допустимого: запишите сообщение короче."}}
```

| Код | HTTP |
|---|---|
| `auth_error` | 401 |
| `validation_error` | 400 |
| `queue_full`, `rate_limited` | 429 |
| `tenant_not_found`, `job_not_found` | 404 |
| `artifact_not_ready` | 409 |
| `artifact_gone` | 410 |
| `audio_too_large`, `audio_too_long` | 413 |
| `empty_transcript`, `audio_error`, `extraction_error` | 422 |
| `stt_quota` | 402 |
| `stt_unavailable`, `llm_unavailable` | 503 |
| `stt_error` | 502 |
| `render_error`, `tenant_config_error`, `internal_error` | 500 |

## Хранение и жизненный цикл

* Метаданные задач — SQLite (`var/state.db`, WAL, `busy_timeout=5000`).
* PDF — `var/artifacts/{tenant_id}/{job_id}.pdf`, имя скачиваемого файла хранится
  отдельно (`artifact_filename`).
* TTL — `ARTIFACT_TTL_HOURS` (по умолчанию 24 ч). Просроченные файлы удаляются
  при старте и раз в час; запись получает статус `expired`.
* Идемпотентность — `UNIQUE(tenant_id, idempotency_key)`; повторная отправка
  возвращает существующую задачу.

## Хрупкие места

* `--workers 1` обязателен: очередь и семафор живут в памяти процесса.
* После перезапуска сервиса задачи в `queued`/`running` помечаются `failed`;
  повтор нужен со стороны клиента.
* Rate-limit входа хранится в памяти процесса и сбрасывается при рестарте.
