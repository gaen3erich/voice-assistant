# Voice-to-Doc: Техническая спецификация и ADR

---

# Часть 1. Техническая спецификация (SPEC)

## 1. Назначение системы

**Voice-to-Doc** — мультиканальный сервис, который принимает короткие голосовые сообщения (или текстовые заметки) от менеджеров и собственников бизнеса и за 10–20 секунд превращает их в готовый бизнес-документ:

1. **Коммерческое предложение (КП)** в формате PDF + текстовое резюме, с точными ценами и артикулами из прайса клиента.
2. **Карточку товара / структурированное описание** (Markdown/JSON) по шаблону клиента.

Система проектируется как **переиспользуемый движок (multi-tenant)**, чтобы подключение нового клиента (прайс, логотип, реквизиты, шаблон КП, канал связи) занимало не более 15–30 минут через конфигурацию без правки кода ядра.

---

## 2. Границы MVP и поэтапная реализация

* **Этап 1 (Core + Nexara STT + Web PWA):** единый пайплайн обработки (`ffmpeg` → Nexara STT → Catalog Grounding → LLM → Deterministic Math → WeasyPrint PDF), файловая конфигурация тенантов, минималистичный Web PWA интерфейс с кнопкой записи голоса, тесты.
* **Этап 2 (MAX Bot Adapter + Google Sheets Sync):** подключение адаптера мессенджера MAX (`dev.max.ru`), периодическая синхронизация прайса из CSV / Google Sheets.
* **Этап 3 (Telegram и Яндекс Телемост):** опциональные адаптеры Telegram Bot API и Яндекс Телемост Bot API (`botapi.messenger.yandex.net/bot/v1/`), цикл быстрой правки сгенерированного КП голосом (*«поменяй скидку на 7%»*).

---

## 3. Архитектура и поток данных

Используется гексагональная архитектура (**Ports & Adapters**). Вся бизнес-логика находится в изолированном ядре (`core`), внешние каналы и провайдеры подключаются через строгие интерфейсы (`Protocol`).

```text
[MAX Bot] [Web PWA] [Telegram] [Telemost]
        \      |        |       /
         v     v        v      v
     +-----------------------------+
     |   Channel Adapters (HTTP)   |  --> Аутентификация, прием файла, дедупликация
     +-----------------------------+
                    |
                    v
     +-----------------------------+
     |   Audio Normalizer (ffmpeg) |  --> Любой формат -> 16 kHz, mono, WAV/OGG
     +-----------------------------+
                    |
                    v
     +-----------------------------+
     |  STT Provider (Nexara API)  |  --> Основной транскрибатор (+ словарь брендов)
     +-----------------------------+
                    |
                    v
     +-----------------------------+
     |  LLM Extractor + Grounding  |  --> Structured JSON + сверка с прайсом тенанта
     +-----------------------------+
                    |
                    v
     +-----------------------------+
     | Deterministic Pricing Engine|  --> Расчет сумм, скидок, НДС в Python (НЕ в LLM)
     +-----------------------------+
                    |
                    v
     +-----------------------------+
     |  Document Renderer (PDF/MD) |  --> Jinja2 HTML + WeasyPrint -> PDF + текст
     +-----------------------------+
                    |
                    v
     Возврат артефакта в исходный канал (+ опционально Webhook в CRM)
```

---

## 4. Технологический стек

* **Язык и рантайм:** Python 3.12+
* **Web-фреймворк:** FastAPI + Uvicorn (асинхронные вебхуки и раздача статики PWA)
* **Валидация и конфиги:** Pydantic v2 + `pydantic-settings` + PyYAML
* **HTTP-клиент:** `httpx.AsyncClient` с явными таймаутами и ретраями (`tenacity`)
* **Обработка аудио:** системный `ffmpeg` через `asyncio.create_subprocess_exec` (без `shell=True`)
* **Транскрибация (STT):** **Nexara API** (основной провайдер), с возможностью переключения через интерфейс `STTProvider`
* **Поиск по прайсу:** `rapidfuzz` (нечеткий поиск кандидатов перед передачей в LLM)
* **Генерация PDF:** Jinja2 + WeasyPrint (системные шрифты с поддержкой кириллицы, например `DejaVu Sans` / `Inter`)
* **Хранение состояния (MVP):** SQLite (`aiosqlite`) для логов задач, идемпотентности и истории сессий (с легкой миграцией на PostgreSQL)
* **Деплой:** Docker + Docker Compose (один легковесный контейнер или app + nginx)

