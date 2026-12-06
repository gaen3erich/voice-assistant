"""Google Sheets-прайс: загрузка, кэш, fallback и защита от сбоев (ADR-0018)."""

from __future__ import annotations

import json

import httpx
import pytest

from app.adapters.catalog.csv_loader import parse_catalog_csv
from app.adapters.catalog.google_sheets import GoogleSheetsCatalogProvider
from app.adapters.catalog.registry import TenantCatalogProvider
from app.core.errors import TenantConfigError
from app.core.tenants import TenantRegistry

GOOGLE_URL = "https://docs.google.com/spreadsheets/d/test/export?format=csv&gid=0"
CSV = (
    "\ufeffsku,name,price,unit,aliases\n"
    'ST-100,Стол письменный,"1\xa0234,50 ₽",шт,стол|стол рабочий\n'
    "CH-300,Стул офисный,500,шт,стул\n"
    ",,,\n"
)


def make_client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
        follow_redirects=True,
    )


def test_parse_catalog_normalizes_google_sheet_values() -> None:
    items = parse_catalog_csv(CSV, "test")
    assert [item.sku for item in items] == ["ST-100", "CH-300"]
    assert items[0].price == 1234.50
    assert items[0].aliases == ["стол", "стол рабочий"]


def test_parse_catalog_reports_row_and_source() -> None:
    with pytest.raises(TenantConfigError) as error:
        parse_catalog_csv("sku,name,price\nST-100,Стол,дорого\n", "лист")
    assert "лист" in str(error.value)
    assert "строка 2" in str(error.value)


async def test_google_provider_fetches_and_caches(tmp_path) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, text=CSV, headers={"content-type": "text/csv; charset=UTF-8"})

    provider = GoogleSheetsCatalogProvider(
        "demo", GOOGLE_URL, tmp_path, client=make_client(handler)
    )
    items = await provider.get_items("demo")
    await provider.aclose()

    assert len(items) == 2
    assert (tmp_path / "demo.csv").is_file()
    assert requests[0].url == GOOGLE_URL


async def test_google_provider_uses_etag_and_304(tmp_path) -> None:
    calls = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["count"] += 1
        if calls["count"] == 1:
            return httpx.Response(
                200,
                text=CSV,
                headers={"content-type": "text/csv", "etag": '"v1"'},
            )
        assert request.headers["if-none-match"] == '"v1"'
        return httpx.Response(304, headers={"etag": '"v1"'})

    provider = GoogleSheetsCatalogProvider(
        "demo", GOOGLE_URL, tmp_path, client=make_client(handler)
    )
    assert len(await provider.refresh(force=False)) == 2
    assert len(await provider.refresh(force=False)) == 2
    assert calls["count"] == 2
    await provider.aclose()


async def test_google_provider_skips_unchanged_content(tmp_path, monkeypatch) -> None:
    calls = {"parse": 0}
    original = __import__(
        "app.adapters.catalog.google_sheets", fromlist=["parse_catalog_csv"]
    ).parse_catalog_csv

    def counted(*args, **kwargs):
        calls["parse"] += 1
        return original(*args, **kwargs)

    monkeypatch.setattr("app.adapters.catalog.google_sheets.parse_catalog_csv", counted)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=CSV, headers={"content-type": "text/csv"})

    provider = GoogleSheetsCatalogProvider(
        "demo", GOOGLE_URL, tmp_path, client=make_client(handler)
    )
    await provider.refresh(force=False)
    await provider.refresh(force=False)
    assert calls["parse"] == 1
    await provider.aclose()


async def test_google_provider_falls_back_to_disk_cache(tmp_path) -> None:
    def ok(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=CSV, headers={"content-type": "text/csv"})

    first = GoogleSheetsCatalogProvider("demo", GOOGLE_URL, tmp_path, client=make_client(ok))
    await first.refresh(force=True)
    await first.aclose()

    def broken(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html>login</html>", headers={"content-type": "text/html"})

    second = GoogleSheetsCatalogProvider(
        "demo", GOOGLE_URL, tmp_path, client=make_client(broken), retry_delay=0
    )
    items = await second.refresh(force=True)
    await second.aclose()
    assert [item.sku for item in items] == ["ST-100", "CH-300"]
    assert second.snapshot()["stale"] is True


async def test_google_provider_without_cache_raises(tmp_path) -> None:
    def broken(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, text="forbidden")

    provider = GoogleSheetsCatalogProvider(
        "demo", GOOGLE_URL, tmp_path, client=make_client(broken), retry_delay=0
    )
    with pytest.raises(TenantConfigError):
        await provider.refresh(force=True)
    await provider.aclose()


async def test_google_provider_network_error_fallback(tmp_path) -> None:
    def ok(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=CSV, headers={"content-type": "text/csv"})

    first = GoogleSheetsCatalogProvider("demo", GOOGLE_URL, tmp_path, client=make_client(ok))
    await first.refresh(force=True)
    await first.aclose()

    def broken(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no network", request=request)

    second = GoogleSheetsCatalogProvider(
        "demo", GOOGLE_URL, tmp_path, client=make_client(broken), retry_delay=0
    )
    items = await second.refresh(force=True)
    await second.aclose()
    assert len(items) == 2


async def test_google_provider_rejects_foreign_url(tmp_path) -> None:
    with pytest.raises(TenantConfigError):
        GoogleSheetsCatalogProvider(
            "demo", "https://example.com/price.csv", tmp_path, client=make_client(lambda r: None)
        )


async def test_google_provider_rejects_large_response(tmp_path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="x" * 100, headers={"content-type": "text/csv"})

    provider = GoogleSheetsCatalogProvider(
        "demo", GOOGLE_URL, tmp_path, max_bytes=10, client=make_client(handler)
    )
    with pytest.raises(TenantConfigError):
        await provider.refresh(force=True)
    await provider.aclose()


async def test_registry_selects_google_sheets_provider(tmp_path) -> None:
    tenant_dir = tmp_path / "sheet"
    tenant_dir.mkdir()
    (tenant_dir / "tenant.yaml").write_text(
        "\n".join(
            [
                "tenant_id: sheet",
                "company_name: Тест",
                "catalog:",
                "  type: google_sheets_csv",
                f"  source: {GOOGLE_URL}",
            ]
        ),
        encoding="utf-8",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=CSV, headers={"content-type": "text/csv"})

    client = make_client(handler)
    catalog = TenantCatalogProvider(
        TenantRegistry(tmp_path), cache_dir=tmp_path / "cache", http_client=client
    )
    items = await catalog.get_items("sheet")
    snapshot = await catalog.refresh("sheet")
    await catalog.aclose()
    await client.aclose()
    assert len(items) == 2
    assert snapshot["items"] == 2
