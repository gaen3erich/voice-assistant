# Справочник: локальная среда разработки

## Требования

* Windows 10/11 и PowerShell 5.1+ (прод — Linux-контейнер).
* Python 3.12.
* 7-Zip — только для распаковки GTK3 при первичной настройке.
* Docker — не обязателен; прод-сборка описана в `Dockerfile`.

## Первичная настройка

```powershell
powershell -ExecutionPolicy Bypass -File scripts\setup-dev.ps1
```

Скрипт создаёт `.venv`, ставит зависимости из `pyproject.toml` (включая
`imageio-ffmpeg`) и распаковывает GTK3 в `.tools/gtk3/`. Каталог `.tools/`
в git не попадает.

## Два внешних бинаря

### ffmpeg

Порядок поиска задан в `app/core/audio.py::resolve_ffmpeg_binary`:

1. настройка `FFMPEG_BIN` (путь к файлу или имя в PATH);
2. `ffmpeg` в `PATH`;
3. бинарь из пакета `imageio-ffmpeg` — dev-фолбэк, ставится вместе с `.[dev]`.

В контейнере используется системный `ffmpeg` из `apt`.

### Pango / GTK3 для WeasyPrint

WeasyPrint загружает `libgobject-2.0-0` и Pango при импорте. На Windows их даёт
распакованный GTK3 runtime:

* DLL лежат в `.tools/gtk3/` (внутри — каталог `$_63_`, это и есть `bin`);
* `scripts/dev.ps1` выставляет `WEASYPRINT_DLL_DIRECTORIES` и `FONTCONFIG_PATH`;
* в контейнере переменные не нужны — работают системные пакеты.

Если PDF не собирается с ошибкой `WeasyPrint не загрузился`, проверьте, что
`WEASYPRINT_DLL_DIRECTORIES` указывает на каталог с `libgobject-2.0-0.dll`.

## Запуск

```powershell
powershell -ExecutionPolicy Bypass -File scripts\dev.ps1
```

Поднимается `uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8000 --reload`.

* `GET /health` — состояние, найден ли ffmpeg, список тенантов.
* `GET /pwa/demo?token=<TENANT_DEMO_PWA_TOKEN>` — вход в PWA.
* `GET /` — редирект на PWA, если тенант один.

Ручной запуск без скрипта требует выставить переменные GTK самому и вызвать
`uvicorn` с `--factory`: приложение собирается функцией `create_app`, а не
модульной переменной.

## Переменные окружения

Полный список — в `.env.example`. Значимые для разработки:

| Переменная | Смысл |
|---|---|
| `NEXARA_API_KEY` | ключ распознавания |
| `LLM_API_KEY`, `LLM_BASE_URL`, `LLM_MODEL` | доступ к LLM |
| `SESSION_SECRET` | ключ подписи сессионных cookie |
| `TENANT_DEMO_PWA_TOKEN` | код доступа к демо-тенанту |
| `COOKIE_SECURE` | `false` для локального HTTP, `true` за HTTPS |
| `FFMPEG_BIN` | явный путь к ffmpeg |
| `MAX_AUDIO_MB`, `MAX_AUDIO_DURATION_SEC` | лимиты входа |
| `AUDIO_SILENCE_PEAK` | порог пиковой амплитуды, ниже которого запись считается тишиной |
| `MAX_CONCURRENT_JOBS`, `MAX_QUEUE_SIZE` | параллелизм и очередь |
| `ARTIFACT_TTL_HOURS` | срок жизни PDF |

`.env` читается при импорте `app/config.py` и подхватывается `pydantic-settings`;
токены тенантов читаются из `os.environ` по имени переменной из `tenant.yaml`.

## Тесты

```powershell
.venv\Scripts\python.exe -m pytest           # все
.venv\Scripts\python.exe -m pytest -k pricing
```

Тесты аудио требуют доступного ffmpeg; без него они пропускаются.
Тесты API поднимают приложение через `TestClient` с поддельными STT/LLM/рендером,
поэтому не тратят внешние API.

## Хрупкие места

* `imageio-ffmpeg` — dev-фолбэк: версия ffmpeg может отличаться от продовой.
* GTK3 распаковывается вручную/скриптом и не версионируется; на новой машине
  нужен повторный запуск `setup-dev.ps1`.
* `python -m uvicorn` добавляет корень проекта в `sys.path`; запуск установленным
  консольным скриптом `uvicorn` может взять другую копию пакета `app`.