---

## 5. Структура проекта

```text
voice-to-doc/
├── app/
│   ├── main.py                  # FastAPI entrypoint, регистрация роутов и lifespan
│   ├── config.py                # Глобальные env-настройки (API keys, URLs, лимиты)
│   ├── core/
│   │   ├── models.py            # Pydantic-модели домена (DTO)
│   │   ├── ports.py             # Python Protocols для адаптеров и провайдеров
│   │   ├── pipeline.py          # Оркестратор пайплайна Voice -> Document
│   │   ├── pricing.py           # Детерминированный расчет сумм, скидок и НДС
│   │   ├── audio.py             # Обертка над ffmpeg + валидация длительности/размера
│   │   └── tenants.py           # Загрузчик и реестр конфигураций тенантов
│   ├── adapters/
│   │   ├── channels/
│   │   │   ├── pwa.py           # REST API + раздача PWA (index.html, app.js, manifest.json)
│   │   │   ├── max_bot.py       # Адаптер MAX Bot API
│   │   │   ├── telegram.py      # Адаптер Telegram Bot API
│   │   │   └── telemost.py      # Адаптер Яндекс Телемост Bot API
│   │   ├── stt/
│   │   │   ├── nexara.py        # Основной провайдер: Nexara API (OpenAI-совместимый multipart)
│   │   │   ├── openai_compat.py # Резервный OpenAI-совместимый Whisper API (Groq / локальный сервер)
│   │   │   └── speechkit.py     # Резервный Yandex SpeechKit (при требовании контура Yandex Cloud)
│   │   ├── llm/
│   │   │   └── openai_compat.py # Универсальный LLM-клиент (Structured Outputs / JSON mode)
│   │   ├── catalog/
│   │   │   ├── csv_loader.py    # Локальный CSV/JSON прайс с hot-reload по mtime
│   │   │   └── sheets_loader.py # Загрузка прайса по URL опубликованной Google Таблицы (CSV)
│   │   └── renderer/
│   │       ├── pdf_weasy.py     # Jinja2 + WeasyPrint
│   │       └── markdown.py      # Текстовый рендер (для карточек товара и превью)
│   ├── storage/
│   │   └── sqlite_repo.py       # Идемпотентность (message_id), статус задач, метрики
│   └── static/pwa/              # Статический фронтенд PWA (HTML/CSS/Vanilla JS)
├── tenants/
│   └── demo/
│       ├── tenant.yaml          # Конфиг тенанта (название, НДС, провайдеры, каналы, токены)
│       ├── catalog.csv          # Прайс-лист (sku, name, unit, price, aliases)
│       ├── prompt_override.txt  # Опциональные правила домена
│       └── templates/
│           └── proposal.html    # HTML-шаблон КП с логотипом и реквизитами
├── tests/
│   ├── fixtures/                # Тестовые аудио (.ogg, .m4a, .webm) и прайсы
│   ├── test_pricing.py
│   ├── test_pipeline.py
│   ├── test_nexara_stt.py
│   └── test_audio.py
├── Dockerfile
├── docker-compose.yml
└── pyproject.toml
```

---

## 6. Контракты данных и интерфейсы

### 6.1. Основные DTO (`app/core/models.py`)

