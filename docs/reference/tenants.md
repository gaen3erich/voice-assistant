# Справочник: тенанты и прайс

## Каталог тенанта

```text
tenants/<tenant_id>/
├── tenant.yaml          # настройки клиента
├── catalog.csv          # прайс
├── prompt_override.txt  # необязательные правила домена
└── templates/
    ├── proposal.html    # HTML-шаблон КП
    └── assets/          # логотип и прочие картинки
```

`tenant_id` — только строчные латинские буквы, цифры, `-` и `_` (до 63
символов). Имя каталога обязано совпадать с `tenant_id` внутри `tenant.yaml`.
Реестр (`app/core/tenants.py`) не выпускает за пределы `tenants/`.

## `tenant.yaml`

| Поле | Тип | Смысл |
|---|---|---|
| `tenant_id` | строка | идентификатор, должен совпадать с каталогом |
| `company_name` | строка | название в шапке и подписи |
| `brand_color` | строка | цвет акцентов в PDF |
| `company_details.inn`, `kpp`, `ogrn` | строка | реквизиты |
| `company_details.address`, `phone`, `email` | строка | контакты |
| `company_details.logo` | строка | путь относительно каталога тенанта, например `templates/assets/logo.svg` |
| `company_details.valid_days` | int | срок действия КП в днях |
| `pricing.currency` | строка | `RUB` по умолчанию |
| `pricing.vat_mode` | `none` / `included` / `on_top` | режим НДС |
| `pricing.vat_rate` | число | ставка НДС |
| `catalog.type` | `csv` / `google_sheets_csv` | локальный CSV или публичная CSV-выгрузка Google Sheets |
| `catalog.source` | строка | путь к CSV относительно каталога тенанта или URL Google Sheets |
| `catalog.columns` | объект | необязательный маппинг ролей на заголовки; см. ниже |
| `providers.stt` | строка | `nexara`; значение пока не влияет на фабрику |
| `providers.llm` | строка | `openai_compat` |
| `channels.pwa.access_token_env` | строка | имя переменной с кодом доступа PWA |
| `channels.pwa.enabled` | bool | зарезервировано под будущие каналы |
| `channels.max.enabled` | bool | включает webhook MAX |
| `channels.max.bot_token_env` | строка | имя переменной с токеном MAX-бота |
| `channels.max.webhook_secret_env` | строка | имя переменной с секретом webhook |
| `channels.max.allowed_chat_ids` | список | разрешённые чаты MAX |
| `channels.max.allowed_user_ids` | список | необязательное сужение по отправителям |

Секреты в YAML не хранятся — только имена переменных окружения.

## Токен доступа

Имя переменной берётся из `channels.pwa.access_token_env`, по умолчанию —
`TENANT_<ID>_PWA_TOKEN` (верхний регистр, `-` → `_`). Значение читается из
окружения процесса; `.env` загружается при импорте `app/config.py`.

Сгенерировать случайный код (32 байта энтропии):

```powershell
.\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_urlsafe(32))"
```

Записать в `.env`:

```dotenv
TENANT_DEMO_PWA_TOKEN=<сгенерированное-значение>
```

* Локально — перезапустить сервис.
* На VPS — отредактировать `/opt/voice-to-doc/.env` и выполнить
  `docker compose -f docker-compose.prod.yml up -d --force-recreate app`.
  Пересборка образа не нужна: токен читается из окружения.

Смена токена отзывает ранее выданные cookie: ключ подписи сессии выводится из
`SESSION_SECRET` и текущего токена тенанта. Вход — по ссылке
`/pwa/<tenant_id>?token=<токен>` (303 и HttpOnly-cookie) или через форму на
странице входа. После редиректа токен в адресной строке не остаётся.

## `catalog.csv`

Колонки по умолчанию: `sku`, `name`, `price` — обязательны; `unit` (по умолчанию
«шт»), `aliases` — необязательны.

* Кодировка — UTF-8 (BOM допускается).
* `price` принимает `1234.50`, `1 234,50`, `1 234.50 ₽`; лишние символы
  отбрасываются, запятая становится точкой.
* **Пустая цена и `0` означают «цены нет»** (ADR-0024): позиция остаётся в
  каталоге, но получает `price_missing`; в КП она попадёт как «Требует
  уточнения», без окончательного итога.
* `aliases` — список через `|` или `;`; используется нечётким отбором кандидатов
  и попадает в подсказку LLM.
