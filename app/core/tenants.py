"""Конфигурация тенантов из `tenants/<id>/tenant.yaml` (ADR-0007).

Секреты в YAML не хранятся: там только имена переменных окружения.
"""

from __future__ import annotations

import os
import re
from decimal import Decimal
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.errors import TenantConfigError, TenantNotFoundError

TENANT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}$")


class CompanyDetails(BaseModel):
    model_config = ConfigDict(extra="ignore")

    inn: str = ""
    kpp: str | None = None
    ogrn: str | None = None
    address: str | None = None
    phone: str = ""
    email: str = ""
    logo: str | None = None
    valid_days: int = Field(default=5, gt=0)


class PricingRules(BaseModel):
    model_config = ConfigDict(extra="ignore")

    currency: str = "RUB"
    vat_mode: Literal["none", "included", "on_top"] = "none"
    vat_rate: Decimal = Field(default=Decimal("0"), ge=0, le=100)


class CatalogConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")

    type: Literal["csv", "google_sheets_csv"] = "csv"
    source: str = "catalog.csv"
    columns: dict[str, str] | None = None

    @field_validator("columns")
    @classmethod
    def _valid_columns(cls, value: dict[str, str] | None) -> dict[str, str] | None:
        if value is None:
            return None
        allowed = {"sku", "name", "price", "unit", "aliases"}
        unknown = set(value) - allowed
        if unknown:
            raise ValueError(f"catalog.columns: неизвестные роли {sorted(unknown)}")
        missing = {"sku", "name", "price"} - set(value)
        if missing:
            raise ValueError(f"catalog.columns: нет обязательных ролей {sorted(missing)}")
        cleaned = {role: str(header).strip() for role, header in value.items()}
        if any(not header for header in cleaned.values()):
            raise ValueError("catalog.columns: пустое имя колонки")
        if len(set(cleaned.values())) != len(cleaned):
            raise ValueError("catalog.columns: одна колонка назначена на две роли")
        return cleaned


class ProvidersConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")

    stt: str = "nexara"
    llm: str = "openai_compat"


class ChannelSettings(BaseModel):
    model_config = ConfigDict(extra="ignore")

    enabled: bool = False
    access_token_env: str | None = None
    bot_token_env: str | None = None
    webhook_secret_env: str | None = None
    allowed_chat_ids: list[str] = Field(default_factory=list)
    allowed_user_ids: list[str] = Field(default_factory=list)


class ChannelsConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")

    pwa: ChannelSettings = Field(default_factory=ChannelSettings)
    max: ChannelSettings = Field(default_factory=ChannelSettings)
    telegram: ChannelSettings = Field(default_factory=ChannelSettings)
    telemost: ChannelSettings = Field(default_factory=ChannelSettings)


class TenantConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")

    tenant_id: str
    company_name: str
    brand_color: str = "#1f4e79"
    company_details: CompanyDetails = Field(default_factory=CompanyDetails)
    pricing: PricingRules = Field(default_factory=PricingRules)
    catalog: CatalogConfig = Field(default_factory=CatalogConfig)
    providers: ProvidersConfig = Field(default_factory=ProvidersConfig)
    channels: ChannelsConfig = Field(default_factory=ChannelsConfig)
    base_dir: Path = Field(default=Path("."), exclude=True)

    @field_validator("tenant_id")
    @classmethod
    def _valid_tenant_id(cls, value: str) -> str:
        if not TENANT_ID_RE.match(value):
            raise ValueError("tenant_id: только строчные латинские буквы, цифры, '-' и '_'")
        return value

    @property
    def templates_dir(self) -> Path:
        return self.base_dir / "templates"

    @property
    def prompt_override_path(self) -> Path:
        return self.base_dir / "prompt_override.txt"

    @property
    def pwa_token_env_name(self) -> str:
        return self.channels.pwa.access_token_env or f"TENANT_{self.tenant_id.upper().replace('-', '_')}_PWA_TOKEN"

    def pwa_token(self) -> str:
        """Токен доступа PWA читается только из окружения."""
        token = os.environ.get(self.pwa_token_env_name, "").strip()
        return token

    @property
    def max_token_env_name(self) -> str:
        return (
            self.channels.max.bot_token_env
            or f"TENANT_{self.tenant_id.upper().replace('-', '_')}_MAX_TOKEN"
        )

    @property
    def max_webhook_secret_env_name(self) -> str:
        return (
            self.channels.max.webhook_secret_env
            or f"TENANT_{self.tenant_id.upper().replace('-', '_')}_MAX_WEBHOOK_SECRET"
        )

    def max_token(self) -> str:
        return os.environ.get(self.max_token_env_name, "").strip()

    def max_webhook_secret(self) -> str:
        return os.environ.get(self.max_webhook_secret_env_name, "").strip()

    def catalog_path(self) -> Path:
        source = Path(self.catalog.source)
        return source if source.is_absolute() else self.base_dir / source

    def load_prompt_override(self) -> str | None:
        path = self.prompt_override_path
        if not path.is_file():
            return None
        text = path.read_text(encoding="utf-8").strip()
        return text or None


class TenantRegistry:
    """Загрузка тенантов с кэшем по времени изменения `tenant.yaml`."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self._cache: dict[str, tuple[float, TenantConfig]] = {}

    def tenant_ids(self) -> list[str]:
        if not self.root.is_dir():
            return []
        return sorted(
            entry.name
            for entry in self.root.iterdir()
            if entry.is_dir() and (entry / "tenant.yaml").is_file() and TENANT_ID_RE.match(entry.name)
        )

    def load(self, tenant_id: str) -> TenantConfig:
        if not TENANT_ID_RE.match(tenant_id):
            raise TenantNotFoundError(f"Некорректный tenant_id: {tenant_id}")

        base_dir = (self.root / tenant_id).resolve()
        if not base_dir.is_dir() or self.root.resolve() not in base_dir.parents:
            raise TenantNotFoundError(f"Тенант не найден: {tenant_id}")

        config_path = base_dir / "tenant.yaml"
        if not config_path.is_file():
            raise TenantNotFoundError(f"Нет tenant.yaml у тенанта {tenant_id}")

        mtime = config_path.stat().st_mtime
        cached = self._cache.get(tenant_id)
        if cached and cached[0] == mtime:
            return cached[1]

        try:
            data = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
            data["base_dir"] = base_dir
            config = TenantConfig(**data)
        except Exception as exc:  # noqa: BLE001 - любая ошибка YAML/валидации одинакова для клиента
            raise TenantConfigError(f"Ошибка конфигурации тенанта {tenant_id}: {exc}") from exc

        if config.tenant_id != tenant_id:
            raise TenantConfigError(
                f"tenant_id в tenant.yaml ({config.tenant_id}) не совпадает с каталогом ({tenant_id})"
            )

        self._cache[tenant_id] = (mtime, config)
        return config