```python
from decimal import Decimal
from enum import Enum
from typing import Literal
from pydantic import BaseModel, Field

class DocumentType(str, Enum):
    PROPOSAL = "proposal"          # Коммерческое предложение (PDF)
    PRODUCT_CARD = "product_card"  # Карточка товара (Markdown/JSON)

class IncomingRequest(BaseModel):
    request_id: str                # Уникальный ID для идемпотентности (channel:external_msg_id)
    tenant_id: str
    channel: Literal["pwa", "max", "telegram", "telemost"]
    user_id: str
    chat_id: str
    doc_type: DocumentType = DocumentType.PROPOSAL
    audio_bytes: bytes | None = None
    audio_filename: str | None = None
    text_input: str | None = None  # Если пользователь прислал текст вместо голоса

class CatalogItem(BaseModel):
    sku: str
    name: str
    unit: str = "шт"
    price: Decimal
    aliases: list[str] = Field(default_factory=list)

class ExtractedLineItem(BaseModel):
    raw_mention: str               # Как прозвучало в речи
    matched_sku: str | None = None # SKU из прайса, если найден
    name: str
    quantity: Decimal = Field(gt=0)
    unit: str = "шт"
    override_price: Decimal | None = None  # Только если менеджер явно назвал цену
    discount_percent: Decimal = Field(default=Decimal("0"), ge=0, le=100)

class ExtractedProposalDraft(BaseModel):
    client_name: str | None = None
    client_company: str | None = None
    delivery_city: str | None = None
    delivery_terms: str | None = None
    payment_terms: str | None = None
    global_discount_percent: Decimal = Field(default=Decimal("0"), ge=0, le=100)
    notes: str | None = None
    items: list[ExtractedLineItem]
    warnings: list[str] = Field(default_factory=list)  # Неясности из диктовки

class PricedLineItem(BaseModel):
    sku: str | None
    name: str
    quantity: Decimal
    unit: str
    unit_price: Decimal
    discount_percent: Decimal
    line_total: Decimal
    price_source: Literal["catalog", "voice_override", "missing"]

class PricedProposal(BaseModel):
    proposal_number: str
    date_str: str
    draft: ExtractedProposalDraft
    items: list[PricedLineItem]
    subtotal: Decimal
    discount_total: Decimal
    vat_rate: Decimal
    vat_amount: Decimal
    grand_total: Decimal
    warnings: list[str]

class DocumentArtifact(BaseModel):
    summary_text: str              # Короткое текстовое резюме + предупреждения
    filename: str | None = None    # Например: KP_2026-12-03_Ivanov.pdf
    content_bytes: bytes | None = None
    mime_type: str | None = None
```

### 6.2. Интерфейсы провайдеров (`app/core/ports.py`)

```python
from typing import Protocol
from app.core.models import CatalogItem, ExtractedProposalDraft, PricedProposal, DocumentArtifact

class STTProvider(Protocol):
    async def transcribe(self, audio_path: str, language: str = "ru", prompt_hint: str = "") -> str: ...

class CatalogProvider(Protocol):
    async def get_items(self, tenant_id: str) -> list[CatalogItem]: ...
    async def get_vocabulary_hint(self, tenant_id: str, max_chars: int = 400) -> str: ...

class LLMExtractor(Protocol):
    async def extract_proposal(
        self,
        transcript: str,
        candidate_items: list[CatalogItem],
        system_override: str | None = None,
    ) -> ExtractedProposalDraft: ...

class DocumentRenderer(Protocol):
    async def render_proposal(self, tenant_id: str, proposal: PricedProposal) -> DocumentArtifact: ...
```

---

## 7. Детальные требования к компонентам

### 7.1. Нормализация аудио (`app/core/audio.py`)

1. Принимает любые форматы (`ogg`, `oga`, `m4a`, `mp3`, `webm`, `mp4`, `wav`).
2. Проверяет размер входящего файла (по умолчанию максимум **20 МБ**).
3. Выполняет конвертацию во временный файл внутри `tempfile.TemporaryDirectory()`:
   ```text
   ffmpeg -y -i <input_path> -vn -ac 1 -ar 16000 -c:a pcm_s16le <output_path.wav>
   ```
   *(Для экономии трафика при отправке в Nexara опционально допустима конвертация в `libopus` OGG или MP3, выбираемая через настройку `AUDIO_OUTPUT_FORMAT`.)*
