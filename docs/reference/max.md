# MAX-бот

Второй канал приёма голоса (ADR-0017). Работает через webhook MAX, ставит задачу
в тот же `JobRunner`, что и PWA, и отправляет готовый PDF обратно в чат.

## Настройка тенанта

```yaml
channels:
  max:
    enabled: true
    bot_token_env: "TENANT_DEMO_MAX_TOKEN"
    webhook_secret_env: "TENANT_DEMO_MAX_WEBHOOK_SECRET"
    allowed_chat_ids: ["123456789"]
    allowed_user_ids: []          # необязательно; сужает доступ внутри групп
```

Секреты только в окружении:

```dotenv
TENANT_DEMO_MAX_TOKEN=<токен бота из MAX>
TENANT_DEMO_MAX_WEBHOOK_SECRET=<secrets.token_hex(24)>
```

`bot_token_env` по умолчанию — `TENANT_<ID>_MAX_TOKEN`, секрет —
`TENANT_<ID>_MAX_WEBHOOK_SECRET`. Пустой allow-list означает «разрешены все
чаты, куда добавлен бот»; для прода лучше заполнить.

## Подписка на webhook

Один раз на тенанта, после смены домена — повторно:

```bash
docker compose -f docker-compose.prod.yml exec -T app \
  python -m app.cli.max_subscribe --tenant demo
```

URL по умолчанию: `https://$DOMAIN/webhooks/max/<tenant_id>`. Можно передать
явно: `--url https://app.pomogatika.ru/webhooks/max/demo`.

## Поток

1. MAX присылает `POST /webhooks/max/{tenant_id}` с заголовком
   `X-Max-Bot-Api-Secret`.
2. Webhook проверяет секрет (`403` при несовпадении), allow-list и ставит задачу
   с ключом `max:<mid>`; дубль возвращает `200` без обработки.
3. Задача отправляет «Принял…», скачивает аудио и запускает пайплайн.
4. Готовый PDF загружается в MAX и отправляется в чат вместе с резюме и
   предупреждениями.
5. При переполнении очереди webhook отвечает `503`, чтобы MAX повторил доставку.

Текстовые сообщения обрабатываются как `text_input`; `/start` и `bot_started`
получают приветствие. Аудио скачивается только с доменов MAX (`*.max.ru`,
`*.oneme.ru`, `*.okcdn.ru`), токен не уходит на сторонние хосты.

## TLS

Исходящие запросы к `platform-api2.max.ru` используют корневой сертификат
Минцифры из `deploy/certs/russian_trusted_root_ca.pem` (SHA-256 закреплён
тестом). Системный trust store образа не меняется. Входящий HTTPS — обычный
Let's Encrypt.

## Ограничения

- Long Polling в прод не включён; рабочая схема — webhook.
- После ответа `200` задача живёт в памяти процесса: падение до обработки
  требует повторной отправки сообщения.
- MAX требует верификации бота; токен и модерацию обеспечивает владелец бота.
