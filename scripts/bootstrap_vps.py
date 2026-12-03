"""Первичная настройка VPS по паролю и деплой.

Делает:
1. ставит Docker, ufw, curl;
2. создаёт пользователя deploy и кладёт SSH-ключ;
3. открывает 22/80/443, включает firewall;
4. заливает compose, Caddyfile, tenants и prod-.env;
5. собирает и поднимает stack, ждёт health;
6. проверяет вход по ключу и только затем отключает пароль.

Запуск: .venv\\Scripts\\python.exe scripts\\bootstrap_vps.py
Нужен .secrets/vps.json: {"host","port","user","password","domain"?}.
"""
from __future__ import annotations

import json
import socket
import sys
import time
from pathlib import Path

import paramiko

ROOT = Path(__file__).resolve().parent.parent
SECRETS = ROOT / ".secrets"
KEY_PATH = SECRETS / "deploy_ed25519"
PUB_PATH = SECRETS / "deploy_key.pub"
TARGET_DIR = "/opt/voice-to-doc"


def fail(message: str) -> None:
    print(f"ОШИБКА: {message}", file=sys.stderr)
    raise SystemExit(1)


def load_config() -> dict:
    path = SECRETS / "vps.json"
    if not path.exists():
        fail(
            f"нет {path}. Создайте файл: "
            '{"host": "1.2.3.4", "port": 22, "user": "root", "password": "..."}'
        )
    config = json.loads(path.read_text(encoding="utf-8"))
    for field in ("host", "user", "password"):
        if not config.get(field):
            fail(f"в vps.json не заполнено поле {field}")
    config.setdefault("port", 22)
    return config


def run(client: paramiko.SSHClient, command: str, *, check: bool = True, timeout: int = 900):
    _, stdout, stderr = client.exec_command(command, timeout=timeout, get_pty=False)
    output = stdout.read().decode("utf-8", "replace")
    error = stderr.read().decode("utf-8", "replace")
    code = stdout.channel.recv_exit_status()
    if check and code != 0:
        raise RuntimeError(f"команда завершилась с кодом {code}: {command}\n{error or output}")
    return code, output, error


def connect(host: str, port: int, user: str, *, password: str | None = None) -> paramiko.SSHClient:
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect(
        host,
        port=port,
        username=user,
        password=password,
        key_filename=str(KEY_PATH) if password is None else None,
        timeout=25,
        banner_timeout=25,
        auth_timeout=25,
        allow_agent=False,
        look_for_keys=False,
    )
    return client


def upload_tree(sftp: paramiko.SFTPClient, local: Path, remote: str) -> None:
    try:
        sftp.stat(remote)
    except FileNotFoundError:
        sftp.mkdir(remote)
    for path in sorted(local.rglob("*")):
        if "__pycache__" in path.parts or path.suffix == ".pyc":
            continue
        rel = path.relative_to(local).as_posix()
        target = f"{remote}/{rel}"
        if path.is_dir():
            try:
                sftp.stat(target)
            except FileNotFoundError:
                sftp.mkdir(target)
            continue
        sftp.put(str(path), target)


def read_env() -> dict[str, str]:
    values: dict[str, str] = {}
    for line in (ROOT / ".env").read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip()
    return values


def write_prod_env(domain: str) -> Path:
    values = read_env()
    values.update(
        {
            "APP_ENV": "prod",
            "LOG_LEVEL": "INFO",
            "DOMAIN": domain,
            "COOKIE_SECURE": "true",
            "TENANTS_DIR": "/app/tenants",
            "STATE_DB_PATH": "/app/var/state.db",
            "ARTIFACTS_DIR": "/app/var/artifacts",
            "TMP_DIR": "/app/var/tmp",
        }
    )
    path = SECRETS / "prod.env"
    path.write_text(
        "\n".join(f"{key}={value}" for key, value in values.items()) + "\n",
        encoding="utf-8",
    )
    return path