4. Проверяет длительность через `ffprobe`: максимум **300 секунд** (5 минут). При превышении возвращает понятную пользователю ошибку, не отправляя файл в STT.
5. Гарантирует удаление всех временных аудиофайлов в блоке `finally`.

### 7.2. Транскрибация через Nexara (`app/adapters/stt/nexara.py`)

1. **Основной провайдер:** **Nexara API** (`NexaraSTTProvider`, реализует `STTProvider`).
2. **Конфигурация через переменные окружения:**
   * `NEXARA_API_KEY` — ключ авторизации (передается в заголовке `Authorization: Bearer <key>`).
   * `NEXARA_API_URL` — эндпоинт транскрибации (вынести в конфиг, по умолчанию OpenAI-совместимый путь `/api/v1/audio/transcriptions`).
   * `NEXARA_TASK` / `NEXARA_RESPONSE_FORMAT` — опциональные параметры запроса (например, `response_format="json"`, `language="ru"`).
3. **Запрос и подсказка словаря (`prompt_hint`):**
   * Отправляет аудиофайл через `multipart/form-data` (`file`) асинхронным клиентом `httpx.AsyncClient`.
   * Автоматически передает `prompt_hint` (уникальные бренды, названия и алиасы из `catalog.csv` тенанта, до 400 символов), если параметр `prompt` поддерживается текущей конфигурацией Nexara (сделать передачу включаемой флагом `NEXARA_SEND_PROMPT=true/false` на случай ограничений тарифа/эндпоинта).
4. **Обработка ответов и ошибок:**
   * Парсит поле `text` из JSON-ответа (либо plain text, если `response_format="text"`).
   * Если транскрипт пустой или состоит только из пробелов — возвращает контролируемую ошибку `EmptyTranscriptError` (*«Не удалось распознать речь, попробуйте записать сообщение чуть громче»*).
   * Ретраи (2 попытки с экспоненциальной задержкой) только для сетевых таймаутов и HTTP `429` / `5xx`.
5. **Резервные провайдеры:** интерфейсы `openai_compat.py` и `speechkit.py` остаются подключенными через фабрику провайдеров, чтобы при необходимости можно было переключить отдельного тенанта через `tenant.yaml` без изменения кода.

### 7.3. Сверка с прайсом и извлечение (`Grounding` + `Pricing Engine`)

1. **Если прайс небольшой (до 150 позиций):** весь сжатый список (`sku | name | price | unit`) передается в контекст LLM.
2. **Если прайс большой (более 150 позиций):** перед вызовом LLM скрипт извлекает топ-30 кандидатов через `rapidfuzz.process.extract` по словам/н-граммам из транскрипта и передает в LLM только релевантное подмножество.
3. **Жесткое правило по математике:** LLM **не считает итоговые суммы**. LLM возвращает только структуру `ExtractedProposalDraft` (какой товар, сколько штук, какая скидка, названа ли особая цена).
4. Модуль `app/core/pricing.py` на `Decimal` (с округлением `ROUND_HALF_UP`):
   * подставляет актуальную цену из `CatalogItem` по `matched_sku`;
   * если `matched_sku` не найден и менеджер не назвал цену голосом — ставит `unit_price = 0`, `price_source = "missing"` и добавляет предупреждение в `warnings`: *«Позиция "Х" не найдена в прайсе — проверьте цену»*;
   * рассчитывает `line_total`, `subtotal`, `discount_total`, `vat_amount` (включая режим «НДС в том числе» / «НДС сверху» / «Без НДС» из `tenant.yaml`) и `grand_total`.

### 7.4. Генерация PDF (`app/adapters/renderer/pdf_weasy.py`)

