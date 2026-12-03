"""Загрузка конфигурации тенанта и защита от выхода за каталог."""

from __future__ import annotations

import pytest

from app.adapters.catalog.registry import TenantCatalogProvider
from app.config import PROJECT_ROOT
from app.core.errors import TenantConfigError, TenantNotFoundError
from app.core.tenants import TenantRegistry

TENANTS = PROJECT_ROOT / "tenants"


def test_demo_tenant_loaded() -> None:
    tenant = TenantRegistry(TENANTS).load("demo")
    assert tenant.tenant_id == "demo"
    assert tenant.company_name.startswith("ООО")
    assert tenant.pricing.vat_mode == "on_top"
    assert tenant.catalog_path().name == "catalog.csv"
    assert tenant.templates_dir.is_dir()
    assert tenant.brand_color.startswith("#")


def test_unknown_tenant_rejected() -> None:
    with pytest.raises(TenantNotFoundError):
        TenantRegistry(TENANTS).load("nope")


@pytest.mark.parametrize("tenant_id", ["../demo", "Demo", "де Мо", "", "demo/../demo"])
def test_bad_tenant_id_rejected(tenant_id: str) -> None:
    with pytest.raises(TenantNotFoundError):
        TenantRegistry(TENANTS).load(tenant_id)


def test_token_env_name_default(monkeypatch) -> None:
    monkeypatch.delenv("TENANT_DEMO_PWA_TOKEN", raising=False)
    tenant = TenantRegistry(TENANTS).load("demo")
    assert tenant.pwa_token_env_name == "TENANT_DEMO_PWA_TOKEN"
    assert tenant.pwa_token() == ""


async def test_missing_catalog_rejected(tmp_path) -> None:
    tenant_dir = tmp_path / "broken"
    tenant_dir.mkdir()
    (tenant_dir / "tenant.yaml").write_text(
        "tenant_id: broken\ncompany_name: Тест\ncatalog:\n  type: csv\n  source: missing.csv\n",
        encoding="utf-8",
    )
    provider = TenantCatalogProvider(TenantRegistry(tmp_path))
    with pytest.raises(TenantConfigError):
        await provider.get_items("broken")


async def test_catalog_csv_parsed() -> None:
    provider = TenantCatalogProvider(TenantRegistry(TENANTS))
    items = await provider.get_items("demo")
    assert len(items) >= 10
    skus = {item.sku for item in items}
    assert {"ST-100", "CH-300", "DS-1000"} <= skus
    chair = next(item for item in items if item.sku == "CH-300")
    assert chair.price > 0
    assert "стул" in chair.aliases


async def test_vocabulary_hint_from_catalog() -> None:
    provider = TenantCatalogProvider(TenantRegistry(TENANTS))
    hint = await provider.get_vocabulary_hint("demo", max_chars=120)
    assert 0 < len(hint) <= 120
    assert "Стол" in hint