def main() -> None:
    config = load_config()
    host = config["host"]
    port = int(config["port"])
    user = config["user"]
    password = config["password"]
    public_key = PUB_PATH.read_text(encoding="utf-8").strip()

    domain = config.get("domain") or f"{socket.gethostbyname(host)}.sslip.io"
    prod_env = write_prod_env(domain)
    print(f"VPS {host}:{port}, пользователь {user}, домен {domain}")

    client = connect(host, port, user, password=password)
    uid = run(client, "id -u")[1].strip()
    sudo = "" if uid == "0" else "sudo -n "

    if sudo and run(client, "sudo -n true", check=False)[0] != 0:
        fail("пользователь без root и без sudo без пароля; нужен root или NOPASSWD sudo")

    print("1/7 пакеты и Docker")
    run(client, f"{sudo}apt-get update -y")
    run(
        client,
        f"{sudo}env DEBIAN_FRONTEND=noninteractive apt-get install -y ca-certificates curl ufw rsync",
    )
    if run(client, "command -v docker", check=False)[0] != 0:
        run(client, f"curl -fsSL https://get.docker.com | {sudo}sh", timeout=900)
    run(client, f"{sudo}systemctl enable --now docker")

    print("2/7 пользователь deploy и ключ")
    run(client, f"{sudo}id -u deploy >/dev/null 2>&1 || {sudo}useradd -m -s /bin/bash deploy")
    run(client, f"{sudo}usermod -aG docker deploy")
    for home in ("/root", "/home/deploy"):
        run(
            client,
            f"{sudo}mkdir -p {home}/.ssh && {sudo}chmod 700 {home}/.ssh && "
            f"(grep -qF '{public_key}' {home}/.ssh/authorized_keys 2>/dev/null || "
            f"echo '{public_key}' | {sudo}tee -a {home}/.ssh/authorized_keys >/dev/null)",
        )
        run(client, f"{sudo}chmod 600 {home}/.ssh/authorized_keys")
    run(client, f"{sudo}chown -R deploy:deploy /home/deploy/.ssh")

    print("3/7 firewall")
    run(client, f"{sudo}ufw allow {port}/tcp")
    run(client, f"{sudo}ufw allow 80/tcp")
    run(client, f"{sudo}ufw allow 443/tcp")
    run(client, f"{sudo}ufw --force enable")

    print("4/7 файлы проекта")
    run(client, f"{sudo}mkdir -p {TARGET_DIR}/var {TARGET_DIR}/tenants")
    run(client, f"{sudo}chown -R deploy:deploy {TARGET_DIR}")
    sftp = client.open_sftp()
    sftp.put(str(ROOT / "docker-compose.prod.yml"), f"{TARGET_DIR}/docker-compose.prod.yml")
    sftp.put(str(ROOT / "Caddyfile"), f"{TARGET_DIR}/Caddyfile")
    sftp.put(str(ROOT / "Dockerfile"), f"{TARGET_DIR}/Dockerfile")
    sftp.put(str(ROOT / "pyproject.toml"), f"{TARGET_DIR}/pyproject.toml")
    sftp.put(str(ROOT / ".dockerignore"), f"{TARGET_DIR}/.dockerignore")
    sftp.put(str(prod_env), f"{TARGET_DIR}/.env")
    sftp.chmod(f"{TARGET_DIR}/.env", 0o600)
    upload_tree(sftp, ROOT / "app", f"{TARGET_DIR}/app")
    upload_tree(sftp, ROOT / "tenants", f"{TARGET_DIR}/tenants")
    sftp.close()
    run(client, f"{sudo}chown -R deploy:deploy {TARGET_DIR}")
    # Контейнер работает под uid 10001 (Dockerfile): каталог состояния должен
    # принадлежать ему, иначе SQLite и PDF не создаются.
    run(client, f"{sudo}chown -R 10001:10001 {TARGET_DIR}/var")

    print("5/7 сборка и запуск (может занять несколько минут)")
    run(
        client,
        f"{sudo}su - deploy -c 'cd {TARGET_DIR} && docker compose -f docker-compose.prod.yml up -d --build'",
        timeout=1800,
    )

    print("6/7 ожидание health")
    healthy = False
    for _ in range(60):
        code, out, _ = run(
            client,
            f"cd {TARGET_DIR} && docker compose -f docker-compose.prod.yml ps -q app",
            check=False,
        )
        container = out.strip().splitlines()[0] if out.strip() else ""
        if container:
            _, status, _ = run(
                client,
                f"docker inspect --format '{{{{.State.Health.Status}}}}' {container}",
                check=False,
            )
            if status.strip() == "healthy":
                healthy = True
                break
        time.sleep(5)
    if not healthy:
        run(client, f"cd {TARGET_DIR} && docker compose -f docker-compose.prod.yml logs --tail 80", check=False)
        fail("app не стал healthy за 5 минут, смотрите логи выше")

    print("7/7 проверка HTTPS и отключение пароля")
    https_ok = False
    for _ in range(30):
        code, out, _ = run(client, f"curl -fsS --max-time 8 https://{domain}/health", check=False)
        if code == 0:
            https_ok = True
            break
        time.sleep(5)
    if not https_ok:
        print(f"ВНИМАНИЕ: https://{domain}/health пока не отвечает — сертификат ещё выпускается")
        print("Проверьте позже: docker compose logs caddy")

    key_client = connect(host, port, "deploy")
    run(key_client, "id")
    key_client.close()
    print("вход по ключу для deploy работает")

    harden = SECRETS / "99-v2d.conf"
    harden.write_text(
        "PasswordAuthentication no\n"
        "KbdInteractiveAuthentication no\n"
        "PermitRootLogin prohibit-password\n",
        encoding="utf-8",
    )
    sftp = client.open_sftp()
    sftp.put(str(harden), "/tmp/99-v2d.conf")
    sftp.close()
    run(client, f"{sudo}install -m 644 /tmp/99-v2d.conf /etc/ssh/sshd_config.d/99-v2d.conf")
    run(client, f"{sudo}sshd -t")
    run(client, f"{sudo}systemctl restart ssh || {sudo}systemctl restart sshd")
    client.close()

    check = connect(host, port, "deploy")
    run(check, "id")
    check.close()
    print(f"готово: https://{domain}  (пароль отключён, вход только по ключу)")
    print(f"не забудьте удалить {SECRETS / 'vps.json'} после настройки")


if __name__ == "__main__":
    main()