* Рендерит HTML-шаблон тенанта (`tenants/<id>/templates/proposal.html`) через Jinja2.
* Вызывает `weasyprint.HTML(string=html, base_url=tenant_dir).write_pdf()` в отдельном потоке (`asyncio.to_thread`), чтобы не блокировать event loop FastAPI.
* Обязательно включает блок реквизитов поставщика, дату, номер КП, таблицу позиций, итоги и срок действия предложения.

### 7.5. Адаптеры каналов

#### А. Web PWA (`app/adapters/channels/pwa.py` + `app/static/pwa/`) — Этап 1

* **Доступ:** персональная ссылка вида `https://host/pwa/<tenant_id>?token=<secret>` или ввод короткого кода доступа один раз (сохраняется в `localStorage`).
* **Функциональность UI (один экран, mobile-first, Vanilla JS без сборщиков):**
  * переключение режима (`КП в PDF` / `Карточка товара`);
  * крупная кнопка «Удерживайте или нажмите для записи» на `MediaRecorder` API (автовыбор поддерживаемого MIME: `audio/webm;codecs=opus` для Chrome/Android, `audio/mp4` для iOS Safari);
  * альтернативное текстовое поле (на случай если неудобно говорить);
  * индикатор этапов обработки («Загружаю → Распознаю речь → Сверяю прайс → Собираю PDF»);
  * результат: отображение распознанного текста, предупреждений (`warnings`), кнопка **«Скачать PDF»** и **«Поделиться»** (`navigator.share` на телефоне).
* **API-эндпоинты:**
  * `POST /api/v1/pwa/{tenant_id}/process` (multipart audio или text) → возвращает `job_id` или синхронный JSON + ссылку на скачивание PDF (TTL файла в кэше — 24 часа).
  * `GET /api/v1/pwa/{tenant_id}/artifacts/{job_id}` → отдает PDF.

#### Б. MAX Bot Adapter (`app/adapters/channels/max_bot.py`) — Этап 2

* Принимает входящие события через webhook (`POST /webhooks/max/{tenant_id}`) с проверкой секретного заголовка (или long-polling воркер, выбираемый в конфиге).
* Извлекает URL аудиовложения из payload события, скачивает файл авторизованным клиентом `httpx`.
* Сразу отправляет статус/сообщение *«Принял голосовое, собираю КП…»*.
* После генерации загружает PDF через upload-эндпоинт MAX API и отправляет обратно в чат одним сообщением вместе с `summary_text` и блоком `warnings`.
* *Примечание для агента:* вынести парсинг конкретной схемы JSON вебхука и загрузку файлов в отдельный изолированный клиент `MaxApiClient` с настраиваемым `base_url`, чтобы легко актуализировать поля под последнюю версию спецификации `dev.max.ru`.

#### В. Telegram и Яндекс Телемост (`telegram.py`, `telemost.py`) — Этап 3

* Подключаются строго через те же `IncomingRequest` → `Pipeline.run()` → отправка `DocumentArtifact`.
* Для Телемоста используется Bot API (`https://botapi.messenger.yandex.net/bot/v1/`) с методами `getFile` / `sendFile`.

---

## 8. Формат конфигурации тенанта (`tenants/<id>/tenant.yaml`)

```yaml
tenant_id: "demo"
company_name: "ООО Ромашка Поставка"
company_details:
  inn: "7700000000"
  phone: "+7 (999) 000-00-00"
  email: "sales@example.ru"
  valid_days: 5

pricing:
  currency: "RUB"
  vat_mode: "none"        # none | included | on_top
  vat_rate: 20

catalog:
  type: "csv"             # csv | google_sheets_csv
  source: "catalog.csv"   # относительный путь или URL выгрузки

providers:
  stt: "nexara"           # nexara | openai_compat | speechkit
  llm: "openai_compat"

channels:
  pwa:
    enabled: true
    access_token_env: "TENANT_DEMO_PWA_TOKEN"
  max:
    enabled: false
    bot_token_env: "TENANT_DEMO_MAX_TOKEN"
    allowed_chat_ids: []
  telegram:
    enabled: false
    bot_token_env: "TENANT_DEMO_TG_TOKEN"
    allowed_user_ids: []
  telemost:
    enabled: false
    bot_token_env: "TENANT_DEMO_TELEMOST_TOKEN"
    allowed_chat_ids: []
```

