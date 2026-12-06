# Развёртывание

Прод — один VPS (Ubuntu 24.04) с Docker Compose: `app` и `caddy`. Состояние
(SQLite и PDF) лежит в `/opt/voice-to-doc/var`, конфиги клиентов — в
`/opt/voice-to-doc/tenants`. Схема — ADR-0015, доставка — ADR-0016.

Текущий адрес: <https://app.pomogatika.ru>. Поддомен указывает A-записью на IP
VPS; основной домен может находиться на другом IP.

## Первый запуск

1. Создайте `.secrets/vps.json`:

   ```json
   {"host": "1.2.3.4", "port": 22, "user": "root", "password": "..."}
   ```

2. Запустите настройку:

   ```powershell
   .\.venv\Scripts\python.exe scripts\bootstrap_vps.py
   ```

   Скрипт поставит Docker, создаст пользователя `deploy`, положит ключ,
   включит firewall, соберёт stack, дождётся health и отключит вход по паролю.

3. Добавьте секреты GitHub:

   ```powershell
   gh secret set SSH_PRIVATE_KEY --body (Get-Content .secrets\deploy_ed25519 -Raw)
   gh secret set VM_HOST --body "1.2.3.4"
   gh secret set VM_USER --body "deploy"
   gh secret set VM_PORT --body "22"
   ```

4. Пуш в `master` запускает деплой.

## Деплой

GitHub Actions: `rsync` кода на VPS → `docker build -t voice-to-doc:<sha>` →
`APP_IMAGE=<sha> docker compose up -d --wait` → проверка `/health`.

`.env` на сервере не перезаписывается: rsync его исключает.

## Откат

```bash
ssh deploy@<host>
cd /opt/voice-to-doc
APP_IMAGE=voice-to-doc:<предыдущий-sha> docker compose -f docker-compose.prod.yml up -d --wait
```

## Логи и состояние

```bash
cd /opt/voice-to-doc
docker compose -f docker-compose.prod.yml logs -f app caddy
ls -la var var/artifacts
```

## TLS

Caddy автоматически выпускает сертификат Let's Encrypt на `DOMAIN` из `.env`
(сейчас `app.pomogatika.ru`). Смена домена: A-запись на IP VPS, `DOMAIN` в
`.env`, `docker compose up -d caddy`; после смены домена подписку MAX нужно
пересоздать.

## Прайс Google Sheets

TTL кэша — `CATALOG_REFRESH_SEC` в `.env`. Принудительное обновление:

```bash
cd /opt/voice-to-doc
docker compose -f docker-compose.prod.yml exec -T app \
  python -m app.cli.catalog_refresh --tenant demo
```

Кэш последнего удачного прайса — `var/catalog_cache/<tenant_id>.csv`.

## MAX-бот

Подписка на webhook (после смены домена — повторно):

```bash
cd /opt/voice-to-doc
docker compose -f docker-compose.prod.yml exec -T app \
  python -m app.cli.max_subscribe --tenant demo
```

Сертификат Минцифры лежит в образе: `deploy/certs/russian_trusted_root_ca.pem`.
Протокол и ограничения — [max.md](max.md).

## Бэкап

Ежедневный снапшот диска у провайдера. Дополнительно можно архивировать
`var/` и `tenants/`; `.env` хранится отдельно и в бэкап кода не входит.
