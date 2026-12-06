"""Настройки приложения из окружения и `.env`.

Пути по умолчанию привязаны к корню проекта, а не к текущему каталогу:
сервис должен находить тенантов и `var/` независимо от места запуска.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from dotenv import load_dotenv
from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parent.parent

# Токены тенантов читаются из os.environ (tenant.yaml хранит только имя переменной),
# поэтому `.env` нужно загрузить в процесс до первого обращения к реестру.
load_dotenv(PROJECT_ROOT / ".env", override=False)


class Settings(BaseSettings):
    """Конфигурация сервиса; секреты приходят только из окружения."""

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_env: str = "dev"
    log_level: str = "INFO"
    domain: str = ""

    tenants_dir: Path = PROJECT_ROOT / "tenants"
    state_db_path: Path = PROJECT_ROOT / "var" / "state.db"
    artifacts_dir: Path = PROJECT_ROOT / "var" / "artifacts"
    tmp_dir: Path = PROJECT_ROOT / "var" / "tmp"
    catalog_cache_dir: Path = PROJECT_ROOT / "var" / "catalog_cache"
    catalog_refresh_sec: int = Field(default=300, gt=0)

    max_audio_mb: int = Field(default=20, gt=0)
    max_audio_duration_sec: int = Field(default=300, gt=0)
    audio_silence_peak: int = Field(default=500, ge=0)
    max_concurrent_jobs: int = Field(default=4, gt=0)
    max_queue_size: int = Field(default=20, gt=0)
    artifact_ttl_hours: int = Field(default=24, gt=0)

    ffmpeg_bin: str | None = None
    ffmpeg_timeout_sec: int = Field(default=30, gt=0)

    nexara_api_key: SecretStr | None = None
    nexara_api_url: str = "https://api.nexara.ru/v1/audio/transcriptions"
    nexara_model: str = "whisper-1"
    nexara_language: str = "ru"
    stt_timeout_sec: int = Field(default=45, gt=0)
    stt_retries: int = Field(default=2, ge=0)

    llm_api_key: SecretStr | None = None
    llm_base_url: str = "https://api.deepseek.com/v1"
    llm_model: str = "deepseek-chat"
    llm_timeout_sec: int = Field(default=45, gt=0)
    llm_retries: int = Field(default=2, ge=0)

    session_secret: SecretStr | None = None
    cookie_secure: bool = True
    cookie_max_age_sec: int = Field(default=30 * 24 * 3600, gt=0)
    login_rate_limit_per_min: int = Field(default=10, gt=0)
    render_timeout_sec: int = Field(default=20, gt=0)

    # MAX — ADR-0017
    max_transport: str = "webhook"
    max_base_url: str = "https://platform-api2.max.ru"
    max_http_timeout_sec: int = Field(default=20, gt=0)
    max_upload_timeout_sec: int = Field(default=30, gt=0)
    max_audio_timeout_sec: int = Field(default=20, gt=0)
    max_audio_max_bytes: int = Field(default=20 * 1024 * 1024, gt=0)
    max_ca_bundle: Path = PROJECT_ROOT / "deploy" / "certs" / "russian_trusted_root_ca.pem"

    @field_validator("log_level")
    @classmethod
    def _upper_log_level(cls, value: str) -> str:
        return value.upper()

    def ensure_dirs(self) -> None:
        self.state_db_path.parent.mkdir(parents=True, exist_ok=True)
        self.artifacts_dir.mkdir(parents=True, exist_ok=True)
        self.tmp_dir.mkdir(parents=True, exist_ok=True)
        self.catalog_cache_dir.mkdir(parents=True, exist_ok=True)

    @property
    def is_dev(self) -> bool:
        return self.app_env.lower() in {"dev", "test", "local"}

    def require_secret(self, name: str) -> str:
        value = getattr(self, name, None)
        raw = value.get_secret_value() if isinstance(value, SecretStr) else value
        if not raw:
            raise RuntimeError(f"Не задана обязательная настройка {name.upper()}")
        return str(raw)


@lru_cache
def get_settings() -> Settings:
    return Settings()