*Секреты и токены никогда не хранятся в YAML напрямую — только имена переменных окружения (`*_env`).*

### Базовые переменные окружения (`.env.example`)

```dotenv
# STT (Nexara)
NEXARA_API_KEY=your_nexara_api_key
NEXARA_API_URL=https://api.nexara.ru/api/v1/audio/transcriptions
NEXARA_SEND_PROMPT=true

# LLM (OpenAI-compatible)
LLM_API_KEY=your_llm_api_key
LLM_BASE_URL=https://api.deepseek.com/v1
LLM_MODEL=deepseek-chat

# App limits
MAX_AUDIO_MB=20
MAX_AUDIO_DURATION_SEC=300
MAX_CONCURRENT_JOBS=4

# Tenant Demo
TENANT_DEMO_PWA_TOKEN=change_me_secret_token
```

---

## 9. Нефункциональные требования и безопасность

1. **Идемпотентность:** повторная доставка вебхука с тем же `request_id` игнорируется (проверка в SQLite).
2. **Отказоустойчивость:**
   * Таймауты: `ffmpeg` — 30 сек, Nexara STT — 45 сек, LLM — 45 сек, WeasyPrint — 20 сек.
   * Ретраи (2 попытки с экспоненциальной задержкой) только для сетевых 5xx/429 ошибок STT и LLM.
3. **Защита от перегрузки:** ограничение параллельных задач `asyncio.Semaphore` (максимум 4 одновременных запуска `ffmpeg`/WeasyPrint на контейнер) + базовый rate-limit на тенанта.
4. **Безопасность:**
   * Проверка секрета вебхука / `access_token` (через `hmac.compare_digest`).
   * Запрет на хранение исходных аудиозаписей после завершения пайплайна.
   * В HTML-шаблонах Jinja2 обязательно включен `autoescape=True` для защиты от HTML-инъекций из транскрипта.
5. **Наблюдаемость:** структурированное JSON-логирование каждого этапа с `correlation_id`, `tenant_id`, `channel`, `duration_ms` и статусом. Эндпоинт `GET /health` проверяет наличие `ffmpeg` в системе.

---

## 10. Критерии приемки (Definition of Done для Этапа 1)

1. `docker compose up --build` поднимает сервис без ручных шагов; `GET /health` возвращает `200 OK`.
2. Через Web PWA на десктопе и мобильном браузере можно записать голос (или отправить текст) и получить корректный PDF-файл с кириллицей, логотипом и таблицей позиций.
3. Адаптер `NexaraSTTProvider` корректно формирует multipart-запрос с `Bearer`-авторизацией, обрабатывает пустые ответы и сетевые ошибки (покрыто unit-тестами через `respx` / мок `httpx`).
4. При диктовке позиции из `catalog.csv` цена берется строго из прайса, а итоговая сумма с учетом скидки и НДС совпадает с расчетом в Python до копейки.
5. При упоминании несуществующей в прайсе позиции система не падает и не выдумывает цену, а помечает позицию предупреждением.
6. Автотесты (`pytest`) покрывают:
   * расчеты `pricing.py` (скидка на строку, общая скидка, 3 режима НДС, отсутствующий SKU);
   * конвертацию тестовых `.ogg`, `.m4a` и `.webm` через `ffmpeg`;
   * работу `nexara.py` (успешный JSON, пустой транскрипт, ретрай при 429/503);
   * сквозной прогон `pipeline.py` с моками STT и LLM.

---

# Часть 2. Журнал архитектурных решений (ADR)

