# Справочник: общее устройство сервиса

## Назначение

Voice-to-Doc принимает голосовое сообщение или текст от менеджера и собирает
коммерческое предложение: PDF с позициями из прайса клиента, расчётом скидок и
НДС, реквизитами и предупреждениями о неясностях.

## Поток данных

```text
[Web PWA] [MAX bot] -> сохранение аудио -> нормализация ffmpeg -> Nexara STT
     -> LLM извлекает структуру по кандидатам прайса (CSV или Google Sheets)
     -> pricing.py считает деньги на Decimal
     -> Jinja2-шаблон тенанта -> WeasyPrint -> PDF на диск
     -> статус задачи и файл отдаются через API PWA или в чат MAX
```

Каждый шаг — отдельный адаптер за контрактом из `app/core/ports.py`; ядро не
импортирует адаптеры (ADR-0001).

## Карта репозитория

| Путь | Назначение |
|---|---|
| `app/main.py` | сборка приложения, lifespan, `/health`, обработчики ошибок |
| `app/config.py` | настройки из окружения и `.env`, пути проекта |
| `app/context.py` | контейнер зависимостей HTTP-слоя |
| `app/core/models.py` | DTO: запросы, прайс, черновик, посчитанное КП, задачи |
| `app/core/ports.py` | `Protocol`-контракты STT, LLM, прайса, рендера, хранилища |
| `app/core/pipeline.py` | оркестрация «голос → документ» |
| `app/core/pricing.py` | детерминированные скидки, НДС, итоги |
| `app/core/audio.py` | ffmpeg-нормализация, лимиты, пиковая амплитуда |
| `app/core/tenants.py` | загрузка `tenant.yaml`, реестр тенантов |
| `app/core/grounding.py` | отбор кандидатов прайса для LLM, включая точный SKU |
| `app/adapters/stt/nexara.py` | Nexara STT |
| `app/adapters/llm/openai_compat.py` | OpenAI-совместимое извлечение структуры |
| `app/adapters/catalog/csv_loader.py` | CSV-прайс: маппинг колонок, `0`/пусто = `price_missing` |
| `app/adapters/catalog/google_sheets.py` | Google Sheets-прайс, кэш и fallback |
| `app/adapters/max/` | MAX Bot API: клиент, webhook-сервис, уведомления |
| `app/adapters/renderer/pdf_weasy.py` | Jinja2 + WeasyPrint, резюме и имя файла |
| `app/adapters/channels/pwa.py` | HTTP-эндпоинты PWA |
| `app/adapters/channels/max.py` | webhook MAX |
| `app/adapters/channels/auth.py` | подпись сессий, проверка токена, rate-limit |
| `app/jobs/runner.py` | фоновая очередь и семафор |
| `app/jobs/catalog_sync.py` | фоновая синхронизация прайсов |
| `app/cli/` | `catalog_refresh`, `max_subscribe` |
| `app/jobs/maintenance.py` | уборка просроченных артефактов |
| `app/storage/sqlite_repo.py` | SQLite: задачи, идемпотентность, TTL |
| `app/static/pwa/` | одностраничный фронтенд без сборщиков |
| `tenants/demo/` | демонстрационный клиент: прайс, шаблон, правила |
| `tests/` | pytest: юнит- и сквозные сценарии |

## Статус реализации

Этап 1 (спецификация §2): реализованы Web PWA, Nexara STT, извлечение через
DeepSeek, детерминированные расчёты, PDF, асинхронные задачи, тесты.

Этап 2: добавлены MAX-бот (webhook, аудио и текст, PDF в чат) и синхронизация
прайса из Google Sheets с кэшем и fallback.

Осознанно не реализовано:

* карточка товара — модель `DocumentType.PRODUCT_CARD` объявлена, UI и пайплайн
  её не принимают;
* адаптеры Telegram и Яндекс Телемост — только контракты `ports.py`;
* Long Polling MAX в проде — рабочая схема только webhook;
* внешняя очередь задач и несколько воркеров — задачи живут в процессе.

## Связанные решения

[ADR-0001](../adr/ADR-0001-hexagonal-architecture.md) — архитектура,
[ADR-0004](../adr/ADR-0004-deterministic-pricing.md) — финансы,
[ADR-0008](../adr/ADR-0008-nexara-api-contract.md) — контракт Nexara,
[ADR-0009](../adr/ADR-0009-async-jobs-artifacts.md) — задачи и артефакты,
[ADR-0011](../adr/ADR-0011-pwa-auth.md) — доступ к PWA.
