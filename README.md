# Voice-to-Doc

Сервис превращает короткое голосовое сообщение (или текст) менеджера в готовое
коммерческое предложение: PDF с ценами из прайса клиента и текстовым резюме.

* Мультитенантность: клиент — папка `tenants/<id>/` с прайсом, шаблоном и настройками.
* Голос: Web PWA с записью через `MediaRecorder`; MAX-бот как второй канал.
* Прайс: локальный CSV или Google Sheets с кэшем и fallback.
* Распознавание: Nexara API.
* Извлечение структуры: LLM (DeepSeek, OpenAI-совместимый протокол).
* Финансы: детерминированный Python на `Decimal` — модель не считает суммы.
* PDF: HTML-шаблон клиента + WeasyPrint.

## Быстрый старт (Windows, локальная разработка)

```powershell
# 1. Зависимости и портативный GTK3 для PDF
powershell -ExecutionPolicy Bypass -File scripts\setup-dev.ps1

# 2. Секреты
Copy-Item .env.example .env
# заполните NEXARA_API_KEY, LLM_API_KEY, SESSION_SECRET, TENANT_DEMO_PWA_TOKEN

# 3. Запуск
powershell -ExecutionPolicy Bypass -File scripts\dev.ps1
```

Сервис: <http://127.0.0.1:8000/health>
PWA: `http://127.0.0.1:8000/pwa/demo?token=<TENANT_DEMO_PWA_TOKEN>`

## Docker

```bash
docker compose up --build
```

`SESSION_SECRET` и токены тенантов обязательны; перед контейнером нужен HTTPS,
если оставляете `COOKIE_SECURE=true`.

## Прод

<https://app.pomogatika.ru/pwa/demo> — VPS с Docker Compose (`app` + Caddy).
Пуш в `master` запускает GitHub Actions: сборка образа на сервере и перезапуск.
Подробности — [docs/reference/deployment.md](docs/reference/deployment.md).

## Тесты

```powershell
.venv\Scripts\python.exe -m pytest
```

## Структура

| Путь | Что там |
|---|---|
| `app/core` | домен: модели, порты, пайплайн, расчёты, аудио |
| `app/adapters` | Nexara STT, DeepSeek LLM, CSV-прайс, WeasyPrint, HTTP-канал PWA |
| `app/jobs` | фоновые задачи и уборка артефактов |
| `app/storage` | SQLite: задачи, идемпотентность, TTL |
| `app/static/pwa` | фронтенд: HTML/CSS/JS без сборщиков |
| `tenants/demo` | пример клиента: прайс, шаблон КП, правила |
| `docs/adr` | архитектурные решения |
| `docs/reference` | справочник по устройству подсистем |

## Документация

* [ADR](docs/adr/README.md) — почему решения приняты.
* [Справочник](docs/reference/overview.md) — как всё устроено сейчас.
* [Спецификация](docs/voice_to_doc_spec_adr.md) — исходное ТЗ.

## Границы текущего этапа

* Канал — только Web PWA; MAX/Telegram/Телемост подключаются позже через те же порты.
* Документ — только коммерческое предложение; карточка товара объявлена в модели, но канал её пока не принимает.
* Прайс — локальный CSV; синхронизация с Google Sheets — этап 2.
* Один рабочий процесс (`--workers 1`), очередь задач в памяти процесса.