## ADR-001: Гексагональная архитектура (Ports & Adapters) с единым ядром

* **Статус:** Принято
* **Контекст:** Сервис должен принимать голос из 4 разных каналов (Web PWA, MAX, Telegram, Яндекс Телемост) и поддерживать смену провайдеров STT/LLM в зависимости от требований клиента.
* **Решение:** Выделить независимое ядро `app/core` с контрактами на базе `typing.Protocol`. Каналы связи, STT, LLM, прайсы и рендер PDF реализуются как сменные адаптеры.
* **Последствия:**
  * (+) Добавление нового мессенджера (например, VK Teams или WhatsApp) сводится к написанию одного файла на 100–150 строк без риска сломать расчет КП.
  * (+) Ядро полностью покрывается юнит-тестами без сетевых вызовов.
  * (–) Небольшой дополнительный слой DTO на старте (окупается уже при подключении второго канала).

---

## ADR-002: Обязательная нормализация любого аудио через `ffmpeg`

* **Статус:** Принято
* **Контекст:** Разные каналы и устройства присылают несовместимые контейнеры и кодеки: Telegram — `ogg/opus`, iOS Safari (PWA) — `mp4/aac`, Chrome (PWA) — `webm/opus`, MAX — `m4a`/`mp3`. Разные STT-провайдеры по-разному реагируют на нестандартные заголовки контейнеров.
* **Решение:** Все входящие аудиофайлы принудительно пропускаются через `ffmpeg` (16 kHz, mono, 16-bit PCM WAV или Opus OGG) и проверяются по длительности через `ffprobe` до обращения к внешним API.
* **Последствия:**
  * (+) Гарантированная совместимость с Nexara и любым другим STT-движком, плюс защита бюджета от случайно присланного часового файла.
  * (–) Увеличивает размер Docker-образа (~80–120 МБ на `ffmpeg`), но не создает заметной нагрузки на CPU для 30–60 секундных голосовых.

---

## ADR-003: Выбор Nexara API в качестве основного STT-провайдера

* **Статус:** Принято
* **Контекст:** Типичная нагрузка одного клиента-трипваера — 200–500 минут аудио в месяц. Аренда CPU/GPU VPS под собственный `faster-whisper` стоит в десятки раз дороже облачного API и медленнее на CPU. Зарубежные провайдеры (Groq, OpenAI) требуют зарубежной оплаты и проксирования из РФ, а синхронный Yandex SpeechKit имеет жесткий лимит 30 секунд.
* **Решение:** Использовать **Nexara API** как основной провайдер транскрибации (`app/adapters/stt/nexara.py`) с оплатой в рублях, высокой точностью распознавания русской речи и прямым доступом без прокси. Интерфейс `STTProvider` сохраняет возможность переключить отдельного тенанта на `Yandex SpeechKit` или локальный `faster-whisper` через `tenant.yaml`.
* **Последствия:**
  * (+) Расходы на транскрибацию — около 100 ₽ на клиента в месяц при времени ответа 1–2 секунды и отсутствии проблем с биллингом и VPN.
  * (+) При приходе корпоративного клиента с жестким требованием on-premise или контура Yandex Cloud переключение занимает 5 минут без правки бизнес-логики.
  * (–) Требуется сверить актуальные поля multipart-запроса (`prompt`, `task`, `response_format`) с текущей документацией Nexara при финальной проверке интеграции.

---

## ADR-004: Детерминированный расчет финансов и сверка с прайсом (Grounding)

* **Статус:** Принято
* **Контекст:** Языковые модели склонны к арифметическим ошибкам, искажению цен и «додумыванию» несуществующих артикулов. В коммерческом предложении даже одна неверная цена создает финансовый и репутационный риск для клиента.
* **Решение:** Разделить ответственность строго на два шага:
  1. LLM только извлекает структурированные сущности (`ExtractedProposalDraft`) и сопоставляет упомянутые позиции с переданным списком кандидатов из прайса.
  2. Детерминированный Python-модуль (`app/core/pricing.py` на `Decimal`) подставляет официальные цены по `SKU`, считает скидки, НДС и итоги, а также формирует явный список `warnings` для позиций без совпадения.