* Точный `sku` из расшифровки добавляется в кандидатов до нечёткого отбора;
  вариант без разделителей или с другими разделителями добавляется только если
  он однозначно соответствует одному артикулу (ADR-0024). Поэтому `Z169M150`,
  `Z_169.M150` и `Z 169 M 150` находят `Z-169М150`, но неоднозначный вариант
  не угадывается.
* Дубли `sku` и пустые `sku`/`name` — ошибка конфигурации с номером строки.
* Файл перечитывается при изменении `mtime`; сервис перезапускать не нужно.

## Маппинг колонок

Если заголовки отличаются от стандартных, задайте роли явно:

```yaml
catalog:
  type: "google_sheets_csv"
  source: "https://docs.google.com/spreadsheets/d/<id>/export?format=csv&gid=0"
  columns:
    sku: "Артикул"
    name: "Краткое наименование"
    price: "Себес"
```

Обязательны `sku`, `name`, `price`; `unit` и `aliases` — по желанию.
Один заголовок нельзя назначить на две роли. Колонки без роли, например
`Баркод`, игнорируются. Без `columns` используются стандартные имена.

Предпросмотр до сохранения (не переписывает `tenant.yaml`):

```powershell
.\.venv\Scripts\python.exe -m app.cli.catalog_preview --tenant <id> `
  --sku "Артикул" --name "Краткое наименование" --price "Себес"
```

CLI покажет заголовки, первые строки `Артикул | Наименование | Цена в КП`,
количество позиций с ценой и без неё, а также готовый блок `catalog.columns`.

## Google Sheets

```yaml
catalog:
  type: "google_sheets_csv"
  source: "https://docs.google.com/spreadsheets/d/<id>/export?format=csv&gid=0"
  columns:
    sku: "Артикул"
    name: "Краткое наименование"
    price: "Себес"
```

* В Google Sheets: «Доступ» → «Все, у кого есть ссылка — Читатель» (или
  «Опубликовать в интернете» → CSV). Публичная ссылка открывает **всю таблицу**,
  поэтому внутренний прайс так публиковать нельзя.
* Для приватного прайса оператор выгружает CSV и подключает его как локальный
  `catalog.type: csv`; OAuth/service account пока не поддержаны.
* Основная ссылка — `export?format=csv`: правки видны сразу, без кэша
  публикации Google.
* TTL кэша — `CATALOG_REFRESH_SEC` (по умолчанию 300 с); фоновая задача
  обновляет каталоги, повторный запрос идёт только при истечении TTL.
* Последний удачный CSV лежит в `var/catalog_cache/<tenant_id>.csv`; при сбое
  Google или битой строке заказы работают по нему.
* Принудительное обновление:
  `python -m app.cli.catalog_refresh --tenant <id>` (в контейнере —
  `docker compose exec -T app python -m app.cli.catalog_refresh --tenant <id>`).
* Ответ `text/html` от Google (страница входа) считается ошибкой доступа, а не
  прайсом; невалидный лист не заменяет последний удачный кэш.

## `prompt_override.txt`

Необязательный текст, который дописывается к системному промпту LLM как
«Дополнительные правила клиента». Пример в `tenants/demo/prompt_override.txt`.

## Подключение нового клиента

1. Скопировать `tenants/demo` в `tenants/<new_id>`.
2. Заменить `tenant.yaml`, `catalog.csv` или подключить Google Sheets;
   при необходимости — `templates/` и `prompt_override.txt`.
3. Если заголовки нестандартные — задать `catalog.columns` и выполнить
   `python -m app.cli.catalog_preview`; проверить таблицу `Артикул |
   Наименование | Цена в КП` и количество `price_missing`.
4. Добавить `TENANT_<NEW_ID>_PWA_TOKEN` в `.env` (или окружение контейнера).
5. Проверить `GET /health` — новый тенант появится в списке `tenants`.
6. Открыть `/pwa/<new_id>?token=<токен>`.

## Хрупкие места

* `providers.stt` и `providers.llm` в реестре пока не переключают адаптеры:
  приложение собирает Nexara и DeepSeek безусловно.
* Шаблон КП должен оставаться в `templates/proposal.html` — имя файла
  фиксировано.
* Логотип ищется относительно каталога тенанта; абсолютные пути не
  поддерживаются шаблоном.