* **Последствия:**
  * (+) Нулевой риск арифметических галлюцинаций в итоговом PDF.
  * (–) Требует от клиента наличия базового прайса (CSV / Google Таблица), что одновременно служит удобным шагом онбординга.

---

## ADR-005: Генерация PDF через Jinja2 HTML + WeasyPrint

* **Статус:** Принято
* **Контекст:** Требуется аккуратная верстка коммерческих предложений с таблицами, логотипом, кириллицей и быстрой кастомизацией под каждого нового клиента.
* **Решение:** Использовать HTML/CSS-шаблоны (Jinja2) с рендерингом в PDF через WeasyPrint вместо низкоуровневого ReportLab или зависимости от Google Docs API / LibreOffice.
* **Последствия:**
  * (+) Верстка нового клиентского шаблона занимает 15–20 минут стандартным HTML/CSS; нет зависимости от квот и сетевых задержек Google Docs.
  * (–) Требует установки системных библиотек (`libpango`, `libcairo`, шрифтов) в `Dockerfile` и вызова в `asyncio.to_thread`.

---

## ADR-006: Web PWA как базовый безотказный канал наравне с MAX

* **Статус:** Принято
* **Контекст:** Telegram нестабилен для голосовых сценариев в РФ; создание бота в Яндекс Телемосте требует платного Яндекс 360 для бизнеса; бот в MAX требует верификации и модерации.
* **Решение:** Реализовать Web PWA (одна страница без фреймворков с `MediaRecorder` API) в качестве первого обязательного канала в Этапе 1, а MAX Bot API — вторым в Этапе 2. Telegram и Телемост подключаются как опциональные модули в Этапе 3.
* **Последствия:**
  * (+) Позволяет мгновенно давать клиенту рабочую демо-ссылку на телефон без модерации ботов и без привязки к одному мессенджеру.
  * (–) На iOS Safari формат записи отличается (`audio/mp4` вместо `audio/webm`), что полностью компенсируется решением из ADR-002.

---

## ADR-007: Файловая мультитенантность (Config-per-Tenant) для MVP

* **Статус:** Принято
* **Контекст:** Продукт запускается как быстрый трипваер для первых 5–20 клиентов. Разработка полноценной веб-админки, ролевой модели и редактора шаблонов в БД замедлит запуск в 3–4 раза.
* **Решение:** Хранить настройки, шаблоны HTML и прайсы каждого клиента в отдельной директории `tenants/<tenant_id>/` с декларативным файлом `tenant.yaml` (секреты — строго через переменные окружения). В SQLite хранить только операционное состояние (идемпотентность вебхуков и историю генераций).
* **Последствия:**
  * (+) Подключение нового клиента сводится к копированию папки `tenants/demo/`, замене прайса/логотипа и добавлению токенов в `.env`.
  * (+) Конфигурации версионируются в Git.
  * (–) При масштабировании свыше 30–50 активных клиентов потребуется миграция реестра тенантов в PostgreSQL и простой UI-кабинет.

---

## Инструкция для запуска кодингового агента

Передайте агенту этот файл вместе со следующей вводной задачей:

> Реализуй Этап 1 согласно `voice_to_doc_spec_and_adr.md`. Начни с каркаса проекта, моделей (`models.py`), портов (`ports.py`), `pricing.py`, `audio.py`, STT-адаптера для Nexara (`app/adapters/stt/nexara.py`), пайплайна, рендера PDF (WeasyPrint), Web PWA и полного набора юнит-тестов с моками Nexara STT и LLM. Перед началом проверь корректность системных зависимостей WeasyPrint и `ffmpeg` в Dockerfile. Адаптеры MAX/Telegram/Telemost на этом этапе не пиши — оставь только чистые интерфейсы в `ports.py`.